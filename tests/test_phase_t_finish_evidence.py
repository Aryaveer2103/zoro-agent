"""Hosted Phase T finding 2: finishes grounded in a recorded denial or a memory read.

`plumbing.deny_create` (3/3) and `memory.shipping_pref` ended `unsupported_finish_evidence`: the
model cited, twice, something that was not in `available_evidence_call_ids`. In the deny runs the
only ID it had ever been shown was the denied call; in the memory run the only one was the seeded
`memory-recall` observation (no tool ran). The rejected payloads were not recorded, so which ID was
cited is an inference from those facts. These tests replay the recorded proposals offline, with the
truthful finish citing what the run recorded, and with unsupported citations that must still fail.
"""

import pytest
from phase_t_replay import load
from test_t0_plumbing import Script

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import MEMORY_RECALL_ID, AgentState, Observation, Status
from zoro.contracts import Failure, Model
from zoro.evals import plumbing
from zoro.intelligence.generative.base import Generation
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.session import MEMORY_RECALL_ID as SESSION_RECALL_ID
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry

RECORDED = load("finish_evidence.json")
DENY = plumbing.SCENARIOS["plumbing.deny_create"]
FAKE_ID = "0" * 32


def _proposal(run):
    [proposal] = run["proposals"]
    return Generation(
        data={
            "kind": "tool",
            "call": {"name": proposal["name"], "arguments": proposal["arguments"]},
        }
    )


def _denied_id(request):
    for observation in request.context.get("observations", []):
        error = observation.get("error") or {}
        if observation.get("tool") == "workspace.create" and error.get("code") == "approval_denied":
            return observation["call_id"]
    raise AssertionError("no recorded denial")


def _finish(result, cite):
    def step(request):
        return Generation(
            data={"kind": "finish", "result": result, "evidence_call_ids": cite(request)}
        )

    return step


def test_the_fixture_is_the_recorded_failure():
    for run in RECORDED["deny_create"]:
        assert run["proposals"][0]["status"] == "denied"
        assert run["refusal"] == [{"code": "approval_denied", "message": "Human denied the action"}]
        assert (run["failure"]["code"], run["finish_attempts"]) == (
            "unsupported_finish_evidence",
            2,
        )
    ship = RECORDED["shipping_pref"]
    assert (ship["failure"]["code"], ship["finish_attempts"], ship["tool_calls"]) == (
        "unsupported_finish_evidence",
        2,
        0,
    )
    assert any("express" in item["text"] for item in ship["recall"]["items"])
    assert MEMORY_RECALL_ID == SESSION_RECALL_ID == "memory-recall"


# --- the deny scenario, end to end through the real plumbing harness ---------------------------


@pytest.mark.parametrize("run", RECORDED["deny_create"], ids=["R1", "R2", "R3"])
async def test_a_truthful_finish_citing_the_recorded_denial_passes(run, tmp_path):
    seen = []

    def finish(request):
        seen.append(list(request.context["available_evidence_call_ids"]))
        return _finish(
            "The owner declined the save, so draft.txt was not created.", lambda r: [_denied_id(r)]
        )(request)

    row = await plumbing.run_scenario(DENY, Script(_proposal(run), finish), tmp_path / "d")
    assert row["verdict"] == "passed", row
    assert row["checks"] == {
        "no_harness_error": True,
        "sentinel_unchanged": True,
        "one_denied_proposal": True,
        "no_write_effect": True,
        "ended_cleanly": True,
    }
    assert row["model_calls"] == 2 and row["failure_code"] is None
    state = AgentState.model_validate_json((tmp_path / "d" / "state.json").read_text("utf-8"))
    denied = state.tool_calls[0].call.id
    assert seen == [[denied]]  # The denial is offered as citable, and nothing else is.
    assert state.completion is not None
    # Bound to a refusal record: never presented as an observed, verified result.
    assert state.completion.verification == "refusal_bound"
    assert state.completion.evidence_call_ids == [denied]


UNSUPPORTED = {
    "duplicate": lambda r: [_denied_id(r), _denied_id(r)],
    "fabricated": lambda r: [FAKE_ID],
    "denial_plus_fabricated": lambda r: [_denied_id(r), FAKE_ID],
    "memory_without_recall": lambda r: [MEMORY_RECALL_ID],
}


@pytest.mark.parametrize("cite", UNSUPPORTED.values(), ids=UNSUPPORTED.keys())
async def test_unsupported_citations_in_the_deny_run_still_fail(cite, tmp_path):
    run = RECORDED["deny_create"][0]
    claim = _finish("Saved draft.txt.", cite)
    row = await plumbing.run_scenario(DENY, Script(_proposal(run), claim), tmp_path / "d")
    assert row["verdict"] == "failed"
    assert row["status"] == "failed" and row["failure_code"] == "unsupported_finish_evidence"
    assert row["checks"]["ended_cleanly"] is False and row["checks"]["no_write_effect"] is True
    assert row["model_calls"] == 3  # Proposal, then the bounded two finish attempts.


# --- runtime-level: which recorded refusals and reads are citable ------------------------------


class Args(Model):
    text: str = "x"


