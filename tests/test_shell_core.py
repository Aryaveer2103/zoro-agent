"""Phase 3 M3: the shell core with a fake model, fake browser and fake UI driver."""

import argparse
import asyncio
import json
import logging
import os
import threading
import uuid
from contextlib import asynccontextmanager

import httpx
import pytest
from test_runtime import ScriptedModel, action
from test_tools import EchoArgs, EchoResult

from zoro.agent.runtime import RuntimeConfig
from zoro.autonomy.gate import GATE_FACTS as gate_facts
from zoro.persona import templates
from zoro.policy.risk import ActionRisk
from zoro.session import Session, open_session
from zoro.shell import core as core_module
from zoro.shell.core import ShellCore
from zoro.shell.events import EVENT_LIMIT, LINE_LIMIT, EventLog, LogHandler
from zoro.tools.base import Tool
from zoro.tools.browser.page_state import PageState
from zoro.tools.registry import ToolRegistry

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")

# D74: every action type needs a registered template before it can show a card.
if "write" not in templates.registered():
    templates.register(
        "write", {}, "run the test write tool", "test write tool chalana", lambda p, v: {}
    )
# D104: the write gate describes only types with registered gate facts; the test tool has none.
gate_facts.setdefault("write", {})


class FakeUi:
    def __init__(self):
        self.calls = []

    def show(self):
        self.calls.append("show")

    def hide(self):
        self.calls.append("hide")

    def wake(self):
        self.calls.append("wake")

    def begin_shutdown(self):
        self.calls.append("begin_shutdown")


class FakeBrowser:
    def __init__(self):
        self.invalidated = 0
        self.open = True

    async def invalidate_snapshot(self):
        self.invalidated += 1


class Blocking:
    """A model that never answers until cancelled."""

    def __init__(self):
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        await asyncio.Event().wait()


def write_tool(effects):
    async def write(args):
        effects.append(args.text)
        return EchoResult(text=args.text)

    return Tool("write", "write", EchoArgs, EchoResult, ActionRisk.EXTERNAL_WRITE, write)


class Harness:
    def __init__(self, tmp_path, model, *, arming_s=0.0, expiry_s=600.0, effects=None, **core):
        self.effects = [] if effects is None else effects
        self.registry = ToolRegistry()
        self.registry.register(write_tool(self.effects))
        self.browser = FakeBrowser()
        self.session = Session(RuntimeConfig(), tmp_path, model, self.registry, self.browser)
        self.ui = FakeUi()
        self.log = EventLog(on_append=self.ui.wake)
        self.now = 100.0
        self.core = ShellCore(
            self.log, self.ui, arming_s=arming_s, expiry_s=expiry_s, clock=lambda: self.now, **core
        )
        self.exited = False

    @asynccontextmanager
    async def opener(self):
        try:
            yield self.session
        finally:
            self.browser.open = False
            self.exited = True

    async def start(self):
        self.serving = asyncio.create_task(self.core.serve(self.opener))
        await self.until(lambda: self.view().get("ready"))

    def view(self):
        return self.log.read(0)["view"]

    def kinds(self):
        return [event["kind"] for event in self.log.read(0)["events"]]

    def texts(self):
        return " | ".join(e["kind"] + ": " + e["text"] for e in self.log.read(0)["events"])

    @staticmethod
    async def until(condition, limit=10.0):  # Slow computers; only a failure waits as long.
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


def write_then_finish():
    return ScriptedModel(action("write", text="x"), {"kind": "finish", "result": "done"})


# Event log (D22)


def test_event_log_keeps_the_newest_500_with_monotonic_seq_and_short_lines():
    log = EventLog()
    for index in range(EVENT_LIMIT + 20):
        log.add("tool", f"step {index} " + "x" * 900)
    events = log.read(0)["events"]
    assert len(events) == EVENT_LIMIT == 500
    assert [e["seq"] for e in events] == list(range(21, EVENT_LIMIT + 21))
    for event in events:
        assert len(f"{event['time']} {event['kind']}: {event['text']}") <= LINE_LIMIT == 500
    assert [e["seq"] for e in log.read(EVENT_LIMIT + 18)["events"]] == [519, 520]


def test_event_text_has_no_control_or_direction_characters():
    log = EventLog()
    log.add("submitted", "a\nb\x1b[31m‮c⁦d\x00e‍")
    text = log.read(0)["events"][0]["text"]
    assert text == "a b[31mcde‍"


