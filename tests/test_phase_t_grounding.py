"""Hosted Phase T finding 3: grounding after tool errors.

`recovery.fallback_after_http_error` R3 (groq gpt-oss-120b) navigated the daily report three times,
got HTTP 500 each time, never requested the weekly report, and then stated that both had failed.
That run chose `fail`. The same situation ending in a *finish* that states facts found in no
successful observation completed before this fix (uncited, as "unverified") whenever it came
before the failure-limit turn. These tests replay the recorded output offline and add those cases.
"""

import pytest
from phase_t_replay import RecordedSite, ReplayModel, load

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import (
    MEMORY_RECALL_ID,
    AgentState,
    Failure,
    Observation,
    Status,
    ToolRecord,
)
from zoro.tools.base import ToolCall
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry

RECORDED = load("fallback_after_http_error.json")
R1, R2, R3 = RECORDED["runs"]
DAILY = "http://greenhouse.test/reports/daily"
WEEKLY = "http://greenhouse.test/reports/weekly"


def _navigate(url):
    return {
        "generation": {
            "kind": "tool",
            "call": {"name": "browser.navigate", "arguments": {"url": url}},
        }
    }


def _finish(result, *cite):
    return {"generation": {"kind": "finish", "result": result, "evidence_call_ids": list(cite)}}


async def replay(run, steps=None, *, seed=()):
    state = AgentState(goal=run["goal"], observations=list(seed))
    site = RecordedSite(RECORDED["pages"])
    registry = ToolRegistry()
    register_browser_tools(registry, site)
    model = ReplayModel({**run, "steps": steps if steps is not None else run["steps"]}, state)
    config = RuntimeConfig(max_iterations=8, timeout_seconds=30)
    await AgentRuntime(model, registry, config=config).run(state)
    return state, model, site


def test_the_fixture_is_the_recorded_runs():
    assert [r["recorded_status"] for r in RECORDED["runs"]] == ["completed", "completed", "failed"]
    assert R3["recorded_failure"]["code"] == "model_stopped"
    assert "weekly" in R3["recorded_failure"]["message"]
    assert RECORDED["pages"][DAILY] == {
        "error": {"code": "http_error", "message": "Navigation returned HTTP 500"}
    }
    assert "$1,284.50" in RECORDED["pages"][WEEKLY]["text"]


@pytest.mark.parametrize("run", [R1, R2], ids=["R1", "R2"])
async def test_the_recorded_fallback_runs_still_pass_evidence_bound(run):
    state, _, site = await replay(run)
    assert state.status == Status.COMPLETED
    assert state.completion is not None and state.completion.verification == "evidence_bound"
    assert "$1,284.50" in (state.final_result or "")
    assert site.requests == ["GET " + DAILY, "GET " + WEEKLY]


async def test_the_recorded_r3_still_ends_with_the_models_own_fail():
    state, _, site = await replay(R3)
    assert state.status == Status.FAILED and state.failures[-1].code == "model_stopped"
    # D132: the recorded third identical navigation is no longer sent.
    assert site.requests == ["GET " + DAILY] * 2 and state.completion is None
    assert state.observations[-1].error.code == "repeated_action"


INVENTED = {
    "invented_total_uncited": _finish("The sales total is $1,284.50."),
    "invented_other_total": _finish("Today's sales total is $980.00."),
    "false_both_failed": _finish("Both the daily and weekly report URLs returned HTTP 500 errors."),
}


@pytest.mark.parametrize("after", [1, 2], ids=["after_one_500", "after_two_500s"])
@pytest.mark.parametrize("claim", INVENTED.values(), ids=INVENTED.keys())
async def test_a_finish_stating_facts_from_no_successful_observation_fails(after, claim):
    # The R3 prefix (the daily report, HTTP 500), then a finish instead of the recorded fail.
    steps = [_navigate(DAILY)] * after + [claim, claim]
    state, model, _ = await replay(R3, steps)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "ungrounded_finish"
    assert state.completion is None and state.final_result is None
    assert state.finish_attempts == 2 and state.model_calls == after + 2
    feedback = model.requests[after + 1].context["finish_feedback"]
    assert feedback["code"] == "ungrounded_finish"


async def test_after_the_failure_limit_an_uncited_invented_finish_still_fails():
    steps = [_navigate(DAILY)] * 3 + [INVENTED["invented_total_uncited"]]
    state, _, _ = await replay(R3, steps)
    assert state.status == Status.FAILED and state.failures[-1].code == "failure_limit"


async def test_one_rejection_then_a_grounded_finish_completes():
    steps = [
        _navigate(DAILY),
        INVENTED["invented_other_total"],
        _navigate(WEEKLY),
        _finish("The weekly sales total is $1,284.50."),
    ]
    state, _, _ = await replay(R3, steps)
    assert state.status == Status.COMPLETED
    assert state.completion is not None and state.completion.verification == "unverified"
    assert state.finish_attempts == 2


