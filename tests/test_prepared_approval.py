"""D10/D11: local writes ask; prepared displays stay bounded and outside model input."""

import json
from dataclasses import FrozenInstanceError

import pytest
from test_runtime import RecordingModel, action
from test_tools import EchoArgs, EchoResult, echo_tool

from zoro import cli
from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState, Status
from zoro.evals.runner import FixtureWritePolicy
from zoro.policy.approvals import ApprovalDecision, ApprovalTarget, Outcome, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.tools import base
from zoro.tools.base import Tool, ToolCall, ToolError
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry


@pytest.mark.parametrize(
    ("risk", "expected"),
    [(ActionRisk.EXTERNAL_WRITE, Outcome.ALLOW), (ActionRisk.LOCAL_WRITE, Outcome.ASK_USER)],
)
def test_fixture_policy_keeps_only_its_external_write_override(risk, expected):
    assert FixtureWritePolicy().evaluate(risk) == expected


@pytest.mark.parametrize("approved", [None, True, False])
async def test_local_write_pauses_or_runs_once_only_when_approved(approved):
    ran, asked = [], []

    async def execute(args):
        ran.append(args.text)
        return EchoResult(text=args.text)

    async def decide(pending):
        asked.append(pending)
        assert state.status == Status.WAITING_APPROVAL and ran == []
        assert pending.risk == ActionRisk.LOCAL_WRITE
        return ApprovalDecision(call_id=pending.call.id, approved=approved)

    registry = ToolRegistry()
    registry.register(Tool("local", "local", EchoArgs, EchoResult, ActionRisk.LOCAL_WRITE, execute))
    model = RecordingModel(action("local", text="original"), {"kind": "finish", "result": "done"})
    state = AgentState(goal="write locally")
    await AgentRuntime(model, registry, approval=None if approved is None else decide).run(state)
    assert ran == (["original"] if approved else [])
    assert len(asked) == (0 if approved is None else 1)
    if approved is None:
        assert state.status == Status.WAITING_APPROVAL
        assert state.tool_calls[0].status == "awaiting_approval"
        assert state.pending_approval.risk == ActionRisk.LOCAL_WRITE
        assert len(model.requests) == 1
    else:
        assert state.status == Status.COMPLETED
        assert state.tool_calls[0].status == ("succeeded" if approved else "denied")
        assert len(model.requests) == 2


async def test_registered_screenshot_asks_without_starting_a_browser():
    class UnusedBrowser:
        async def screenshot(self):
            pytest.fail("An unapproved screenshot must not run")

    registry = ToolRegistry()
    register_browser_tools(registry, UnusedBrowser())
    assert registry.prepare(ToolCall(name="browser.screenshot")).spec.risk == ActionRisk.LOCAL_WRITE
    state = AgentState(goal="take a screenshot")
    await AgentRuntime(RecordingModel(action("browser.screenshot")), registry).run(state)
    assert state.status == Status.WAITING_APPROVAL
    assert state.pending_approval.call.name == "browser.screenshot"
    assert state.pending_approval.risk == ActionRisk.LOCAL_WRITE
    assert state.tool_calls[0].status == "awaiting_approval" and state.observations == []


def display(fields=(("Path", "original"),), consequence="One local file will be created."):
    # Resolve at test time so missing display support does not hide D10's behavioral reds.
    return base.ApprovalDisplay(fields=fields, consequence=consequence)


@pytest.mark.parametrize("approved", [True, False])
async def test_prepared_display_reaches_callback_once_and_never_enters_model_request(approved):
    built, ran, seen = [], [], []

    def build(args):
        built.append(args.text)
        return display((("Prepared path", args.text),), "DISPLAY_ONLY_CONSEQUENCE")

    async def execute(args):
        ran.append(args.text)
        return EchoResult(text=args.text)

    async def decide(pending):
        seen.append(pending.display)
        assert pending.display == display(
            (("Prepared path", "original"),), "DISPLAY_ONLY_CONSEQUENCE"
        )
        pending.call.arguments["text"] = "changed after prepare"
        assert pending.display.fields == (("Prepared path", "original"),)
        return ApprovalDecision(call_id=pending.call.id, approved=approved)

    registry = ToolRegistry()
    registry.register(
        Tool(
            "local",
            "local",
            EchoArgs,
            EchoResult,
            ActionRisk.LOCAL_WRITE,
            execute,
            approval_display=build,
        )
    )
    model = RecordingModel(action("local", text="original"), {"kind": "finish", "result": "done"})
    state = AgentState(goal="write locally")
    await AgentRuntime(model, registry, approval=decide).run(state)
    assert state.status == Status.COMPLETED and built == ["original"] and len(seen) == 1
    assert ran == (["original"] if approved else [])
    assert len(model.requests) == 2
    for request in model.requests:
        serialized = request.model_dump_json()
        assert '"display"' not in serialized and '"approval_display"' not in serialized
        assert "Prepared path" not in serialized and "DISPLAY_ONLY_CONSEQUENCE" not in serialized
    if not approved:
        assert "approval_denied" in model.requests[-1].model_dump_json()


