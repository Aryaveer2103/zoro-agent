"""Completed knight effects are never replayed after cancellation or a crash/restart (D114.3-4).

The coordinator keeps no state on disk; after a restart nothing resumes by itself. The Phase 7
action journal, when wired, keeps each knight's write record: a done step is never proposed again
and a step that may have happened refuses resume until the person answers.
"""

import asyncio
import subprocess
import sys
import time
from pathlib import Path

import pytest
from knight_fakes import Brain, Effects, Owner, approve_all, factory_for, finish, tool

from zoro.autonomy.journal import ActionJournal
from zoro.autonomy.resume import ResumeNotReady, plan_resume
from zoro.knights.approvals import ApprovalBroker
from zoro.knights.coordinator import Coordinator, parse_plan
from zoro.knights.limits import KnightSettings

PROBE = Path(__file__).with_name("pk_crash_probe.py")
ON = KnightSettings(enabled=True)


def plan(*names, tools=("fake.write", "fake.slow_write")):
    return parse_plan(
        {
            "subgoals": [
                {
                    "subgoal_id": n,
                    "goal": f"do {n}",
                    "tools": list(tools),
                    "provider": "fake",
                    "model": "fake-brain",
                }
                for n in names
            ]
        }
    )


async def test_cancel_after_a_done_write_leaves_nothing_to_redo(tmp_path):
    effects = Effects()
    journal = ActionJournal(tmp_path / "journal")
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    brains = {"a": Brain(tool("fake.write", text="x"), finish("a"))}
    gate, blocked = asyncio.Event(), asyncio.Event()
    original = brains["a"].generate

    async def generate(request):
        if brains["a"].calls == 1:
            blocked.set()  # The write and its done record are behind us.
            await gate.wait()
        return await original(request)

    brains["a"].generate = generate  # type: ignore[method-assign]
    coord = Coordinator(
        "g",
        settings=ON,
        factory=factory_for(brains, effects),
        allowed_tools=("fake.write", "fake.slow_write"),
        broker=broker,
        journal=journal,
    )
    run = asyncio.create_task(coord.run(plan("a")))
    await asyncio.wait_for(blocked.wait(), 5)
    await coord.cancel()
    await run
    await owner.stop()
    assert effects.rows == [("Ash", "fake.write", "x")]
    assert await journal.list_unfinished() == []  # Every step finished: nothing to redo.
    await journal.close()


async def test_cancel_during_a_write_keeps_an_uncertain_record_that_refuses_resume(tmp_path):
    effects = Effects()
    journal = ActionJournal(tmp_path / "journal")
    broker = ApprovalBroker()
    owner = Owner(broker, approve_all).start()
    slow, started = asyncio.Event(), asyncio.Event()
    brains = {"a": Brain(tool("fake.slow_write", text="x"), finish("a"))}
    coord = Coordinator(
        "g",
        settings=ON,
        factory=factory_for(brains, effects, slow=slow, slow_started=started),
        allowed_tools=("fake.write", "fake.slow_write"),
        broker=broker,
        journal=journal,
    )
    run = asyncio.create_task(coord.run(plan("a")))
    await asyncio.wait_for(started.wait(), 5)
    await coord.cancel()
    await run
    await owner.stop()
    # A restart is a new journal object on the same folder.
    await journal.close()
    reopened = ActionJournal(tmp_path / "journal")
    (view,) = await reopened.list_unfinished()
    assert [a.state for a in view.actions] == ["uncertain"]
    with pytest.raises(ResumeNotReady) as caught:
        plan_resume(view, {"fake.write", "fake.slow_write"})
    assert caught.value.code == "needs_decision"
    await reopened.close()


def _kill_at_ready(tmp_path: Path, mode: str) -> Path:
    effects = tmp_path / "effects.txt"
    ready = effects.with_suffix(".ready")
    child = subprocess.Popen(
        [sys.executable, str(PROBE), str(tmp_path / "journal"), str(effects), mode],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        while not ready.exists():
            if child.poll() is not None:
                pytest.fail(f"probe exited early with {child.returncode}")
            if time.monotonic() > deadline:
                pytest.fail("probe never became ready")
            time.sleep(0.05)
    finally:
        child.kill()  # A real crash: no cleanup, no end records.
        child.wait(timeout=30)
    return effects


async def test_a_real_crash_after_a_done_write_never_replays_it(tmp_path):
    effects = await asyncio.to_thread(_kill_at_ready, tmp_path, "after_effect")
    assert effects.read_text(encoding="utf-8").splitlines() == ["one effect"]
    journal = ActionJournal(tmp_path / "journal")
    (view,) = await journal.list_unfinished()  # No end record: the task is unfinished.
    assert [a.state for a in view.actions] == ["done"]
    with pytest.raises(ResumeNotReady) as caught:
        plan_resume(view, {"fake.write"})
    assert caught.value.code == "nothing_to_redo"
    await journal.close()
    # The coordinator kept nothing on disk: nothing else in the folder could restart knights.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["effects.ready", "effects.txt", "journal"]
    assert effects.read_text(encoding="utf-8").splitlines() == ["one effect"]


async def test_a_real_crash_during_a_write_is_uncertain_and_refuses_resume(tmp_path):
    effects = await asyncio.to_thread(_kill_at_ready, tmp_path, "in_flight")
    assert not effects.exists()
    journal = ActionJournal(tmp_path / "journal")
    (view,) = await journal.list_unfinished()
    assert [a.state for a in view.actions] == ["uncertain"]
    with pytest.raises(ResumeNotReady):
        plan_resume(view, {"fake.write"})
    await journal.close()