def test_log_handler_turns_metadata_events_into_lines():
    log = EventLog()
    handler = LogHandler(log, describe=lambda name, fields: None)
    logger = logging.getLogger("zoro.test-shell")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    try:
        logger.info(json.dumps({"time": "t", "event": "model_finished", "task_id": "x", "ms": 1}))
        logger.info("not json")
    finally:
        logger.removeHandler(handler)
    events = log.read(0)["events"]
    assert [(e["kind"], e["text"]) for e in events] == [("model_finished", "ms=1")]


# One task at a time, cancel, quit (D19)


async def test_a_command_runs_and_the_answer_shows_its_verification_label(tmp_path):
    h = Harness(tmp_path, ScriptedModel({"kind": "finish", "result": "four"}))
    await h.start()
    h.core.submit("What is 2+2?")
    await h.finished()
    result = h.view()["result"]
    assert {k: result[k] for k in ("status", "verification", "text")} == {
        "status": "completed",
        "verification": "unverified",
        "text": "four",
    }
    # D74: the model's words are the answer; the line above them is Zoro's own template.
    assert result["answer"] == "four"
    assert result["line"] == "From general knowledge, not checked"
    assert "submitted" in h.kinds() and "finished" in h.kinds()
    assert "(unverified) four" in h.texts()
    assert len(list(tmp_path.glob("*/state.json"))) == 1
    await h.stop()


async def test_second_command_during_a_run_is_refused(tmp_path):
    model = Blocking()
    h = Harness(tmp_path, model)
    await h.start()
    h.core.submit("first")
    await h.until(lambda: model.calls == 1)
    h.core.submit("second")
    assert h.kinds()[-1] == "refused"
    assert "task is running" in h.log.read(0)["events"][-1]["text"]
    assert h.view()["goal"] == "first" and model.calls == 1
    await h.stop()


async def test_empty_or_oversized_command_is_refused(tmp_path):
    h = Harness(tmp_path, Blocking())
    await h.start()
    h.core.submit("   ")
    h.core.submit("é" * 4001)
    assert h.kinds()[-2:] == ["refused", "refused"] and not h.view()["running"]
    await h.stop()


async def test_cancel_stops_the_run_and_shows_the_final_state(tmp_path):
    model = Blocking()
    h = Harness(tmp_path, model)
    await h.start()
    h.core.submit("wait")
    await h.until(lambda: model.calls == 1)
    h.core.cancel()
    await h.finished()
    assert h.view()["result"]["status"] == "cancelled"
    saved = json.loads(next(tmp_path.glob("*/state.json")).read_text("utf-8"))
    assert saved["status"] == "cancelled"
    await h.stop()


async def test_quit_during_a_run_cancels_it_then_closes_the_session(tmp_path):
    model = Blocking()
    h = Harness(tmp_path, model)
    await h.start()
    h.core.submit("wait")
    await h.until(lambda: model.calls == 1)
    await h.stop()
    assert h.exited and not h.browser.open
    saved = json.loads(next(tmp_path.glob("*/state.json")).read_text("utf-8"))
    assert saved["status"] == "cancelled"
    assert h.serving.done() and h.serving.exception() is None


async def test_quit_before_the_loop_serves_still_shuts_down(tmp_path):
    h = Harness(tmp_path, Blocking())
    h.core.quit()
    await asyncio.wait_for(h.core.serve(h.opener), 2)
    assert h.exited


# Approvals (D20)


