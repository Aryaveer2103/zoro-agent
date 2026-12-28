"""Phase K review repairs in the shell (findings 1, 5, 11, 12, 13).

Shell-started knights get only their own Phase 8 isolation instance: a per-knight exchange as the
workspace and the isolated terminal (`execution.shell`), never the host browser, the host shell or
the session's host folder grant, and no fallback when isolation is absent. Their writes go through
the same Phase 7 journal and write gate as a normal task, the model identity that is recorded is
the selected one (and what the provider reported), the task leaves a usage artifact the runbook can
read, and take over says what it really does.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from knight_fakes import Brain, Effects, factory_for, finish, tool
from test_shell_core import Harness

from zoro.autonomy.journal import ActionJournal
from zoro.autonomy.resume import ResumeNotReady, plan_resume
from zoro.autonomy.service import AutonomyService
from zoro.execution.config import Phase8Config
from zoro.intelligence.generative.base import Generation
from zoro.isolation.backend import WslIsolation
from zoro.knights.runtime import KnightContext, KnightSpec
from zoro.knights.session import session_factory, tool_names
from zoro.shell.knights_panel import ISOLATION_REQUIRED, MODEL_REQUIRED

SELECTED = "groq:openai/gpt-oss-120b"


class Untouchable:
    """The session's host browser and folder grant: a knight must never reach them."""

    def __getattr__(self, name):
        raise AssertionError(f"a knight reached the host session's {name}")


def ctx(task: str, knight: str, index: int) -> KnightContext:
    spec = KnightSpec(
        subgoal_id=f"part-{index + 1}",
        goal="g",
        tools=("execution.shell",),
        provider="groq",
        model="openai/gpt-oss-120b",
    )
    return KnightContext(knight, ["Ash", "Briar"][index], index, spec, task, None)


def isolated_session(tmp_path: Path) -> SimpleNamespace:
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    config = Phase8Config(exchange=str(exchange))
    return SimpleNamespace(
        phase8=config,
        model=Brain(finish("x")),
        browser=Untouchable(),
        reader=Untouchable(),
        registry=Untouchable(),
    )


async def test_each_shell_knight_gets_only_its_own_isolated_workspace_and_terminal(tmp_path):
    session = isolated_session(tmp_path)
    assert tool_names(session) == ("execution.shell",)
    factory = session_factory(session)
    a = await factory(ctx("t" * 32, "a" * 32, 0))
    b = await factory(ctx("t" * 32, "b" * 32, 1))
    try:
        for resources in (a, b):
            names = {spec.name for spec in resources.registry.specs()}
            assert names <= {"execution.shell", "execution.python"}
            assert not any(n.startswith(("browser.", "workspace.", "desktop.")) for n in names)
        root = Path(session.phase8.exchange) / "knights" / ("t" * 32)
        exchanges = [root / ("a" * 32), root / ("b" * 32)]
        assert all(path.is_dir() and not any(path.iterdir()) for path in exchanges)
        shown = [
            dict(r.registry.prepare(_call("execution.shell")).approval_display.fields)["Scope"]
            for r in (a, b)
        ]
        assert shown == [f"{path.absolute()} -> /project" for path in exchanges]
        assert a.registry is not b.registry
    finally:
        await a.stack.aclose()
        await b.stack.aclose()


def _call(name: str):
    from zoro.tools.base import ToolCall

    return ToolCall(id="c" * 32, name=name, arguments={"command": "true"})


async def test_without_phase8_isolation_there_is_no_knight_tool_and_no_host_fallback(tmp_path):
    session = SimpleNamespace(
        phase8=None, model=Brain(), browser=Untouchable(), reader=Untouchable()
    )
    assert tool_names(session) == ()
    with pytest.raises(Exception) as refused:
        await session_factory(session)(ctx("t" * 32, "a" * 32, 0))
    assert getattr(refused.value, "code", "") == "knight_isolation_unavailable"


