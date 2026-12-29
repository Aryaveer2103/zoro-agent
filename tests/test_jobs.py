"""D185: up to three independent jobs. A crash, a wait or a stop never touches another job."""

import asyncio
from contextlib import asynccontextmanager

import pytest
from test_shell_core import FakeBrowser, Harness, write_tool

from zoro.agent.runtime import RuntimeConfig
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation
from zoro.session import Session
from zoro.shell.jobs import overlap
from zoro.task.run import Habits, save_habits
from zoro.tools.registry import ToolRegistry

WRITE = {"kind": "tool", "call": {"name": "write", "arguments": {"text": "x"}}}
DONE = {"kind": "finish", "result": "all done"}


class ByGoal:
    """One model for all jobs; it answers by the words of the goal, as the shared hub would."""

    def __init__(self):
        self.hold, self.asked = asyncio.Event(), []

    async def generate(self, request):
        goal = request.context["goal"]
        self.asked.append(goal)
        usage = Usage(provider="x", model="m", input_tokens=3900, output_tokens=100)
        if "slow" in goal:
            await self.hold.wait()
        if "crash" in goal:
            raise RuntimeError("secret detail")
        written = "write" in goal and not request.context.get("observations")
        return Generation(data=WRITE if written else DONE, usage=usage)


@pytest.fixture
async def rig(tmp_path):
    model = ByGoal()
    shell = Harness(tmp_path, model)
    (tmp_path / "data").mkdir()
    shell.core.task_folder = tmp_path / "data"
    shell.model, shell.opened, shell.closed, shell.done = model, [], [], {}

    @asynccontextmanager
    async def opener(folder, change):
        registry, effects = ToolRegistry(), []
        registry.register(write_tool(effects))
        session = Session(RuntimeConfig(), tmp_path, model, registry, FakeBrowser())
        session.effects = effects
        shell.opened.append(session)
        try:
            yield session
        finally:
            shell.closed.append(session)

    shell.core.jobs.opener = opener
    shell.jobs = lambda: {j["goal"]: j for j in shell.view()["jobs"]["list"]}
    await shell.start()
    yield shell
    model.hold.set()
    await shell.stop()


async def test_three_jobs_at_once_each_with_its_own_session_and_receipt(rig):
    rig.core.submit("slow one")
    rig.core.jobs.start("slow two")
    rig.core.jobs.start("slow three")
    await rig.until(lambda: len(rig.model.asked) == 3)
    rig.core.jobs.start("four")
    assert "Three jobs" in rig.texts() and len(rig.jobs()) == 2
    rig.model.hold.set()
    await rig.finished()
    await rig.until(lambda: all(j["status"] == "completed" for j in rig.jobs().values()))
    assert rig.opened[0].browser is not rig.opened[1].browser is not rig.session.browser
    assert len(rig.closed) == 2
    assert all(j["answer"] == "all done" and j["receipt"] for j in rig.jobs().values())
    assert rig.view()["result"]["status"] == "completed"


async def test_one_inbox_shows_one_card_at_a_time_and_names_the_job(rig):
    rig.core.submit("write first")
    await rig.pending()
    rig.core.jobs.start("write second")
    await rig.until(lambda: rig.view()["approval"]["waiting"] == ["write second"])
    card = rig.view()["approval"]
    assert card["job"] == "write first"
    rig.core.approve(card["call_id"])
    await rig.until(lambda: (rig.view()["approval"] or {}).get("job") == "write second")
    other = rig.view()["approval"]
    assert other["call_id"] != card["call_id"] and other["waiting"] == []
    rig.core.approve(card["call_id"])  # The old card's ID answers nothing.
    assert rig.view()["approval"]["call_id"] == other["call_id"]
    await rig.finished()
    # The first task is over; the card of the other job is still there and still counts.
    assert rig.jobs()["write second"]["status"] == "waiting"
    rig.core.deny(other["call_id"])
    await rig.until(lambda: rig.jobs()["write second"]["status"] != "waiting")
    assert rig.effects == ["x"] and rig.opened[0].effects == []


