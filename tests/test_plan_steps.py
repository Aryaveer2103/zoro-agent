"""Several planned steps per model call (D131), the repeat guard (D132), denials (D133) and the
finish protocol (D134). Every step of a plan is still one prepared, policy-checked call."""

import json

import httpx
import pytest
from test_runtime import ScriptedModel, action
from test_tools import EchoArgs, EchoResult

from zoro.agent.context import build_request
from zoro.agent.decisions import MAX_PLAN_STEPS
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Observation, Status
from zoro.contracts import JsonObject, Model
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.intelligence.generative.compatible import (
    MAX_PLAN_CALLS,
    CompatibleProvider,
    _tool_action,
)
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry


class ElementArgs(Model):
    element_id: str
    text: str = ""


class Page(Model):
    url: str
    elements: list[JsonObject]


class Recorder:
    """Keeps every request and answers from a script; a callable step sees the request."""

    def __init__(self, *steps):
        self.steps, self.requests = list(steps), []

    async def generate(self, request):
        self.requests.append(request)
        step = self.steps.pop(0)
        return Generation(data=step(request) if callable(step) else step)


def plan(*calls):
    return {"kind": "plan", "calls": [{"name": n, "arguments": a} for n, a in calls]}


def finish(text="done", ids=()):
    return {"kind": "finish", "result": text, "evidence_call_ids": list(ids)}


def build(model, *, risk=ActionRisk.READ, handler=None, approval=None, idempotent=False, **config):
    ran = []

    async def echo(args):
        ran.append(args.text)
        if handler is not None:
            return await handler(args)
        return EchoResult(text=args.text)

    registry = ToolRegistry()
    registry.register(Tool("echo", "Echo", EchoArgs, EchoResult, risk, echo, idempotent=idempotent))
    return AgentRuntime(model, registry, approval=approval, config=RuntimeConfig(**config)), ran


async def test_a_plan_runs_in_order_with_one_model_call():
    model = Recorder(plan(("echo", {"text": "a"}), ("echo", {"text": "b"})), finish("a b"))
    runtime, ran = build(model)
    state = await runtime.run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED and ran == ["a", "b"]
    assert state.model_calls == 2 and [r.status for r in state.tool_calls] == ["succeeded"] * 2
    assert len({r.call.id for r in state.tool_calls}) == 2


async def test_a_plan_stops_at_the_first_failed_step_and_says_what_was_skipped():
    async def handler(args):
        if args.text == "b":
            raise ToolError("boom", "It broke")
        return EchoResult(text=args.text)

    model = Recorder(plan(*(("echo", {"text": t}) for t in "abcd")), finish("a"))
    runtime, ran = build(model, handler=handler)
    state = await runtime.run(AgentState(goal="g"))
    assert ran == ["a", "b"] and len(state.tool_calls) == 2
    note = model.requests[1].context["plan_feedback"]
    assert note["ran"] == 2 and note["skipped"] == ["echo", "echo"] and note["reason"] == "boom"
    assert "plan_feedback" not in model.requests[0].context


async def test_every_write_in_a_plan_asks_on_its_own_and_a_no_stops_the_rest():
    asked = []

    async def approval(pending):
        asked.append(pending.call.arguments["text"])
        return ApprovalDecision(call_id=pending.call.id, approved=len(asked) == 1)

    model = Recorder(plan(*(("echo", {"text": t}) for t in "abc")), finish("partly"))
    runtime, ran = build(model, risk=ActionRisk.EXTERNAL_WRITE, approval=approval)
    state = await runtime.run(AgentState(goal="g"))
    assert asked == ["a", "b"] and ran == ["a"]
    assert [r.status for r in state.tool_calls] == ["succeeded", "denied"]


def pages(*views, risk=ActionRisk.READ):
    """A fake page tool: call n returns views[n] (name of e1, name of e2)."""
    clicked, left = [], list(views)

    async def click(args):
        clicked.append(args.element_id)
        names = left.pop(0)
        return Page(
            url="http://shop.test/",
            elements=[
                {"id": f"s1e{i + 1}", "role": "button", "name": n} for i, n in enumerate(names) if n
            ],
        )

    registry = ToolRegistry()
    registry.register(Tool("page.click", "Click", ElementArgs, Page, risk, click))
    return registry, clicked