def test_the_shell_factory_has_no_host_browser_path():
    import inspect

    import zoro.knights.session as module

    source = inspect.getsource(module)
    # D118: a knight's browser is only ever the isolated backend; nothing launches a browser
    # or reaches the session's host browser or folder grant.
    assert source.replace("IsolatedPlaywrightBackend", "").count("PlaywrightBackend") == 0
    for host in ("register_workspace_tools", ".launch(", "session.browser", "session.reader"):
        assert host not in source
    assert "browser_factory" not in inspect.signature(session_factory).parameters
    assert issubclass(WslIsolation, object)


# ------------------------------------------------------------------ the shell panel


class Finisher:
    async def generate(self, request):
        return Generation(data={"kind": "finish", "result": "done"})


class FakeHub:
    def __init__(self, selected: str | None = SELECTED):
        self.selected = selected

    def view(self):
        return {"selected": self.selected, "choices": []}


class Rig:
    def __init__(self, tmp_path, brains, *, hub=True, autonomy=False, tools=("fake.write",)):
        self.h = Harness(tmp_path, Finisher())
        self.effects = Effects()
        self.registry_kwargs = {}
        self.h.core.knights.factory_maker = lambda session: factory_for(
            brains, self.effects, **self.registry_kwargs
        )
        self.h.core.knights.tools_of = lambda session: tools
        if hub:
            self.h.core.set_model_hub(FakeHub())
        self.service = None
        if autonomy:

            async def open_service():
                self.service = await AutonomyService.open(tmp_path / "autonomy", lambda: None)  # type: ignore[arg-type]
                return self.service

            self.h.core.autonomy_factory = open_service

    async def ask(self, action, **params):
        return await self.h.core.knights_request(action, params)

    async def start(self, goal="Compare", parts=("one", "two")):
        answer = await self.ask("start", goal=goal, subgoals=list(parts))
        assert answer == {"ok": True, "decision": True}, answer
        self.h.core.memory_decide(self.h.view()["memory"]["decision"]["decision_id"], True)
        await self.h.until(lambda: self.h.view()["knights"]["task"] is not None)


async def test_shell_knights_without_isolation_tools_are_refused_before_any_card(tmp_path):
    rig = Rig(tmp_path, {}, tools=())
    await rig.h.start()
    answer = await rig.ask("start", goal="g", subgoals=["a", "b"])
    assert answer == {"ok": False, "error": ISOLATION_REQUIRED}
    assert rig.h.view()["memory"]["decision"] is None
    await rig.h.stop()


async def test_shell_knights_record_the_selected_model_and_write_a_usage_artifact(tmp_path):
    brains = {"part-1": Brain(finish("A")), "part-2": Brain(finish("B"))}
    rig = Rig(tmp_path, brains)
    await rig.h.start()
    await rig.start()
    await rig.h.finished()
    coordinator_view = rig.h.view()["knights"]["task"]
    assert [k["model"] for k in coordinator_view["knights"]] == [SELECTED, SELECTED]
    task_id = coordinator_view["task_id"]
    artifact = tmp_path / "knights" / task_id / "task.json"
    record = json.loads(artifact.read_text(encoding="utf-8"))
    assert record["state"] == "done"
    assert [k["selected_model"] for k in record["knights"]] == [SELECTED, SELECTED]
    assert [k["models_used"] for k in record["knights"]] == [["fake:fake-brain"]] * 2
    assert all(k["cost_usd"] is None and k["model_calls"] == 1 for k in record["knights"])
    assert record["cost_usd"] is None  # UNKNOWN, never zero.
    assert record["budget"]["model_calls"]["used"] == 2
    assert "session" not in json.dumps(record) and "selected-model" not in json.dumps(record)
    await rig.h.stop()


async def test_shell_knights_refuse_without_a_selected_model(tmp_path):
    rig = Rig(tmp_path, {}, hub=False)
    await rig.h.start()
    answer = await rig.ask("start", goal="g", subgoals=["a", "b"])
    assert answer == {"ok": False, "error": MODEL_REQUIRED}
    await rig.h.stop()