async def test_a_crash_a_wait_and_a_limit_leave_the_others_alone(rig, tmp_path):
    save_habits(tmp_path / "data", Habits(token_limit=4000))
    rig.core.submit("write and wait")
    await rig.pending()
    rig.core.jobs.start("crash now")
    await rig.until(lambda: rig.jobs()["crash now"]["status"] == "failed")
    assert "secret detail" not in str(rig.view()) + rig.texts()
    rig.core.jobs.start("write over the limit")
    await rig.until(lambda: rig.view()["approval"]["waiting"] == ["write over the limit"])
    assert rig.view()["approval"]["job"] == "write and wait"
    rig.core.approve(rig.view()["approval"]["call_id"])
    await rig.until(lambda: (rig.view()["approval"] or {}).get("job") == "write over the limit")
    rig.core.approve(rig.view()["approval"]["call_id"])
    await rig.until(lambda: rig.jobs()["write over the limit"]["status"] == "failed")
    assert "limit of 4,000 tokens" in rig.jobs()["write over the limit"]["line"]


async def test_a_session_that_does_not_open_is_a_failed_job_and_nothing_more(rig):
    @asynccontextmanager
    async def broken(folder, change):
        raise OSError("/srv/someone/private")
        yield

    rig.core.jobs.opener = broken
    rig.core.submit("slow one")
    rig.core.jobs.start("two")
    await rig.until(lambda: rig.jobs()["two"]["status"] == "failed")
    assert rig.view()["running"] and "/srv/someone" not in str(rig.view()["jobs"])


async def test_stop_one_and_stop_all(rig):
    rig.core.submit("slow one")
    rig.core.jobs.start("slow two")
    rig.core.jobs.start("write three")
    await rig.pending()
    rig.core.jobs.stop(rig.jobs()["write three"]["id"])  # Its card goes with it.
    await rig.until(lambda: rig.jobs()["write three"]["status"] == "cancelled")
    assert rig.view()["approval"] is None and rig.view()["running"]
    assert rig.jobs()["slow two"]["status"] == "running"
    rig.core.stop_now()
    await rig.finished()
    await rig.until(lambda: rig.jobs()["slow two"]["status"] == "cancelled")
    assert len(rig.closed) == 2


async def test_a_job_that_is_stopped_before_it_began_is_cancelled(rig):
    rig.core.jobs.start("slow two")
    rig.core.jobs.stop(rig.jobs()["slow two"]["id"])
    await rig.until(lambda: rig.jobs()["slow two"]["status"] == "cancelled")


async def test_two_jobs_never_get_the_same_folder(rig, tmp_path):
    (tmp_path / "a" / "deep").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "a")
    jobs = rig.core.jobs
    jobs.use_folder(tmp_path / "a", True)
    jobs.start("slow two")
    for same in ("a", "a/deep", "link", "."):
        jobs.use_folder(tmp_path / same, False)
        assert rig.view()["jobs"]["folder"] is None
    assert rig.texts().count("Another job works in that folder") == 4
    jobs.use_folder(tmp_path / "b", False)
    assert rig.view()["jobs"]["folder"] == "b"
    jobs.start("slow three")
    assert rig.jobs()["slow three"]["folder"] == "b" and rig.view()["jobs"]["folder"] is None
    # The window's own folder may not be one that a job holds either.
    await rig.core._grant_folder(str(tmp_path / "a"), False)
    assert rig.view()["grant"] is None


def test_folders_overlap_when_one_is_the_other_or_inside_it(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "ab").mkdir()
    assert overlap(tmp_path / "a", tmp_path / "a" / "b")
    assert overlap(tmp_path / "a" / "b", tmp_path / "a")
    assert not overlap(tmp_path / "a", tmp_path / "ab")


async def test_the_model_stays_while_a_job_runs(rig):
    rig.core.jobs.start("slow two")
    rig.core.select_model("groq:other")
    assert "models switch only between tasks" in rig.texts() and not rig.core.idle()


async def test_quitting_ends_every_job_before_the_window_closes(rig):
    rig.core.jobs.start("slow two")
    rig.core.jobs.start("write three")
    await rig.pending()
    await rig.stop()
    assert len(rig.closed) == 2 and rig.exited


async def test_an_old_result_can_be_put_away(rig):
    rig.core.jobs.start("two")
    await rig.until(lambda: rig.jobs()["two"]["status"] == "completed")
    rig.core.jobs.dismiss(rig.jobs()["two"]["id"])
    assert rig.jobs() == {}
