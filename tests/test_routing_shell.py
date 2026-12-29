"""D119 in the shell: routing is off unless the owner opts in; a routed task goes through the
same `_run` -> `run_goal` path (card, write gate, journal, project scope); budgets are shown; an
escalation is offered on a click-only decision card and never starts by itself."""

import json

import pytest
from autonomy_fakes import FakeAlignment
from routing_fakes import FakeHub, Recorder, act, finish, registry
from test_shell_core import FakeBrowser, FakeUi

from zoro.agent.runtime import RuntimeConfig
from zoro.autonomy.config import GateRules
from zoro.autonomy.gate import GateMode, WriteGate
from zoro.autonomy.service import AutonomyService
from zoro.persona import decisions
from zoro.routing.router import Router
from zoro.routing.settings import RouteBudget, RoutingSettings, load
from zoro.session import Session
from zoro.shell import core as core_module
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog
from zoro.shell.routing_panel import RoutingPanel

ON = RoutingSettings(enabled=True, fast_model="fake:fast", strong_model="fake:strong")


class RHarness:
    def __init__(self, tmp_path, default, *, settings=ON, hub_models=None, arming_s=0.0):
        self.effects = []
        self.registry = registry(self.effects)
        self.default = default
        self.session = Session(RuntimeConfig(), tmp_path, default, self.registry, FakeBrowser())
        self.ui = FakeUi()
        self.log = EventLog(on_append=self.ui.wake)
        self.now = 100.0
        self.core = ShellCore(self.log, self.ui, arming_s=arming_s, clock=lambda: self.now)
        self.hub = FakeHub(
            hub_models
            if hub_models is not None
            else {"fake:fast": Recorder(finish("fast answer")), "fake:strong": Recorder()}
        )
        self.core.set_model_hub(self.hub)
        # These tests are about the opt-in routes; test_quick_shell.py has the exact commands.
        self.core.quick_on = False
        if settings is not None:
            self.core.routing = RoutingPanel(
                self.core, self.log, Router(settings, lambda: self.hub)
            )

    async def opener_cm(self):
        pass

    def opener(self):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def opened():
            yield self.session

        return opened()

    async def start(self):
        import asyncio

        self.serving = asyncio.create_task(self.core.serve(self.opener))
        await self.until(lambda: self.view().get("ready"))

    def view(self):
        return self.log.read(0)["view"]

    def texts(self):
        return " | ".join(e["kind"] + ": " + e["text"] for e in self.log.read(0)["events"])

    @staticmethod
    async def until(condition, limit=3.0):
        import asyncio

        async with asyncio.timeout(limit):
            while not condition():  # noqa: ASYNC110 (test-only wait on fake state)
                await asyncio.sleep(0.005)

    async def finished(self):
        await self.until(lambda: not self.view()["running"])

    async def pending(self):
        await self.until(lambda: self.view()["approval"] is not None)
        return self.view()["approval"]

    async def stop(self):
        self.core.quit()
        await self.serving


def test_settings_load_off_by_default_and_refuse_unknown_fields(tmp_path):
    assert RoutingSettings().enabled is False and RoutingSettings().escalation == "off"
    path = tmp_path / "routing.json"
    assert load(path) == RoutingSettings()
    path.write_text(json.dumps({"enabled": True, "fast_model": "groq:x"}), encoding="utf-8")
    assert load(path).enabled and load(path).fast_model == "groq:x"
    path.write_text(json.dumps({"enabled": True, "always_allow": True}), encoding="utf-8")
    with pytest.raises(ValueError):
        load(path)
    path.write_text(json.dumps({"budget": {"model_calls": 100000}}), encoding="utf-8")
    with pytest.raises(ValueError):
        load(path)


async def test_without_a_router_the_view_has_no_routing_key(tmp_path):
    h = RHarness(tmp_path, Recorder(finish("plain")), settings=None)
    await h.start()
    h.core.submit("list files")
    await h.finished()
    assert "routing" not in h.view()
    assert h.default.calls == 1 and h.effects == []  # The model, not the fast path.
    await h.stop()


async def test_a_disabled_router_routes_nothing(tmp_path):
    h = RHarness(tmp_path, Recorder(finish("plain")), settings=RoutingSettings())
    await h.start()
    h.core.submit("list files")
    await h.finished()
    assert h.default.calls == 1 and h.effects == []
    assert h.view()["routing"] is None
    await h.stop()


