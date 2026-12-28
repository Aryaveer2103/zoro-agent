"""Phase 7.1: the write gate in the shell. It decides nothing but refusals (D99)."""

import asyncio
import json

from autonomy_fakes import FakeAlignment
from test_runtime import ScriptedModel, action
from test_shell_core import Harness, write_then_finish

from zoro.autonomy.config import GateRules
from zoro.autonomy.gate import GateMode, WriteGate


def gated(tmp_path, mode, alignment=None, rules=None, model=None, **kw):
    h = Harness(tmp_path, model or write_then_finish(), **kw)
    gate = WriteGate(mode, rules or GateRules(), alignment, timeout_s=2.0)
    h.core.set_gate(gate)
    return h, gate


async def test_advisory_shows_the_card_at_once_and_the_view_lands_on_it(tmp_path):
    release = asyncio.Event()

    class Slow(FakeAlignment):
        async def judge(self, request):
            await release.wait()
            return await super().judge(request)

    h, _ = gated(tmp_path, GateMode.ADVISORY, Slow())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    assert card["gate"]["mode"] == "advisory" and card["gate"]["state"] == "checking"
    release.set()
    await h.until(lambda: h.view()["approval"]["gate"]["state"] == "clear")
    assert "not an approval" in h.view()["approval"]["gate"]["line"]
    assert h.effects == []  # a clear view executes nothing
    h.core.approve(card["call_id"])
    await h.finished()
    assert h.effects == ["x"]
    await h.stop()


async def test_advisory_concern_is_shown_but_the_person_can_still_approve(tmp_path):
    h, _ = gated(tmp_path, GateMode.ADVISORY, FakeAlignment(lambda r: True))
    await h.start()
    h.core.submit("write")
    await h.until(lambda: (h.view()["approval"] or {}).get("gate", {}).get("state") == "concern")
    gate = h.view()["approval"]["gate"]
    assert json.loads(gate["reason"]) == "does not serve the goal"  # exact, quoted data
    assert "this may not fit" in gate["line"]
    h.core.approve(h.view()["approval"]["call_id"])
    await h.finished()
    assert h.effects == ["x"]
    await h.stop()


async def test_enforcing_refusal_denies_before_any_card_and_nothing_runs(tmp_path):
    h, _ = gated(tmp_path, GateMode.ENFORCING, FakeAlignment(lambda r: True))
    await h.start()
    h.core.submit("write")
    await h.finished()
    assert h.effects == [] and "show" not in h.ui.calls
    assert "The write check refused this" in h.texts()
    assert any("write check refused" in s["text"] for s in h.view()["steps"])
    await h.stop()


async def test_enforcing_no_objection_still_asks_a_person(tmp_path):
    h, _ = gated(tmp_path, GateMode.ENFORCING, FakeAlignment())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    assert card["gate"]["state"] == "clear" and h.effects == []
    h.core.deny(card["call_id"])
    await h.finished()
    assert h.effects == []  # the gate never approved; the person's no stands
    await h.stop()


async def test_enforcing_fails_closed_when_the_check_cannot_run(tmp_path):
    for alignment in (FakeAlignment(error=RuntimeError("down")), None):
        h, _ = gated(tmp_path, GateMode.ENFORCING, alignment)
        await h.start()
        h.core.submit("write")
        await h.finished()
        assert h.effects == [] and "show" not in h.ui.calls
        assert "set to be strict" in h.texts()
        await h.stop()


async def test_advisory_that_cannot_run_shows_it_and_does_not_block(tmp_path):
    h, _ = gated(tmp_path, GateMode.ADVISORY, FakeAlignment(error=RuntimeError("down")))
    await h.start()
    h.core.submit("write")
    await h.until(
        lambda: (h.view()["approval"] or {}).get("gate", {}).get("state") == "unavailable"
    )
    h.core.approve(h.view()["approval"]["call_id"])
    await h.finished()
    assert h.effects == ["x"]
    await h.stop()


async def test_the_persons_rules_stop_a_write_in_every_mode_before_the_card(tmp_path):
    for mode in GateMode:
        h, _ = gated(tmp_path, mode, FakeAlignment(), rules=GateRules(block_tools=["write"]))
        await h.start()
        h.core.submit("write")
        await h.finished()
        assert h.effects == [] and "show" not in h.ui.calls, mode
        assert "One of your own rules stops this" in h.texts()
        await h.stop()


async def test_off_makes_no_model_call_and_shows_no_check(tmp_path):
    fake = FakeAlignment(lambda r: True)
    h, _ = gated(tmp_path, GateMode.OFF, fake)
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    assert "gate" not in card and fake.requests == []
    h.core.approve(card["call_id"])
    await h.finished()
    assert h.effects == ["x"]
    await h.stop()


async def test_the_card_check_and_the_execute_path_make_one_model_call(tmp_path):
    fake = FakeAlignment()
    h, _ = gated(tmp_path, GateMode.ENFORCING, fake)
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.core.approve(card["call_id"])
    await h.finished()
    assert len(fake.requests) == 1 and h.effects == ["x"]
    await h.stop()


async def test_the_request_the_check_saw_holds_the_goal_and_facts_only(tmp_path):
    fake = FakeAlignment()
    model = ScriptedModel(
        action("write", text="TYPED-SENTINEL"), {"kind": "finish", "result": "ok"}
    )
    h, _ = gated(tmp_path, GateMode.ENFORCING, fake, model=model)
    await h.start()
    h.core.submit("my goal here")
    card = await h.pending()
    h.core.approve(card["call_id"])
    await h.finished()
    sent = fake.requests[0].model_dump_json()
    assert json.loads(sent)["goal"] == "my goal here"
    assert "TYPED-SENTINEL" not in sent
    await h.stop()