@pytest.mark.parametrize("after", [("Next", "Delete everything"), ("Next", None)])
async def test_a_target_that_changed_or_vanished_stops_the_plan(after):
    registry, clicked = pages(("Next", "Save"), after, ("Next", "Save"))
    model = Recorder(
        action("page.click", element_id="s1e1"),
        plan(
            ("page.click", {"element_id": "s1e1", "text": "x"}),
            ("page.click", {"element_id": "s1e2"}),
        ),
        finish(),
    )
    state = await AgentRuntime(model, registry).run(AgentState(goal="g"))
    assert clicked == ["s1e1", "s1e1"]  # s1e2 never ran: it is not what the model saw.
    assert model.requests[2].context["plan_feedback"]["reason"] == "target_changed"
    assert state.status == Status.COMPLETED


async def test_a_write_planned_beside_its_own_sources_waits_for_them():
    """D148: live, a model planned "read the notes, write the report" in one answer, so the report
    was written before anything had been read. The write is decided again after the reading."""
    wrote = []

    async def look(args):
        return EchoResult(text="the fact")

    async def write(args):
        wrote.append(args.text)
        return EchoResult(text=args.text)

    async def yes(pending):
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    registry = ToolRegistry()
    registry.register(Tool("look", "Look", EchoArgs, EchoResult, ActionRisk.READ, look))
    registry.register(Tool("save", "Save", EchoArgs, EchoResult, ActionRisk.LOCAL_WRITE, write))
    model = Recorder(
        plan(("look", {"text": "a"}), ("save", {"text": ""}), ("look", {"text": "b"})),
        plan(("save", {"text": "the fact"}), ("look", {"text": "b"})),
        finish("saved"),
    )
    state = await AgentRuntime(model, registry, approval=yes).run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED and wrote == ["the fact"]
    told = model.requests[1].context["plan_feedback"]
    assert told["reason"] == "write_after_read" and told["skipped"] == ["save", "look"]


async def test_an_unchanged_target_continues():
    registry, clicked = pages(("Next", "Save"), ("Next", "Save"), ("Next", "Save"))
    model = Recorder(
        action("page.click", element_id="s1e1"),
        plan(
            ("page.click", {"element_id": "s1e1", "text": "x"}),
            ("page.click", {"element_id": "s1e2"}),
        ),
        finish(),
    )
    await AgentRuntime(model, registry).run(AgentState(goal="g"))
    assert clicked == ["s1e1", "s1e1", "s1e2"]


# --- the adapter -----------------------------------------------------------------------------

NAMES = {"finish": "finish", "fail": "fail", "plan": "plan", "a_b": "a.b", "c": "c"}


def wire(*calls):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "message": {
                        "tool_calls": [
                            {
                                "type": "function",
                                "function": {"name": n, "arguments": json.dumps(a)},
                            }
                            for n, a in calls
                        ]
                    }
                }
            ]
        },
    )


def test_parallel_calls_become_a_plan_and_a_premature_finish_is_dropped():
    data, _ = _tool_action(wire(("a_b", {"x": 1}), ("c", {}), ("finish", {"result": "r"})), NAMES)
    assert data == {
        "kind": "plan",
        "calls": [{"name": "a.b", "arguments": {"x": 1}}, {"name": "c", "arguments": {}}],
    }
    data, _ = _tool_action(wire(("c", {}), ("finish", {"result": "r"})), NAMES)
    assert data == {"kind": "tool", "call": {"name": "c", "arguments": {}}}


def test_the_plan_function_maps_names_back_and_is_bounded():
    steps = [{"tool": "a_b", "arguments": {"x": n}} for n in range(MAX_PLAN_STEPS + 3)]
    data, _ = _tool_action(wire(("plan", {"steps": steps})), NAMES)
    assert data["kind"] == "plan" and len(data["calls"]) == MAX_PLAN_STEPS
    assert data["calls"][0] == {"name": "a.b", "arguments": {"x": 0}}