async def test_fast_path_read_uses_no_model_and_shows_route_and_budget(tmp_path):
    h = RHarness(tmp_path, Recorder())
    await h.start()
    h.core.submit("list files in docs")
    await h.finished()
    assert h.effects == [("workspace.list", "docs")]
    assert h.default.calls == 0 and h.hub.built == []
    assert h.view()["result"]["status"] == "completed"
    routing = h.view()["routing"]
    assert routing["route"] == "fast_path" and "workspace.list" in routing["label"]
    assert "0 of 24 model calls" in routing["line"]
    await h.stop()


async def test_fast_path_write_asks_on_the_normal_card_with_route_and_budget_facts(tmp_path):
    h = RHarness(tmp_path, Recorder())
    await h.start()
    h.core.submit("launch app Notepad")
    card = await h.pending()
    labels = [label for label, _ in card["facts"]]
    assert labels[:2] == ["Route", "Budget"]
    assert h.effects == []
    h.core.approve(card["call_id"])
    await h.finished()
    assert h.effects == [("desktop.launch_app", "Notepad")]
    await h.stop()


async def test_fast_path_write_refused_by_the_write_gate_never_runs(tmp_path):
    h = RHarness(tmp_path, Recorder())
    h.core.set_gate(
        WriteGate(GateMode.ENFORCING, GateRules(), FakeAlignment(lambda r: True), timeout_s=2.0)
    )
    await h.start()
    h.core.submit("launch app Notepad")
    await h.finished()
    assert h.effects == [] and "show" not in h.ui.calls
    assert "The write check refused this" in h.texts()
    await h.stop()


async def test_routed_runs_use_the_same_run_goal_arguments_as_normal_runs(tmp_path, monkeypatch):
    seen = []
    original = core_module.run_goal

    async def spy(session, state, approval, **kwargs):
        seen.append(
            {k: kwargs[k] for k in ("project_id", "gate", "journal")}
            | {
                "approval": getattr(approval, "__func__", approval),
                "checkpoint": getattr(kwargs["checkpoint"], "__func__", kwargs["checkpoint"]),
            }
        )
        return await original(session, state, approval, **kwargs)

    monkeypatch.setattr(core_module, "run_goal", spy)
    h = RHarness(tmp_path, Recorder(finish("plain"), finish("plain")))

    async def open_service():
        return await AutonomyService.open(tmp_path / "autonomy", lambda: None)  # type: ignore[arg-type]

    h.core.autonomy_factory = open_service
    h.core.set_gate(WriteGate(GateMode.ADVISORY, GateRules(), FakeAlignment(), timeout_s=2.0))
    await h.start()
    h.core.submit("list files")  # fast path
    await h.finished()
    h.core.submit("plan my week")  # default route
    await h.finished()
    router = h.core.routing
    h.core.routing = None
    h.core.submit("plan my week")  # routing off
    await h.finished()
    h.core.routing = router
    assert len(seen) == 3
    assert seen[0] == seen[1] == seen[2]
    assert seen[0]["journal"] is not None and seen[0]["gate"] is not None
    await h.stop()


async def test_the_project_scope_is_fixed_at_submit_for_routed_runs(tmp_path, monkeypatch):
    scopes = []
    original = core_module.run_goal

    async def spy(session, state, approval, **kwargs):
        scopes.append(kwargs["project_id"])
        return await original(session, state, approval, **kwargs)

    monkeypatch.setattr(core_module, "run_goal", spy)
    h = RHarness(tmp_path, Recorder())
    await h.start()
    h.core.memory.scope = "pramaan"  # type: ignore[misc]
    h.core.submit("list files")
    await h.finished()
    assert scopes == ["pramaan"]
    await h.stop()


async def test_fast_model_route_uses_the_hub_choice_and_budget(tmp_path):
    fast = Recorder(finish("summary"))
    h = RHarness(tmp_path, Recorder(), hub_models={"fake:fast": fast, "fake:strong": Recorder()})
    await h.start()
    h.core.submit("summarise file notes.txt")
    await h.finished()
    assert fast.calls == 1 and h.default.calls == 0
    assert h.view()["routing"]["route"] == "fast_model"
    assert "1 of 24 model calls" in h.view()["routing"]["line"]
    await h.stop()


async def test_an_unavailable_fast_model_routes_to_the_default_before_the_run(tmp_path):
    h = RHarness(tmp_path, Recorder(finish("default answer")), hub_models={"fake:fast": None})
    await h.start()
    h.core.submit("summarise file notes.txt")
    await h.finished()
    assert h.default.calls == 1
    routing = h.view()["routing"]
    assert routing["route"] == "default" and "fast_model_unavailable" in routing["reason"]
    await h.stop()


