"""Phase K in the shell (D113-D114): off by default, started only by a decision card, each
knight's write on the normal card labelled with the knight, answered only for that exact call."""

import json

import pytest
from knight_fakes import Brain, Effects, factory_for, finish, tool
from test_shell_core import Harness

from zoro.intelligence.generative.base import Generation
from zoro.knights.requests import parse
from zoro.shell.knights_panel import OFF_NOTE, UNAVAILABLE

TOOLS = ("fake.read", "fake.write")


class Finisher:
    async def generate(self, request):
        return Generation(data={"kind": "finish", "result": "done"})


class FakeHub:
    """The person's selected model (D117: knights record this identity, never a placeholder)."""

    def view(self):
        return {"selected": "groq:openai/gpt-oss-120b", "choices": []}


class Rig:
    def __init__(self, tmp_path, brains=None, effects=None):
        self.h = Harness(tmp_path, Finisher())
        self.h.core.set_model_hub(FakeHub())
        self.effects = effects or Effects()
        if brains is not None:
            self.h.core.knights.factory_maker = lambda session: factory_for(brains, self.effects)
            self.h.core.knights.tools_of = lambda session: TOOLS

    async def ask(self, action, **params):
        return await self.h.core.knights_request(action, params)

    def view(self):
        return self.h.view()["knights"]

    def decision(self):
        return self.h.view()["memory"]["decision"]


@pytest.fixture
async def rig(tmp_path):
    brains = {
        "part-1": Brain(tool("fake.write", text="one"), finish("A")),
        "part-2": Brain(tool("fake.write", text="two"), finish("B")),
    }
    r = Rig(tmp_path, brains)
    await r.h.start()
    yield r
    await r.h.stop()


async def test_without_a_factory_knights_are_unavailable_and_start_refuses(tmp_path):
    r = Rig(tmp_path)
    await r.h.start()
    assert r.view() == {
        "available": False,
        "ready": False,
        "note": UNAVAILABLE,
        "running": False,
        "task": None,
        "limits": {"max_concurrent": 3, "max_knights": 6},
    }
    answer = await r.ask("start", goal="g", subgoals=["a", "b"])
    assert answer == {"ok": False, "error": UNAVAILABLE}
    await r.h.stop()


async def test_knights_are_off_and_start_only_opens_a_decision_card(rig):
    assert rig.view()["note"] == OFF_NOTE and rig.view()["task"] is None
    answer = await rig.ask("start", goal="Compare two shops", subgoals=["shop A", "shop B"])
    assert answer == {"ok": True, "decision": True}
    card = rig.decision()
    assert card["kind"] == "knights.start"
    facts = dict(card["facts"])
    assert facts["Goal"] == json.dumps("Compare two shops")
    assert facts["Subgoals"] == json.dumps("1. shop A\n2. shop B")
    assert "not been measured" in card["line"]
    assert rig.view()["running"] is False and rig.effects.rows == []
    rig.h.core.memory_decide(card["decision_id"], False)
    await rig.h.until(lambda: rig.decision() is None)
    assert rig.view()["task"] is None and rig.effects.rows == []


async def test_each_knight_write_asks_on_a_labelled_card_for_that_call_only(rig):
    await rig.ask("start", goal="Compare two shops", subgoals=["shop A", "shop B"])
    rig.h.core.memory_decide(rig.decision()["decision_id"], True)
    first = await rig.h.pending()
    assert first["knight"]["name"] == "Ash" and first["tool"] == "fake.write"
    assert "Ash" in first["knight"]["line"]
    facts = dict(first["facts"])
    assert facts["Knight"].startswith("Ash (knight 1 of 2")
    assert facts["Why"] == json.dumps("Compare two shops\nYour part: shop A")
    assert rig.view()["task"]["approvals"][0]["knight"] == "Ash"
    # Answering with any other call ID does nothing.
    rig.h.core.approve("f" * 32)
    assert rig.effects.rows == []
    rig.h.core.approve(first["call_id"])
    await rig.h.until(
        lambda: (rig.h.view()["approval"] or {}).get("call_id") not in (None, first["call_id"])
    )
    second = rig.h.view()["approval"]
    assert second["knight"]["name"] == "Briar"
    await rig.h.until(lambda: bool(rig.effects.rows))
    assert rig.effects.rows == [("Ash", "fake.write", "one")]
    rig.h.core.deny(second["call_id"])
    await rig.h.finished()
    assert rig.effects.rows == [("Ash", "fake.write", "one")]
    task = rig.view()["task"]
    assert task["state"] == "done"
    assert [k["state"] for k in task["knights"]] == ["done", "done"]
    assert rig.h.view()["result"]["status"] == "completed"


async def test_cancel_stops_every_knight_and_refuses_their_cards(rig):
    await rig.ask("start", goal="Compare", subgoals=["shop A", "shop B"])
    rig.h.core.memory_decide(rig.decision()["decision_id"], True)
    card = await rig.h.pending()
    assert (await rig.ask("cancel")) == {"ok": True, "data": {}}
    await rig.h.finished()
    assert rig.h.view()["approval"] is None
    rig.h.core.approve(card["call_id"])
    assert rig.effects.rows == []
    task = rig.view()["task"]
    assert task["state"] == "cancelled"
    assert {k["state"] for k in task["knights"]} == {"cancelled"}
    assert task["leases"] == {"desktop": None, "microphone": None}
    assert rig.h.view()["result"]["status"] == "cancelled"


async def test_a_second_start_while_knights_run_is_refused(rig):
    await rig.ask("start", goal="Compare", subgoals=["a", "b"])
    rig.h.core.memory_decide(rig.decision()["decision_id"], True)
    await rig.h.pending()
    answer = await rig.ask("start", goal="Again", subgoals=["a", "b"])
    assert answer["ok"] is False
    await rig.ask("cancel")
    await rig.h.finished()


@pytest.mark.parametrize(
    "action,params",
    [
        ("start", {"goal": "g", "subgoals": ["only one"]}),
        ("start", {"goal": "g", "subgoals": ["a"] * 7}),
        ("start", {"goal": "g", "subgoals": ["a", "b"], "approve": True}),
        ("start", {"goal": "", "subgoals": ["a", "b"]}),
        ("approve", {}),
        ("lease", {"to": "Briar"}),
        ("cancel", {"knight": "Ash"}),
    ],
)
def test_requests_are_strict(action, params):
    with pytest.raises(ValueError):
        parse(action, params)