async def test_display_defaults_to_none_for_existing_tools_and_pending_approvals():
    call = ToolCall(name="echo", arguments={"text": "hello"})
    prepared = echo_tool().prepare(call)
    assert prepared.approval_display is None
    assert PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE).display is None
    assert (await prepared.execute()).text == "hello"


def test_display_is_immutable_and_snapshots_the_supplied_fields():
    fields = [["Path", "original"]]
    prepared_display = display(fields)
    fields[0][1] = "changed"
    fields.append(["Extra", "changed"])
    assert prepared_display.fields == (("Path", "original"),)
    with pytest.raises(FrozenInstanceError):
        prepared_display.consequence = "changed"
    with pytest.raises(TypeError):
        prepared_display.fields[0][1] = "changed"


@pytest.mark.parametrize(
    ("fields", "consequence"),
    [
        (tuple(("L", "v") for _ in range(5)), "ok"),
        ((("\u00e9", "v"),), "ok"),
        ((("L" * 33, "v"),), "ok"),
        ((("L", "v" * 1023),), "ok"),  # JSON quotes count: 1,025 bytes.
        ((("L", "\u202e" * 171),), "ok"),  # Escaped size, not source length.
        (tuple(("L", "v" * 898 + ("v" if i == 0 else "")) for i in range(4)), "ok"),
        ((), "c" * 161),
        ((), "\u202e"),
    ],
    ids=[
        "five-fields",
        "non-ascii-label",
        "long-label",
        "long-value",
        "escaped-value",
        "total-3601",
        "long-consequence",
        "non-ascii-consequence",
    ],
)
def test_display_caps_reject_at_construction(fields, consequence):
    with pytest.raises(ValueError):
        display(fields, consequence)


def capped_hostile_display():
    hostile = "\n\x1b[31m\u202e"
    value = hostile + "x" * (1024 - len(json.dumps(hostile, ensure_ascii=True)))
    assert len(json.dumps(value, ensure_ascii=True).encode("ascii")) == 1024
    fields = tuple(("L" * 32, value if i < 3 else "x" * 526) for i in range(4))
    assert sum(len(json.dumps(v, ensure_ascii=True)) for _, v in fields) == 3600
    return display(fields, "C" * 160)


async def test_cli_display_escapes_hostile_values_at_all_caps_without_raw_arguments(
    monkeypatch, capsys
):
    asked = []

    def read(prompt):
        asked.append(prompt)
        return "no"

    monkeypatch.setattr(cli, "input", read, raising=False)
    prepared_display = capped_hostile_display()
    call = ToolCall(name="t" * 100, arguments={"raw_secret": "DO_NOT_PRINT_ARGUMENTS"})
    pending = PendingApproval(call=call, risk=ActionRisk.LOCAL_WRITE, display=prepared_display)
    assert not (await cli._prompt_approval(pending)).approved
    output = capsys.readouterr().err
    for line in [*output.splitlines(), *asked]:
        assert line.isascii() and len(line.encode("ascii")) <= 4096
        assert "\x1b" not in line and "\n" not in line and "\u202e" not in line
        assert "raw_secret" not in line and "DO_NOT_PRINT_ARGUMENTS" not in line
        assert call.name in line and "local_write" in line
        assert prepared_display.consequence in line
        for label, value in prepared_display.fields:
            assert label in line and json.dumps(value, ensure_ascii=True) in line
    assert "\\n\\u001b[31m\\u202e" in output


@pytest.mark.parametrize("risk", [ActionRisk.EXTERNAL_WRITE, ActionRisk.LOCAL_WRITE])
async def test_cli_without_display_preserves_d9_with_a_risk_specific_sentence(
    risk, monkeypatch, capsys
):
    asked = []

    def read(prompt):
        asked.append(prompt)
        return "no"

    monkeypatch.setattr(cli, "input", read, raising=False)
    call = ToolCall(name="browser.click", arguments={"element_id": "s1e2"})
    target = ApprovalTarget(
        role="button", name='Close "my" account \u00e9', origin="https://shop.example.com"
    )
    await cli._prompt_approval(PendingApproval(call=call, risk=risk, target=target))
    # Hosted Phase T finding 1: the line names the page's origin after the element.
    subject = 'button "Close \\"my\\" account \u00e9" (element s1e2) at https://shop.example.com'
    args = '{"element_id": "s1e2"}'
    sentence = (
        "it may change the page or send something to this website"
        if risk == ActionRisk.EXTERNAL_WRITE
        else "it may change files on this computer"
    )
    assert capsys.readouterr().err == (
        f"Approval required: browser.click on {subject} {args} (risk: {risk}; {sentence}).\n"
    )
    assert asked == [f"Approve browser.click on {subject} {args} ({risk})? [yes/no]: "]


def test_display_builder_runs_only_after_arguments_validate():
    built = []

    def build(args):
        built.append(args.text)
        return display()

    tool = Tool(
        "local",
        "local",
        EchoArgs,
        EchoResult,
        ActionRisk.LOCAL_WRITE,
        echo_tool().handler,
        approval_display=build,
    )
    with pytest.raises(ToolError):
        tool.prepare(ToolCall(name="local", arguments={"text": 3}))
    assert built == []
