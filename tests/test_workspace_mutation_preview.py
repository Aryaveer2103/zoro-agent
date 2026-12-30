"""Approval detail limits, shell cards, and unchanged voice authority."""

import asyncio
import json
from pathlib import Path

import pytest
from test_shell_core import FakeUi

from zoro import approval_view
from zoro.policy.approvals import PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog
from zoro.tools.base import ApprovalDisplay, ToolCall


@pytest.mark.parametrize(
    "details", [("x",) * 20_001, ("x" * 2049,), tuple("x" * 1100 for _ in range(500))]
)
def test_detail_caps(details):
    with pytest.raises(ValueError):
        ApprovalDisplay(fields=(), consequence="preview", details=details)


async def test_shell_publishes_entire_plan_and_preserves_arming():
    log, ui = EventLog(), FakeUi()
    core = ShellCore(log, ui, arming_s=0, expiry_s=10)
    # Phase U (D74): the card's facts must agree with the call, as prepare() produces them.
    moves = [{"source": f"source-{i}", "destination": f"destination-{i}"} for i in range(500)]
    call = ToolCall(name="workspace.organise", arguments={"moves": moves})
    details = tuple(f"source-{i} -> destination-{i}" for i in range(500))
    pending = PendingApproval(
        call=call,
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Plan", "500 moves; 0 new folders"),),
            consequence="Move exactly this plan",
            details=details,
        ),
    )
    task = asyncio.create_task(core._ask(pending))
    await asyncio.sleep(0)
    card = log.read(0)["view"]["approval"]
    assert len(card["details"]) == 500
    assert card["details"][-1] == json.dumps(details[-1])
    core.approve(call.id)
    assert (await task).approved


def test_details_are_json_escaped_and_ui_uses_scrollable_text():
    pending = PendingApproval(
        call=ToolCall(name="workspace.organise"),
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Plan", "1 move"),), consequence="Move", details=("<script>\u202e\x00",)
        ),
    )
    view = approval_view.build(pending)
    assert "\\u202e" in view.details[0] and "\\u0000" in view.details[0]
    folder = Path("src/zoro/shell/ui")
    js = (folder / "app.js").read_text(encoding="utf-8")
    # Only as text. Hidden characters stay visible: see test_shell_ui_browser.py.
    assert "details.appendChild(textOf(readable(line)" in js and "innerHTML" not in js
    assert "overflow: auto" in (folder / "app.css").read_text(encoding="utf-8")
    assert 'id="card-details"' in (folder / "index.html").read_text(encoding="utf-8")


async def test_cli_prints_every_plan_pair_before_asking(monkeypatch, capsys):
    from zoro import cli

    pending = PendingApproval(
        call=ToolCall(name="workspace.organise"),
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(
            fields=(("Plan", "500 moves"),),
            consequence="Move",
            details=tuple(f"from-{i} -> to-{i}" for i in range(500)),
        ),
    )

    def deny(prompt):
        output = capsys.readouterr().err
        assert "from-0 -> to-0" in output and "from-499 -> to-499" in output
        return "no"

    monkeypatch.setattr(cli, "input", deny, raising=False)
    assert not (await cli._prompt_approval(pending)).approved


def test_voice_bridge_has_no_new_approval_authority():
    from zoro.voice.controller import VoiceController

    assert not hasattr(VoiceController, "approve")
    assert not hasattr(VoiceController, "undo")
