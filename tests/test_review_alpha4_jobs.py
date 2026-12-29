"""What the review of alpha.4 found in jobs, take over and the early first step (D188)."""

import asyncio
import subprocess
import sys
import textwrap
from contextlib import AsyncExitStack, asynccontextmanager

import pytest
from test_first_step import Rig as Early
from test_first_step import Word, step
from test_jobs import rig  # noqa: F401
from test_shell_core import FakeBrowser, Harness
from test_tools import echo_tool

from zoro.agent.runtime import RuntimeConfig
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation
from zoro.intelligence.generative.writing import FIRST_STEP
from zoro.policy.risk import ActionRisk
from zoro.session import Session
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry


def tool(name, **arguments):
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


class Streams:
    """Offers its first step while it 'writes', as a streaming provider does."""

    def __init__(self):
        self.go, self.offered, self.calls = asyncio.Event(), asyncio.Event(), 0
        self.answers = [
            tool("echo", text="a"),
            tool("echo", text="b"),
            {"kind": "finish", "result": "ok"},
        ]
        self.before_offer = asyncio.Event()

    async def generate(self, request):
        self.calls += 1
        answer = self.answers.pop(0)
        if self.calls == 1:
            await self.before_offer.wait()
            FIRST_STEP.get()(answer)
            self.offered.set()
            await self.go.wait()
        return Generation(data=answer, usage=Usage(provider="x", model="m"))


async def test_take_over_asked_while_the_model_writes_is_kept(tmp_path):
    model = Streams()
    h = Harness(tmp_path, model)
    h.registry.register(echo_tool())
    h.browser.person_used = False
    await h.start()
    h.core.submit("echo things")
    await h.until(lambda: model.calls == 1)
    h.core.take_over()  # The person clicks "Take over" while the model thinks.
    model.before_offer.set()
    await model.offered.wait()
    for _ in range(10):
        await asyncio.sleep(0)
    model.go.set()
    await asyncio.sleep(0.2)
    now, running = h.view()["take_over"], h.view()["running"]
    if running:
        h.core.cancel()
        await h.finished()
    await h.stop()
    assert now == "active" and running, "the take over was lost; Zoro went on"


async def test_take_over_of_the_window_does_not_answer_another_jobs_card(rig):  # noqa: F811
    rig.core.submit("slow one")
    rig.core.jobs.start("write two")
    card = await rig.pending()
    assert card["job"] == "write two"
    rig.core.take_over()
    await asyncio.sleep(0.05)
    assert "denied (take over)" not in rig.texts()
    assert rig.view()["approval"] is not None


async def test_the_window_and_a_job_never_get_one_folder_in_a_race(rig, tmp_path, monkeypatch):  # noqa: F811
    folder = tmp_path / "shared"
    folder.mkdir()

    stack = await AsyncExitStack().__aenter__()
    rig.session.stack = stack
    # Real functions, real order: the window's dialog answers, then the job's dialog.
    window = asyncio.create_task(rig.core._grant_folder(str(folder), True))
    await asyncio.sleep(0)  # The check has passed; opening runs in a thread.
    rig.core.jobs.use_folder(folder, True)
    rig.core.jobs.start("slow two")
    await window
    granted = rig.session.writer
    job = rig.jobs()["slow two"]["folder"]
    rig.model.hold.set()
    await rig.until(lambda: rig.jobs()["slow two"]["status"] != "running")
    await stack.aclose()
    assert not (granted is not None and job == "shared")


@pytest.mark.skipif(sys.platform != "linux", reason="bind mounts are Linux only")
def test_a_bind_mount_of_a_part_of_a_folder_overlaps(tmp_path):
    (tmp_path / "work" / "sub").mkdir(parents=True)
    (tmp_path / "other").mkdir()
    code = textwrap.dedent(f"""
        from pathlib import Path
        import subprocess
        base = Path({str(tmp_path)!r})
        subprocess.run(["mount", "--bind", str(base/"work"/"sub"), str(base/"other")], check=True)
        (base/"other"/"x").write_text("1")
        assert (base/"work"/"sub"/"x").read_text() == "1"
        from zoro.shell.jobs import overlap
        assert not overlap(base, Path("/proc")) and not overlap(base/"work", Path("/usr"))
        print("overlap", overlap(base/"work", base/"other"))
    """)
    done = subprocess.run(
        ["unshare", "-Urm", sys.executable, "-c", code], capture_output=True, text=True
    )
    if done.returncode:
        pytest.skip(done.stderr[-300:])
    assert "overlap True" in done.stdout


async def test_a_second_stop_does_not_cut_off_the_closing_of_the_session(rig):  # noqa: F811
    closing, closed = asyncio.Event(), []

    @asynccontextmanager
    async def opener(folder, change):
        try:
            yield Session(
                RuntimeConfig(), rig.session.artifact_root, rig.model, ToolRegistry(), FakeBrowser()
            )
        finally:
            closing.set()
            await asyncio.sleep(0.1)  # The hidden browser ends.
            closed.append(1)

    rig.core.jobs.opener = opener
    rig.core.jobs.start("slow two")
    await rig.until(lambda: rig.model.asked)
    job = rig.jobs()["slow two"]["id"]
    rig.core.jobs.stop(job)
    await closing.wait()
    rig.core.jobs.stop(job)  # Or "Stop all", or closing the window.
    await rig.until(lambda: rig.jobs()["slow two"]["status"] == "cancelled")
    assert closed == [1], "the session was left half closed"


async def test_an_early_step_is_over_before_a_finish_counts(tmp_path):
    rig_ = Early(
        step("page.read", "one"), {"kind": "finish", "result": "x", "evidence_call_ids": ["bad"]}
    )
    running = []

    async def slow(word):
        rig_.ran.append(word.text + " start")
        running.append(1)
        try:
            await asyncio.sleep(0.3)
        finally:
            running.pop()
        return word

    async def generate(request, inner=rig_.generate):
        if rig_.contexts:
            rig_.overlap = bool(running)
        return await inner(request)

    registry = ToolRegistry()
    registry.register(Tool("page.read", "r", Word, Word, ActionRisk.READ, slow))
    rig_.runtime.tools = registry
    rig_.generate = generate
    await rig_.run()
    await asyncio.sleep(0.4)
    assert not rig_.overlap


async def test_no_job_begins_while_changes_are_taken_back(rig):  # noqa: F811
    rig.core._rewinding = True  # `rewind` sets it until the files are back.
    rig.core.jobs.start("slow two")
    started = "slow two" in rig.jobs()
    rig.core._rewinding = False
    assert not started