@pytest.mark.parametrize(
    "calls",
    [
        [("finish", {"result": "a"}), ("finish", {"result": "b"})],
        [("c", {}), ("unknown", {})],
        [("plan", {"steps": []})],
        [("plan", {"steps": [{"tool": "finish", "arguments": {}}]})],
        [("plan", {"steps": [{"tool": "plan", "arguments": {}}]})],
    ],
)
def test_ambiguous_or_unknown_plans_are_rejected(calls):
    with pytest.raises(ProviderError) as caught:
        _tool_action(wire(*calls), NAMES)
    assert caught.value.code == "invalid_model_output" and caught.value.detail


async def test_the_repair_reason_survives_the_key_scrubbing_path():
    transport = httpx.MockTransport(
        lambda r: httpx.Response(200, json={"choices": [{"message": {"content": "hi"}}]})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        provider = CompatibleProvider(
            client, base_url="http://m.test", model="m", api_key="k" * 20, action_format="tools"
        )
        request = build_request(
            AgentState(goal="g"),
            instructions="i",
            tools=[],
            iteration=1,
            max_iterations=2,
            available_evidence_call_ids=[],
            finish_feedback=None,
            max_input_bytes=24000,
        )
        with pytest.raises(ProviderError) as caught:
            await provider.generate(request)
    assert caught.value.detail and "No function was called" in caught.value.detail


async def test_a_repair_is_available_again_after_a_valid_action_but_stays_bounded():
    bad = {"kind": "invented"}
    runtime, _ = build(ScriptedModel(bad, action(text="a"), bad, action(text="b"), finish("a")))
    state = await runtime.run(AgentState(goal="g"))
    assert state.status == Status.COMPLETED
    runtime, _ = build(ScriptedModel(bad, bad))
    assert (await runtime.run(AgentState(goal="g"))).failures[-1].code == "invalid_model_output"
    steps = [s for n in range(6) for s in (bad, action(text=str(n)))]
    runtime, _ = build(ScriptedModel(*steps), max_iterations=12)
    state = await runtime.run(AgentState(goal="g"))
    assert state.status == Status.FAILED and state.failures[-1].code == "invalid_model_output"
    assert sum(f.code == "invalid_model_output" for f in state.failures) <= 5


# --- repeats ---------------------------------------------------------------------------------


async def test_an_identical_failing_write_is_not_run_again():
    async def handler(args):
        raise ToolError("boom", "It broke")

    runtime, ran = build(
        ScriptedModel(*[action(text="a")] * 2, {"kind": "fail", "reason": "stuck"}),
        risk=ActionRisk.LOCAL_WRITE,
        handler=handler,
        approval=_yes,
    )
    state = await runtime.run(AgentState(goal="g"))
    assert ran == ["a"]
    assert state.observations[-1].error.code == "repeated_action"


async def test_an_identical_failing_read_gets_one_more_try_then_the_run_ends():
    async def handler(args):
        raise ToolError("wait_timeout", "Not there")

    runtime, ran = build(ScriptedModel(*[action(text="a")] * 9), handler=handler)
    state = await runtime.run(AgentState(goal="g"))
    assert ran == ["a", "a"] and state.failures[-1].code == "failure_limit"
    assert state.model_calls == 4


async def test_progress_makes_a_failed_action_allowed_again():
    broken = [True]

    async def handler(args):
        if args.text == "open" and broken[0]:
            raise ToolError("action_timeout", "Covered")
        broken[0] = args.text != "accept" and broken[0]
        return EchoResult(text=args.text)

    steps = [action(text="open"), action(text="accept"), action(text="open"), finish("open")]
    runtime, ran = build(
        ScriptedModel(*steps), risk=ActionRisk.EXTERNAL_WRITE, handler=handler, approval=_yes
    )
    state = await runtime.run(AgentState(goal="g"))
    assert ran == ["open", "accept", "open"] and state.status == Status.COMPLETED


async def test_the_same_read_with_the_same_result_is_refused_the_third_time():
    runtime, ran = build(ScriptedModel(*[action(text="a")] * 3, finish("a")))
    state = await runtime.run(AgentState(goal="g"))
    assert ran == ["a", "a"] and state.observations[2].error.code == "repeated_action"


async def test_an_idempotent_write_that_already_holds_is_not_repeated():
    runtime, ran = build(
        ScriptedModel(*[action(text="a")] * 2, finish("a")),
        risk=ActionRisk.EXTERNAL_WRITE,
        approval=_yes,
        idempotent=True,
    )
    state = await runtime.run(AgentState(goal="g"))
    assert ran == ["a"] and state.observations[1].error.code == "already_done"


async def test_repeats_inside_one_plan_are_deliberate():
    model = Recorder(plan(*[("echo", {"text": "+"})] * 3), finish("three"))
    runtime, ran = build(model, risk=ActionRisk.EXTERNAL_WRITE, approval=_yes)
    await runtime.run(AgentState(goal="g"))
    assert ran == ["+", "+", "+"]


async def _yes(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=True)


# --- denials ---------------------------------------------------------------------------------


async def test_a_declined_action_is_never_asked_again_unchanged():
    asked = []

    async def no(pending):
        asked.append(pending.call.id)
        return ApprovalDecision(call_id=pending.call.id, approved=False)

    model = Recorder(action(text="a"), action(text="a"), finish("It was declined."))
    runtime, ran = build(model, risk=ActionRisk.LOCAL_WRITE, approval=no)
    state = await runtime.run(AgentState(goal="g"))
    assert len(asked) == 1 and ran == []
    assert state.observations[1].error.code == "already_declined"
    assert state.status == Status.COMPLETED


async def test_two_declines_withdraw_the_tools():
    async def no(pending):
        return ApprovalDecision(call_id=pending.call.id, approved=False)

    model = Recorder(action(text="a"), action(text="b"), finish("Both declined."))
    runtime, _ = build(model, risk=ActionRisk.LOCAL_WRITE, approval=no)
    state = await runtime.run(AgentState(goal="g"))
    assert model.requests[2].context["final_turn"]["code"] == "declined"
    assert model.requests[2].context["tools"] == []
    assert state.status == Status.COMPLETED


# --- finish ----------------------------------------------------------------------------------


async def test_a_bad_citation_is_told_how_to_repair_it_and_a_second_one_still_fails():
    good = Recorder(action(text="hi"), finish("hi", ["x"]), finish("hi"))
    runtime, _ = build(good)
    state = await runtime.run(AgentState(goal="g"))
    assert "available_evidence_call_ids" in good.requests[2].context["finish_feedback"]["message"]
    assert state.completion.verification == "unverified"
    runtime, _ = build(ScriptedModel(action(text="hi"), finish("hi", ["x"]), finish("hi", ["y"])))
    state = await runtime.run(AgentState(goal="g"))
    assert state.failures[-1].code == "unsupported_finish_evidence" and state.completion is None


# --- what the model sees ---------------------------------------------------------------------


def view(call_id, url, text, name="Go"):
    return Observation(
        call_id=call_id,
        tool="browser.click",
        data={
            "url": url,
            "title": "t",
            "text": text,
            "elements": [{"id": "s1e1", "role": "button", "name": name, "attributes": {}}],
        },
    )


def test_only_the_newest_page_keeps_its_elements_and_repeated_pages_their_text():
    state = AgentState(goal="g")
    state.observations = [
        view("1", "http://a.test/", "A one"),
        view("2", "http://b.test/", "B one"),
        view("3", "http://a.test/", "A two"),
    ]
    request = build_request(
        state,
        instructions="i",
        tools=[],
        iteration=1,
        max_iterations=5,
        available_evidence_call_ids=[],
        finish_feedback=None,
        max_input_bytes=24000,
    )
    first, second, third = request.context["observations"]
    assert "elements" not in first["data"] and "text" not in first["data"]
    assert "elements" not in second["data"] and second["data"]["text"] == "B one"
    assert third["data"]["elements"] and third["data"]["text"] == "A two"
    assert state.observations[0].data["text"] == "A one"  # Canonical state is untouched.


def test_the_adapter_and_the_action_schema_agree_on_the_plan_bound():
    assert MAX_PLAN_CALLS == MAX_PLAN_STEPS