async def test_an_interrupted_shell_knight_write_leaves_a_durable_uncertain_record(tmp_path):
    import asyncio

    slow, started = asyncio.Event(), asyncio.Event()
    brains = {
        "part-1": Brain(tool("fake.slow_write", text="x"), finish("A")),
        "part-2": Brain(finish("B")),
    }
    rig = Rig(tmp_path, brains, autonomy=True, tools=("fake.slow_write",))
    rig.registry_kwargs = {"slow": slow, "slow_started": started}
    await rig.h.start()
    await rig.start()
    card = await rig.h.pending()
    coordinator = rig.h.core.knights.coordinator
    assert coordinator.journal is rig.service.journal  # The same Phase 7 journal ...
    assert coordinator.gate is rig.service.gate  # ... and write gate as a normal task.
    rig.h.core.approve(card["call_id"])
    await asyncio.wait_for(started.wait(), 5)
    assert (await rig.ask("cancel")) == {"ok": True, "data": {}}
    await rig.h.finished()
    await rig.h.stop()
    # A restart: a new journal object on the same folder, nothing in memory.
    reopened = ActionJournal(tmp_path / "autonomy" / "actions")
    (view,) = await reopened.list_unfinished()
    assert [(a.tool, a.state) for a in view.actions] == [("fake.slow_write", "uncertain")]
    with pytest.raises(ResumeNotReady) as refused:
        plan_resume(view, {"fake.slow_write"})
    assert refused.value.code == "needs_decision"
    await reopened.close()


async def test_take_over_during_knights_says_cards_are_refused_and_reads_may_continue(tmp_path):
    brains = {
        "part-1": Brain(tool("fake.write", text="one"), finish("A")),
        "part-2": Brain(tool("fake.write", text="two"), finish("B")),
    }
    rig = Rig(tmp_path, brains)
    await rig.h.start()
    await rig.start()
    await rig.h.pending()
    rig.h.core.take_over()
    await rig.h.finished()
    texts = rig.h.texts()
    assert "pauses before its next step" not in texts
    assert "remaining approval cards" in texts and "reads" in texts
    assert rig.effects.rows == []
    await rig.h.stop()


# ------------------------------------------------------------------ D118: an isolated browser


async def test_a_browser_task_refuses_when_the_isolated_browser_is_not_ready(tmp_path):
    from zoro.shell.knights_panel import BROWSER_UNAVAILABLE

    rig = Rig(tmp_path, {})
    checked = []

    async def not_ready(session):
        checked.append(session)
        return "browser_runtime_unavailable"

    rig.h.core.knights.browser_check = not_ready
    await rig.h.start()
    answer = await rig.ask("start", goal="g", subgoals=["a", "b"], browser=True)
    assert answer == {
        "ok": False,
        "error": BROWSER_UNAVAILABLE.format(code="browser_runtime_unavailable"),
    }
    assert checked and rig.h.view()["memory"]["decision"] is None
    await rig.h.stop()


async def test_a_ready_isolated_browser_is_offered_only_when_asked_for(tmp_path):
    from zoro.knights.session import BROWSER_TOOLS

    brains = {"part-1": Brain(finish("A")), "part-2": Brain(finish("B"))}
    rig = Rig(tmp_path, brains)

    async def ready(session):
        return None

    rig.h.core.knights.browser_check = ready
    await rig.h.start()
    await rig.ask("start", goal="g", subgoals=["a", "b"], browser=True)
    facts = dict(rig.h.view()["memory"]["decision"]["facts"])
    assert "isolated browser" in facts["Browser"]
    rig.h.core.memory_decide(rig.h.view()["memory"]["decision"]["decision_id"], True)
    await rig.h.until(lambda: rig.h.core.knights.coordinator is not None)
    tools = set(rig.h.core.knights.coordinator.allowed_tools)
    assert set(BROWSER_TOOLS) <= tools
    await rig.h.finished()
    await rig.ask("start", goal="g", subgoals=["a", "b"])
    facts = dict(rig.h.view()["memory"]["decision"]["facts"])
    assert facts["Browser"] == json.dumps("None") or facts["Browser"] == "None"
    rig.h.core.memory_decide(rig.h.view()["memory"]["decision"]["decision_id"], True)
    await rig.h.until(lambda: rig.h.core.knights.coordinator is not None)
    assert not set(BROWSER_TOOLS) & set(rig.h.core.knights.coordinator.allowed_tools)
    await rig.h.finished()
    await rig.h.stop()