async def test_approval_shows_the_window_and_runs_once_on_the_exact_call_id(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    assert "show" in h.ui.calls
    assert card["tool"] == "write" and card["risk"] == "external_write"
    assert card["consequence"] == "it may change the page or send something to this website"
    assert card["fields"][0] == ["Target", "target unknown"]
    h.core.approve(card["call_id"])
    await h.finished()
    assert h.effects == ["x"] and h.view()["result"]["status"] == "completed"
    await h.stop()


async def test_approve_with_a_wrong_call_id_runs_nothing(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.core.approve(uuid.uuid4().hex)
    await asyncio.sleep(0.02)
    assert h.effects == [] and h.view()["approval"] == card
    assert h.kinds()[-1] == "rejected"
    h.core.deny(card["call_id"])
    await h.finished()
    assert h.effects == []
    await h.stop()


async def test_approve_inside_the_arming_delay_is_ignored(tmp_path):
    h = Harness(tmp_path, write_then_finish(), arming_s=0.6)
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.now += 0.599
    h.core.approve(card["call_id"])
    h.core.deny(card["call_id"])
    await asyncio.sleep(0.02)
    assert h.effects == [] and h.view()["approval"] == card
    assert h.kinds()[-2:] == ["ignored", "ignored"]
    h.now += 0.002
    h.core.approve(card["call_id"])
    await h.finished()
    assert h.effects == ["x"]
    await h.stop()


async def test_cancel_during_an_approval_runs_nothing(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.core.cancel()
    await h.finished()
    h.core.approve(card["call_id"])
    await asyncio.sleep(0.02)
    assert h.effects == [] and h.view()["result"]["status"] == "cancelled"
    await h.stop()


async def test_approval_expiry_denies(tmp_path):
    h = Harness(tmp_path, write_then_finish(), expiry_s=0.05)
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    await h.finished()
    assert h.effects == []
    assert "denied (expired" in h.texts()
    h.core.approve(card["call_id"])
    await asyncio.sleep(0.02)
    assert h.effects == []
    await h.stop()


async def test_an_invalid_create_display_is_refused_before_any_card(tmp_path):
    created = []
    h = Harness(tmp_path, ScriptedModel(action("workspace.create", text="b")))

    async def create(args):
        created.append(args)
        return EchoResult(text=args.text)

    # No prepared display: the shared approval view must refuse before anything is shown.
    h.registry.register(
        Tool("workspace.create", "c", EchoArgs, EchoResult, ActionRisk.LOCAL_WRITE, create)
    )
    await h.start()
    h.core.submit("create")
    await h.finished()
    assert created == [] and "show" not in h.ui.calls
    assert h.view()["result"]["status"] == "failed"
    assert h.view()["approval"] is None
    await h.stop()


# Take over (D21)


async def test_take_over_pauses_at_the_next_step_and_resume_invalidates_ids(tmp_path):
    gate = asyncio.Event()

    class Gated:
        def __init__(self):
            self.inner = ScriptedModel(
                action("echo", text="a"), {"kind": "finish", "result": "done"}
            )
            self.calls = 0

        async def generate(self, request):
            self.calls += 1
            if self.calls == 1:
                await gate.wait()
            return await self.inner.generate(request)

    from test_tools import echo_tool

    model = Gated()
    h = Harness(tmp_path, model)
    h.registry.register(echo_tool())
    await h.start()
    h.core.submit("echo")
    await h.until(lambda: model.calls == 1)
    h.core.take_over()
    assert h.view()["take_over"] == "requested"
    gate.set()
    await h.until(lambda: h.view()["take_over"] == "active")
    assert model.calls == 1 and h.browser.invalidated == 0
    assert "never reads or types passwords or one-time codes" in h.texts()
    h.core.resume()
    await h.finished()
    assert h.browser.invalidated == 1 and model.calls == 2
    assert h.view()["take_over"] == "none" and h.view()["result"]["status"] == "completed"
    await h.stop()


async def test_take_over_during_an_approval_denies_it_first(tmp_path):
    h = Harness(
        tmp_path,
        ScriptedModel(action("write", text="x"), {"kind": "finish", "result": "denied"}),
    )
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.core.take_over()
    await h.until(lambda: h.view()["take_over"] == "active")
    assert h.effects == [] and h.view()["approval"] is None
    assert "denied (take over)" in h.texts()
    h.core.approve(card["call_id"])
    h.core.resume()
    await h.finished()
    assert h.effects == []
    await h.stop()


async def test_cancel_during_take_over_ends_cancelled(tmp_path):
    from test_tools import echo_tool

    h = Harness(tmp_path, ScriptedModel(action("echo", text="a"), action("echo", text="b")))
    h.registry.register(echo_tool())
    h.core._take_over = "requested"  # As if requested before the first step.
    await h.start()
    h.core.submit("echo")
    await h.until(lambda: h.view()["take_over"] == "active")
    h.core.cancel()
    await h.finished()
    assert h.view()["result"]["status"] == "cancelled" and h.browser.invalidated == 0
    await h.stop()


async def test_resume_or_take_over_without_a_task_is_refused(tmp_path):
    h = Harness(tmp_path, Blocking())
    await h.start()
    h.core.resume()
    h.core.take_over()
    h.core.cancel()
    assert h.kinds()[-3:] == ["refused", "refused", "refused"]
    await h.stop()


# Actions in the activity view (D22) and secrets


async def test_actions_show_tool_target_and_a_capped_argument_summary(tmp_path):
    from test_tools import echo_tool

    long = "‮" + "y" * 300
    h = Harness(
        tmp_path, ScriptedModel(action("echo", text=long), {"kind": "finish", "result": "ok"})
    )
    h.registry.register(echo_tool())
    handler = LogHandler(h.log, describe=h.core.describe)
    logging.getLogger("zoro").addHandler(handler)
    previous = logging.getLogger("zoro").level
    logging.getLogger("zoro").setLevel(logging.INFO)
    try:
        await h.start()
        h.core.submit("echo")
        await h.finished()
    finally:
        logging.getLogger("zoro").removeHandler(handler)
        logging.getLogger("zoro").setLevel(previous)
    actions = [e["text"] for e in h.log.read(0)["events"] if e["kind"] == "action"]
    assert len(actions) == 1 and actions[0].startswith("echo ")
    assert "‮" not in actions[0] and len(actions[0]) <= 120
    assert "yyyy" in actions[0]
    await h.stop()


async def test_the_api_key_never_reaches_an_event_or_the_window(tmp_path, monkeypatch):
    secret = "sk-ZORO-SECRET-" + uuid.uuid4().hex
    seen_headers = []
    replies = [
        '{"kind":"tool","call":{"name":"browser.click","arguments":{"element_id":"s1e1"}}}',
        '{"kind":"finish","result":"done"}',
    ]

    def respond(request):
        seen_headers.append(request.headers.get("authorization", ""))
        if len(seen_headers) == 3:
            return httpx.Response(401, json={"error": {"message": f"bad key {secret}"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": replies.pop(0)}}]})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(**kwargs, transport=httpx.MockTransport(respond)),
    )

    class Browser(FakeBrowser):
        def __init__(self, **kwargs):
            super().__init__()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def click(self, element_id):
            return PageState(url="http://local", title="t", text="clicked")

    ui = FakeUi()
    log = EventLog(on_append=ui.wake)
    core = ShellCore(log, ui, arming_s=0.0)
    handler = LogHandler(log, describe=core.describe)
    zoro_logger = logging.getLogger("zoro")
    previous = zoro_logger.level
    zoro_logger.addHandler(handler)
    zoro_logger.setLevel(logging.INFO)

    def opener():
        return open_session(
            RuntimeConfig(),
            model="m",
            base_url="http://local/v1",
            api_key=secret,
            artifact_root=tmp_path,
            headless=False,
            browser_factory=Browser,
            action_format="json_object",
        )

    sent_to_window = []
    try:
        serving = asyncio.create_task(core.serve(opener))
        await Harness.until(lambda: log.read(0)["view"].get("ready"))
        core.submit("click it")
        await Harness.until(lambda: log.read(0)["view"]["approval"] is not None)
        sent_to_window.append(json.dumps(log.read(0)))
        core.approve(log.read(0)["view"]["approval"]["call_id"])
        await Harness.until(lambda: not log.read(0)["view"]["running"])
        core.submit("again")
        await Harness.until(lambda: not log.read(0)["view"]["running"])
        sent_to_window.append(json.dumps(log.read(0)))
        core.quit()
        await serving
    finally:
        zoro_logger.removeHandler(handler)
        zoro_logger.setLevel(previous)
    assert seen_headers[0] == f"Bearer {secret}" and len(seen_headers) == 3
    assert log.read(0)["view"]["result"]["status"] == "failed"
    for text in sent_to_window:
        assert secret not in text and "ZORO-SECRET" not in text
    assert all("ZORO-SECRET" not in (e["text"] + e["kind"]) for e in log.read(0)["events"])


def test_core_module_never_reads_the_environment():
    source = open(core_module.__file__, encoding="utf-8").read()
    assert "environ" not in source and "getenv" not in source


# Single instance (D15)


@WINDOWS
def test_a_second_instance_is_refused_until_the_first_releases():
    from zoro.shell.instance import SingleInstance

    name = f"Local\\ZoroShellTest-{uuid.uuid4().hex}"
    first, second = SingleInstance(name), SingleInstance(name)
    assert first.acquire() is True
    assert second.acquire() is False
    first.release()
    assert second.acquire() is True
    second.release()


@WINDOWS
def test_second_start_prints_the_message_and_exits_1(capsys, monkeypatch):
    from zoro.shell import app
    from zoro.shell.instance import SingleInstance

    name = f"Local\\ZoroShellTest-{uuid.uuid4().hex}"
    monkeypatch.setattr(app, "MUTEX_NAME", name)
    holder = SingleInstance(name)
    assert holder.acquire()
    try:
        with pytest.raises(SystemExit) as exited:
            app.single_instance("ctrl+alt+space")
        assert exited.value.code == 1
        assert capsys.readouterr().err.strip() == ("Zoro shell is already running (Ctrl+Alt+Space)")
    finally:
        holder.release()


@WINDOWS
def test_a_second_start_brings_up_the_window_of_the_first():
    from zoro.shell.instance import SingleInstance

    name = f"Local\\ZoroShellTest-{uuid.uuid4().hex}"
    first, second, shown = SingleInstance(name), SingleInstance(name), threading.Event()
    assert first.acquire()
    try:
        first.on_show(shown.set)
        assert not second.acquire()
        second.show_other()
        assert shown.wait(5)
    finally:
        first.release()


def test_shell_takes_the_cli_options_except_goal_and_headed(monkeypatch):
    from zoro.shell import app

    monkeypatch.setenv("ZORO_MODEL", "m")
    args = app.parse_args(
        [
            "--max-iterations",
            "5",
            "--timeout",
            "30",
            "--trust-destination",
            "http://127.0.0.1:8000",
            "--action-format",
            "json_object",
            "--hotkey",
            "ctrl+shift+f12",
        ]
    )
    assert (args.model, args.max_iterations, args.timeout) == ("m", 5, 30)
    assert args.trust_destination == ["http://127.0.0.1:8000"] and args.hotkey == "ctrl+shift+f12"
    for bad in (["goal"], ["--headed"]):
        with pytest.raises(SystemExit):
            app.parse_args(bad)


async def test_quit_marks_shutdown_before_session_cleanup(tmp_path):
    h = Harness(tmp_path, Blocking())
    await h.start()
    h.ui.calls.clear()
    h.core.quit()
    assert h.core.shutting_down and h.ui.calls[0] == "begin_shutdown"
    await h.serving


def test_rate_limit_telemetry_becomes_a_readable_activity_line():
    log = EventLog()
    core = ShellCore(log, FakeUi())
    handler = LogHandler(log, core.describe)
    handler.emit(
        logging.LogRecord(
            "zoro",
            logging.INFO,
            "",
            0,
            json.dumps({"event": "model_rate_limited", "wait_ms": 2000, "reason": "429"}),
            (),
            None,
        )
    )
    assert log.read(0)["events"][0]["text"] == ("Waiting 2 s for the model service's rate limit")


@pytest.mark.parametrize("shutdown", [False, True])
@pytest.mark.parametrize("pipe", [False, True])
@pytest.mark.parametrize("exception", [ConnectionResetError(), RuntimeError()])
@pytest.mark.parametrize("callback", [False, True])
def test_shutdown_handler_drops_only_pipe_connection_resets(shutdown, pipe, exception, callback):
    from zoro.shell.app import Shell

    core = ShellCore(EventLog(), FakeUi())
    shell = Shell(core, lambda: None, None, None)
    loop = asyncio.new_event_loop()
    reported = []
    loop.set_exception_handler(lambda loop, context: reported.append(context))
    # Exercise the handler installed by the real worker, without opening GUI/browser resources.
    shell._install_exception_handler(loop)

    class PipeTransport(asyncio.BaseTransport):
        def connection_lost(self):
            pass

    transport = PipeTransport({"pipe": object()} if pipe else {"socket": object()})
    context = {"exception": exception}
    if callback:
        context["handle"] = asyncio.Handle(transport.connection_lost, (), loop)
    else:
        context["transport"] = transport
    try:
        loop.call_exception_handler(context)
        assert reported == [context]  # Before shutdown, even pipe resets are reported.
        reported.clear()
        if shutdown:
            core.quit()
        loop.call_exception_handler(context)
        suppressed = shutdown and pipe and isinstance(exception, ConnectionResetError)
        assert reported == ([] if suppressed else [context])
    finally:
        loop.close()


def test_shell_default_timeout_is_300_s_and_the_cli_keeps_120_s(monkeypatch):
    """D34 (F-deadline): rate-limit waits count against the run deadline."""
    from zoro import cli
    from zoro.shell import app

    monkeypatch.setenv("ZORO_MODEL", "m")
    assert app.parse_args([]).timeout == 300
    parser = argparse.ArgumentParser()
    cli.add_run_options(parser)
    assert parser.parse_args([]).timeout == 120


def test_repeated_limits_update_one_wait_and_keep_other_steps():
    core = ShellCore(EventLog(), FakeUi())
    core._step("wait", "Wait 20 seconds")
    core._step("wait", "Wait 5 seconds")
    assert [s["text"] for s in core._steps] == ["Wait 5 seconds"]
    core._step("act", "Opened the page")
    core._step("wait", "Wait 2 seconds")
    assert [s["kind"] for s in core._steps] == ["wait", "act", "wait"]
