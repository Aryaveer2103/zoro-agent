"""The window's core with one task's permission, limit, relay, receipt and Rewind (D151-D156)."""

import asyncio
import dataclasses
import sys

import pytest
from test_plan_steps import Recorder, plan
from test_shell_core import Harness
from test_task_run import Model, create, edit, files, finish, home, opened, said  # noqa: F401
from workspace_platform import REAL_WORKSPACE

from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.task.run import Habits, save_habits

pytestmark = [
    REAL_WORKSPACE,
    pytest.mark.skipif(sys.platform == "win32", reason="Linux only for now"),
]


@pytest.fixture
async def window(home, tmp_path):  # noqa: F811
    root, folder = home
    shells = []

    async def start(model):
        shell = Harness(tmp_path, model)
        shell.opener = lambda: opened(root, tmp_path, model)
        shell.core.task_folder = folder
        shells.append(shell)
        await shell.start()
        return shell

    yield start, root, folder
    for shell in shells:
        shell.core.quit()
        await shell.serving


async def test_the_stop_key_ends_a_task_in_full_and_is_harmless_when_idle(window):
    start, root, _ = window
    before = files(root)

    class Slow:
        async def generate(self, request):
            await asyncio.sleep(60)

    shell = await start(Slow())
    shell.core.stop_now()
    assert shell.view()["running"] is False and shell.view()["result"] is None
    shell.core.submit("tidy", "full")
    await shell.until(lambda: shell.view()["running"])
    shell.core.stop_now()
    await shell.finished()
    assert shell.view()["result"]["status"] == "cancelled" and files(root) == before


async def test_autopilot_covers_one_task_and_the_next_one_asks_again(window):
    start, root, _ = window
    before = files(root)
    shell = await start(
        Recorder(
            plan(create("n.txt", "x"), edit("old", "new")),
            finish(),
            plan(create("m.txt", "y")),
        )
    )
    shell.core.submit("tidy", "autopilot")
    await shell.finished()
    result = shell.view()["result"]
    assert result["status"] == "completed" and files(root)["n.txt"] == "x"
    assert [d[0] for d in result["receipt"]["done"]] == ["Created n.txt", "Edited a.txt"]
    assert "allowed by your choice" in shell.texts() and shell.view()["task"] is None
    shell.core.rewind(result["receipt"]["task_id"])
    await shell.until(lambda: "rewound" in shell.view()["result"])
    assert files(root) == before and len(shell.view()["result"]["rewound"]["done"]) == 2
    shell.core.submit("again")
    await shell.pending()
    assert shell.view()["task"]["mode"] == "ask" and shell.view()["approval"]["tool"]


async def test_every_file_change_gets_its_card_in_the_window(window):
    """It did not until D151: the card's facts were read from the unprepared display, so every edit,
    move and undo was refused with "I don't have a card"."""
    start, root, _ = window
    moves = ("workspace.organise", {"moves": [{"from": "in/b.txt", "to": "in/c.txt"}]})
    shell = await start(Recorder(plan(edit("old", "new"), moves, ("workspace.undo", {})), finish()))
    shell.core.submit("tidy")
    seen = []
    for _ in range(3):
        await shell.pending()
        card = shell.view()["approval"]
        seen.append((card["tool"], card["line"]))
        shell.core.approve(card["call_id"])
        await shell.until(
            lambda c=card: (shell.view()["approval"] or {}).get("call_id") != c["call_id"]
        )
    await shell.finished()
    assert [tool for tool, _ in seen] == ["workspace.edit", "workspace.organise", "workspace.undo"]
    assert "a.txt" in seen[0][1] and seen[1][1] == "Move 1 file. You can undo this."
    assert files(root) == {"a.txt": "new words\n", "in/b.txt": "b\n"}


class Slow:
    """A model that is still thinking when the person stops it."""

    async def generate(self, request):
        await asyncio.sleep(30)
        raise AssertionError("never reached")


async def test_the_stop_key_and_a_take_over_end_the_permission(window):
    start, root, _ = window
    for stop in ("ask_again", "take_over"):
        shell = await start(Slow())
        shell.core.submit("x", "full")
        await shell.until(lambda s=shell: s.view().get("task"))
        assert shell.view()["task"]["mode"] == "full" and shell.view()["task"]["left_s"] > 0
        getattr(shell.core, stop)()
        info = shell.core._run_info
        assert info is None or info.permission.mode == "ask"
        shell.core.cancel()
        await shell.finished()


async def test_a_rehearsal_shows_one_card_and_says_what_happened(window):
    start, root, _ = window
    before = files(root)
    steps = [plan(create("n.txt", "x"), edit("old", "new")), finish()]
    shell = await start(Recorder(*steps, *steps))
    for answer in ("deny", "approve"):
        shell.core.submit("tidy", "ask", True)
        await shell.pending()
        card = shell.view()["approval"]
        assert card["tool"] == "rehearsal.apply" and files(root) == before
        assert any("new words" in line for line in card["details"])
        getattr(shell.core, answer)(card["call_id"])
        await shell.finished()
        result = shell.view()["result"]
        if answer == "deny":
            assert "was not changed" in result["note"] and files(root) == before
            assert result["receipt"]["done"] == []
            assert "on a copy only" in result["receipt"]["not_checked"][0]
    assert result["note"] == "Applied 2 changes to your folder"
    assert files(root)["a.txt"] == "new words\n" and result["receipt"]["can_rewind"]


async def test_a_limit_hands_the_same_task_over_in_plain_sight(window):
    start, _, folder = window
    save_habits(folder, Habits(relay=("two:b",)))
    limit = ProviderError("provider_http_error", "Provider returned HTTP 429", limit=True)
    use = Usage(model="b", input_tokens=10, output_tokens=5, cost_usd=0.0)
    second = Model(Generation(data=finish(), usage=use))

    class Hub(Model):
        def view(self):
            return {"selected": "one:a"}

        async def provider_for(self, name):
            assert name == "two:b"
            return second

    hub = Hub(limit)
    shell = await start(hub)
    shell.core.set_model_hub(hub)
    shell.core.submit("answer me")
    await shell.finished()
    receipt = shell.view()["result"]["receipt"]
    assert receipt["handovers"][0].startswith("one:a -> two:b") and receipt["models"] == ["b"]
    assert (receipt["tokens"], receipt["cost"]) == (
        "15",
        "$0.0000",
    )  # The refused call used none.
    assert "reached its limit; going on with two:b" in str(shell.view()["steps"])


async def test_the_token_limit_ends_the_task(window):
    start, _, folder = window
    save_habits(folder, Habits(token_limit=1000))
    model = Model(said(100))
    shell = await start(model)
    shell.core.submit("a long task")
    await shell.finished()
    result = shell.view()["result"]
    assert result["status"] == "failed" and "limit of 1,000 tokens" in result["text"]
    assert model.asked == 0 and dataclasses.is_dataclass(shell.session)
