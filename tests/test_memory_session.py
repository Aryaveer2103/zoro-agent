"""Phase 6.1: the store lives and dies with the session; recording a run never changes the run."""

import asyncio
import hashlib
import sqlite3
import threading

import pytest
from test_runtime import ScriptedModel

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.memory.errors import MemoryStoreError
from zoro.policy.approvals import ApprovalDecision
from zoro.session import open_session, run_goal


class Browser:
    def __init__(self, **kwargs):
        self.open = False

    async def __aenter__(self):
        self.open = True
        return self

    async def __aexit__(self, *exc_info):
        self.open = False


_EARLIER: list[threading.Thread] = []  # Workers another test left behind are not counted.


@pytest.fixture(autouse=True)
def _only_own_workers():
    _EARLIER[:] = threading.enumerate()


def workers():
    return [t for t in threading.enumerate() if t.name == "zoro-memory-db" and t not in _EARLIER]


def opened(tmp_path, model, **extra):
    async def factory(client):
        return model

    return open_session(
        RuntimeConfig(),
        model="m",
        base_url="http://127.0.0.1:9",
        api_key="",
        artifact_root=tmp_path / "artifacts",
        headless=True,
        browser_factory=Browser,
        provider_factory=factory,
        **extra,
    )


async def approve(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=True)


FINISH = {"kind": "finish", "result": "all done"}


async def test_the_store_opens_with_the_session_and_closes_with_it(tmp_path):
    path = tmp_path / "mem" / "zoro-memory.db"
    async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path) as session:
        assert session.memory is not None and session.memory_problem is None
        assert len(workers()) == 1 and path.is_file()
    assert workers() == []


async def test_without_a_memory_path_nothing_is_opened_or_written(tmp_path):
    async with opened(tmp_path, ScriptedModel(FINISH)) as session:
        assert session.memory is None and session.memory_problem is None
        await run_goal(session, AgentState(goal="x"), approve)
    assert workers() == []
    assert not any(p.suffix == ".db" for p in tmp_path.rglob("*"))


async def test_a_damaged_file_does_not_stop_zoro_and_is_left_untouched(tmp_path):
    path = tmp_path / "zoro-memory.db"
    path.write_bytes(b"garbage" * 500)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path) as session:
        assert session.memory is None
        assert "damaged" in session.memory_problem
        state = AgentState(goal="still works")
        await run_goal(session, state, approve)
        assert state.status == Status.COMPLETED
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert workers() == []


async def test_a_file_from_a_newer_zoro_is_reported_not_opened(tmp_path):
    path = tmp_path / "zoro-memory.db"
    async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path):
        pass
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 99")
    raw.commit()
    raw.close()
    async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path) as session:
        assert session.memory is None and "newer" in session.memory_problem


async def test_a_finished_run_is_recorded_after_state_json(tmp_path):
    path = tmp_path / "zoro-memory.db"
    async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path) as session:
        state = AgentState(goal="remember this run")
        written = await run_goal(session, state, approve)
        assert written.is_file()
        run = await session.memory.get_run(state.task_id)
        assert run["goal"] == "remember this run" and run["status"] == "completed"


async def test_a_cancelled_run_is_still_recorded(tmp_path):
    class Blocking:
        async def generate(self, request):
            await asyncio.Event().wait()

    path = tmp_path / "zoro-memory.db"
    async with opened(tmp_path, Blocking(), memory_path=path) as session:
        state = AgentState(goal="cancel me")
        task = asyncio.create_task(run_goal(session, state, approve))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert state.status == Status.CANCELLED
        run = await session.memory.get_run(state.task_id)
        assert run is not None and run["status"] == "cancelled"


async def test_a_run_is_recorded_under_its_project(tmp_path):
    project = "a" * 32
    async with opened(
        tmp_path, ScriptedModel(FINISH), memory_path=tmp_path / "zoro-memory.db"
    ) as session:
        state = AgentState(goal="project work")
        await run_goal(session, state, approve, project_id=project)
        assert (await session.memory.list_runs())["runs"] == []
        assert len((await session.memory.list_runs(project))["runs"]) == 1


async def test_a_store_failure_never_changes_the_run_or_its_state_file(tmp_path):
    class Broken:
        async def record_run(self, state, *, project_id=None):
            raise MemoryStoreError()

    async with opened(tmp_path, ScriptedModel(FINISH)) as session:
        session.memory = Broken()
        state = AgentState(goal="x")
        written = await run_goal(session, state, approve)
        assert state.status == Status.COMPLETED and written.is_file()


async def test_the_model_only_ever_sees_the_same_tools_with_memory_on(tmp_path):
    seen = []

    class Spy:
        async def generate(self, request):
            seen.append(sorted(t["name"] for t in request.context["tools"]))
            from zoro.intelligence.generative.base import Generation

            return Generation(data=FINISH)

    async with opened(tmp_path, Spy(), memory_path=tmp_path / "zoro-memory.db") as session:
        await run_goal(session, AgentState(goal="x"), approve)
    async with opened(tmp_path, Spy()) as session:
        await run_goal(session, AgentState(goal="x"), approve)
    assert seen[0] == seen[1]  # no model-visible memory tool exists (D91)
    assert not [name for name in seen[0] if name.startswith(("memory", "skill", "project"))]


async def test_a_read_only_memory_file_leaves_zoro_running_with_memory_off_and_says_why(tmp_path):
    import os
    import stat

    path = tmp_path / "zoro-memory.db"
    async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path):
        pass
    os.chmod(path, stat.S_IREAD)
    try:
        async with opened(tmp_path, ScriptedModel(FINISH), memory_path=path) as session:
            assert session.memory is None and "read-only" in session.memory_problem
            state = AgentState(goal="still runs")
            await run_goal(session, state, approve)
            assert state.status == Status.COMPLETED
    finally:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    assert workers() == []