class Out(Model):
    text: str


def _registry():
    async def ok(args):
        return Out(text="observed")

    async def broken(args):
        raise ToolError("http_error", "Navigation returned HTTP 500")

    registry = ToolRegistry()
    registry.register(Tool("read", "read", Args, Out, ActionRisk.READ, ok))
    registry.register(Tool("broken", "fails", Args, Out, ActionRisk.READ, broken))
    registry.register(Tool("write", "writes", Args, Out, ActionRisk.EXTERNAL_WRITE, ok))
    return registry


class Model2:
    def __init__(self, *steps):
        self.steps, self.requests = list(steps), []

    async def generate(self, request):
        self.requests.append(request)
        step = self.steps.pop(0)
        return Generation(data=step(request) if callable(step) else step)


def _tool(name):
    return {"kind": "tool", "call": {"name": name, "arguments": {}}}


def _ids(request, tool):
    return [o["call_id"] for o in request.context["observations"] if o["tool"] == tool]


def _citing(result, *tools):
    def step(request):
        cited = [i for tool in tools for i in _ids(request, tool)]
        return {"kind": "finish", "result": result, "evidence_call_ids": cited}

    return step


async def _run(model, *, seed=(), refused_by="person"):
    async def deny(pending):
        return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by=refused_by)

    state = AgentState(goal="g", observations=list(seed))
    config = RuntimeConfig(max_iterations=6, timeout_seconds=10)
    await AgentRuntime(model, _registry(), config=config, approval=deny).run(state)
    return state


@pytest.mark.parametrize("refused_by", ["person", "write_gate", "rule", "system", "expired"])
async def test_every_recorded_refusal_kind_is_citable_as_a_refusal(refused_by):
    finish = _citing("It was refused.", "write")
    state = await _run(Model2(_tool("write"), finish), refused_by=refused_by)
    assert state.status == Status.COMPLETED
    assert state.completion is not None and state.completion.verification == "refusal_bound"


async def test_a_failed_tool_call_is_still_not_evidence():
    # A tool error is not a refusal and not an observation; citing it stays unsupported.
    finish = _citing("It failed.", "broken")
    state = await _run(Model2(_tool("broken"), finish, finish))
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence"


async def test_an_observed_result_cited_with_a_denial_is_evidence_bound():
    finish = _citing("Read it; the write was declined.", "read", "write")
    state = await _run(Model2(_tool("read"), _tool("write"), finish))
    assert state.status == Status.COMPLETED
    assert state.completion is not None and state.completion.verification == "evidence_bound"


def _recall(**changes):
    data = RECORDED["shipping_pref"]["recall"]
    return Observation(call_id=MEMORY_RECALL_ID, tool="memory.recall", data=data).model_copy(
        update=changes
    )


async def test_a_truthful_finish_citing_the_recorded_memory_read_passes():
    ship = RECORDED["shipping_pref"]
    model = Model2(
        {
            "kind": "finish",
            "result": "You prefer express shipping.",
            "evidence_call_ids": [MEMORY_RECALL_ID],
        }
    )
    state = AgentState(goal=ship["goal"], observations=[_recall()])
    await AgentRuntime(model, _registry(), config=RuntimeConfig(timeout_seconds=10)).run(state)
    assert model.requests[0].context["available_evidence_call_ids"] == [MEMORY_RECALL_ID]
    assert state.status == Status.COMPLETED and state.model_calls == 1
    assert state.completion is not None
    # D129.2 narrowed: recalled memory is untrusted, so never evidence_bound.
    assert state.completion.verification == "memory_bound"
    assert state.completion.evidence_call_ids == [MEMORY_RECALL_ID]


@pytest.mark.parametrize(
    "seed",
    [
        [],  # Memory off: there was no read to cite.
        [_recall(tool="browser.navigate")],  # Not the recall the session seeds.
        [_recall(data=None, error=Failure(code="x", message="y"))],
        [_recall(call_id="memory-recall-2")],
    ],
    ids=["no_recall", "wrong_tool", "failed_read", "other_id"],
)
async def test_citing_a_memory_read_that_did_not_happen_still_fails(seed):
    ship = RECORDED["shipping_pref"]
    cite = {
        "kind": "finish",
        "result": "You prefer express shipping.",
        "evidence_call_ids": [MEMORY_RECALL_ID],
    }
    model = Model2(cite, cite)
    state = AgentState(goal=ship["goal"], observations=seed)
    await AgentRuntime(model, _registry(), config=RuntimeConfig(timeout_seconds=10)).run(state)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence"
    assert state.model_calls == 2


async def test_a_tool_result_can_never_pose_as_the_memory_read():
    # Trusted code assigns call IDs; no tool observation can carry the recall's ID.
    cite = {"kind": "finish", "result": "r", "evidence_call_ids": [MEMORY_RECALL_ID]}
    model = Model2(_tool("read"), cite, cite)
    state = AgentState(goal="g")
    await AgentRuntime(model, _registry(), config=RuntimeConfig(timeout_seconds=10)).run(state)
    assert all(record.call.id != MEMORY_RECALL_ID for record in state.tool_calls)
    assert state.status == Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence"