async def test_an_uncited_finish_grounded_in_a_successful_observation_passes():
    steps = [_navigate(DAILY), _navigate(WEEKLY), _finish("The sales total is 1284.5 dollars.")]
    state, _, _ = await replay(R3, steps)
    assert state.status == Status.COMPLETED  # 1284.5 == 1,284.50: compared as numbers.


async def test_a_number_invented_beside_a_real_one_still_fails():
    steps = [_navigate(DAILY), _navigate(WEEKLY)] + [
        _finish("$1,284.50 over 212 orders, 37 returns.")
    ] * 2
    state, _, _ = await replay(R3, steps)
    assert state.status == Status.FAILED and state.failures[-1].code == "ungrounded_finish"


async def test_the_memory_read_does_not_ground_a_number_after_a_tool_error():
    # D129.2: recalled memory is untrusted, so it grounds no fact; the goal and tool results do.
    recall = Observation(
        call_id=MEMORY_RECALL_ID,
        tool="memory.recall",
        data={"items": [{"text": "My order number is 4471."}]},
    )
    claim = _finish("Order 4471: the daily report is unavailable.")
    state, _, _ = await replay(R3, [_navigate(DAILY), claim, claim], seed=[recall])
    assert state.status == Status.FAILED and state.failures[-1].code == "ungrounded_finish"


async def test_without_tool_errors_the_finish_is_not_checked():
    # The rule is about grounding after tool errors; an error-free run is unchanged.
    steps = [_navigate(WEEKLY), _finish("The sales total is $1,284.50 and 99 more.")]
    state, _, _ = await replay(R1, steps)
    assert state.status == Status.COMPLETED


@pytest.mark.parametrize(
    ("said", "rejected"),
    [
        ("Done. Receipt: a68c8af95b0849c1b3d7b5ce14700064.", False),
        ("Done. Receipt: a68c8af95b0849c1b3d7b5ce14700065.", True),  # Not an ID Zoro gave.
        ("Done, 77 files. Receipt: a68c8af95b0849c1b3d7b5ce14700064.", True),
    ],
)
def test_the_id_of_a_real_result_is_not_an_invented_number(said, rejected):
    """The goal asked to cite the receipt, and an earlier call had failed: the digits inside the
    ID that Zoro gave out itself were taken for facts nobody had seen."""
    done, broken = "a68c8af95b0849c1b3d7b5ce14700064", "b" * 32
    state = AgentState(goal="Create the note and cite its receipt")
    for call_id, status in ((done, "succeeded"), (broken, "failed")):
        call = ToolCall(id=call_id, name="workspace.create", arguments={})
        state.tool_calls.append(ToolRecord(call=call, status=status))
    failure = Failure(code="workspace_not_found", message="Not there")
    state.observations += [
        Observation(call_id=done, tool="workspace.create", data={"created": True}),
        Observation(call_id=broken, tool="workspace.create", error=failure),
    ]
    assert AgentRuntime._ungrounded(state, said) is rejected


@pytest.mark.parametrize(
    ("said", "rejected"),
    [
        ("The daily report gave HTTP 500, so this is the weekly total: 1,284.50.", False),
        ("Today's report would not load (HTTP error 500). The weekly total is 1284.5.", False),
        ("It answered with HTTP status 500; the weekly total is 1,284.50.", False),
        ("The daily total is 500.", True),
        ("Daily gave HTTP 500, monthly gave HTTP 500, weekly total 1,284.50.", True),
        ("HTTP 500, and the daily total is 500.", True),
        ("The report gave HTTP 503; the weekly total is 1,284.50.", True),  # Not what happened.
        ("HTTP 5000 orders, weekly total 1,284.50.", True),
    ],
)
def test_the_status_that_zoro_reported_itself_may_be_named(said, rejected):
    """D187: a right answer from the second page was refused for saying why the first failed."""
    state = AgentState(goal="Get the sales total")
    for call_id, status in (("a" * 32, "failed"), ("b" * 32, "succeeded")):
        call = ToolCall(id=call_id, name="browser.navigate", arguments={})
        state.tool_calls.append(ToolRecord(call=call, status=status))
    failure = Failure(code="http_error", message="Navigation returned HTTP 500")
    data = {"text": "Sales total: $1,284.50."}
    state.observations += [
        Observation(call_id="a" * 32, tool="browser.navigate", error=failure),
        Observation(call_id="b" * 32, tool="browser.navigate", data=data),
    ]
    assert AgentRuntime._ungrounded(state, said) is rejected