async def test_a_budget_cap_stops_a_routed_default_run(tmp_path):
    loop = [act("workspace.list", path=".")] * 10
    settings = ON.model_copy(update={"budget": RouteBudget(model_calls=2)})
    h = RHarness(tmp_path, Recorder(*loop), settings=settings)
    await h.start()
    h.core.submit("keep listing things")
    await h.finished()
    assert h.default.calls == 2
    assert "routing budget is used up (model calls)" in h.view()["result"]["text"]
    await h.stop()


ESCALATE = ON.model_copy(update={"escalation": "offer"})


async def test_a_typed_outcome_offers_escalation_on_a_click_only_card(tmp_path):
    fast = Recorder(*[act("workspace.list", path=".")] * 20)  # never finishes
    strong = Recorder(finish("strong answer"))
    h = RHarness(
        tmp_path,
        Recorder(finish("default answer")),
        settings=ESCALATE,
        hub_models={"fake:fast": fast, "fake:strong": strong},
    )
    h.session.config = RuntimeConfig(max_iterations=3)
    await h.start()
    h.core.submit("describe this page")
    await h.finished()
    await h.until(lambda: h.view()["memory"]["decision"] is not None)
    decision = h.view()["memory"]["decision"]
    assert decision["kind"] == "routing.escalate"
    labels = [label for label, _ in decision["facts"]]
    assert labels == [label for label, _ in decisions._KINDS["routing.escalate"].facts]
    assert h.default.calls == 0  # Nothing started by itself.
    h.core.memory_decide(decision["decision_id"], True)
    await h.until(lambda: h.default.calls == 1)
    await h.finished()
    assert h.view()["result"]["status"] == "completed"
    assert h.view()["routing"]["route"] == "escalated"
    # Same task budget, no reset: the first attempt's calls are still counted.
    assert f"{fast.calls + 1} of 24 model calls" in h.view()["routing"]["line"]
    await h.stop()


async def test_not_now_or_a_new_command_never_escalates(tmp_path):
    fast = Recorder(*[act("workspace.list", path=".")] * 20)
    h = RHarness(
        tmp_path,
        Recorder(finish("x")),
        settings=ESCALATE,
        hub_models={"fake:fast": fast, "fake:strong": Recorder()},
    )
    h.session.config = RuntimeConfig(max_iterations=3)
    await h.start()
    h.core.submit("describe this page")
    await h.finished()
    await h.until(lambda: h.view()["memory"]["decision"] is not None)
    h.core.memory_decide(h.view()["memory"]["decision"]["decision_id"], False)
    assert h.default.calls == 0
    h.core.submit("describe this page")
    await h.finished()
    assert h.default.calls == 0  # The new command is a new task with its own fast route.
    await h.stop()


async def test_off_mode_never_offers(tmp_path):
    fast = Recorder(*[act("workspace.list", path=".")] * 20)
    h = RHarness(tmp_path, Recorder(), hub_models={"fake:fast": fast, "fake:strong": Recorder()})
    h.session.config = RuntimeConfig(max_iterations=3)
    await h.start()
    h.core.submit("describe this page")
    await h.finished()
    assert h.view()["memory"]["decision"] is None
    await h.stop()


def test_shell_flag_is_off_without_a_file_and_refuses_a_bad_or_missing_one(monkeypatch, tmp_path):
    from zoro.shell import app

    monkeypatch.setenv("ZORO_MODEL", "m")
    assert app.parse_args([]).routing is None
    good = tmp_path / "routing.json"
    good.write_text(json.dumps({"enabled": True, "escalation": "offer"}), encoding="utf-8")
    parsed = app.parse_args(["--routing-config", str(good)]).routing
    assert parsed is not None and parsed.enabled and parsed.escalation == "offer"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"enabled": True, "budget": {"model_calls": 0}}), encoding="utf-8")
    for path in (bad, tmp_path / "missing.json"):
        with pytest.raises(SystemExit) as exited:
            app.parse_args(["--routing-config", str(path)])
        assert exited.value.code == 2


async def test_a_later_unrouted_task_shows_no_route(tmp_path):
    from zoro.agent.state import AgentState

    h = RHarness(tmp_path, Recorder(finish("planned answer")))
    await h.start()
    h.core.submit("list files")
    await h.finished()
    assert h.view()["routing"]["route"] == "fast_path"
    h.core.start_planned(AgentState(goal="a planned run"), session=h.session, label="planned")
    await h.finished()
    assert h.view()["result"]["status"] == "completed"
    assert h.view()["routing"] is None
    await h.stop()
