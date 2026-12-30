"""The person's own agent program in the window (D173): plain words, the vendor's own sign-in."""

import asyncio
import sys
from types import SimpleNamespace

import httpx
import pytest
from test_shell_core import Harness, write_then_finish

from zoro.engines.base import EngineError, EngineModel, EngineStatus
from zoro.engines.claude_code import ClaudeCode
from zoro.intelligence.generative.hub import ModelHub
from zoro.shell import core as core_module


class Program(ClaudeCode):
    def __init__(self, status):
        super().__init__(program=None)
        self.told = status

    async def status(self):
        return self.told

    def sign_in(self):
        return ["/usr/bin/claude", "auth", "login"] if self.told.installed else []


def hub_with(client, tmp_path, status):
    hub = ModelHub(client)
    hub.record_path = tmp_path / "models.json"
    hub.__dict__["engines"] = {"claude-code": Program(status)}
    return hub


async def test_the_picker_groups_models_and_says_what_to_do_next(tmp_path):
    ready = EngineStatus(installed=True, signed_in=True, version="2.1.0")
    waiting = EngineStatus(installed=True, next="Sign in to Claude Code in its own window")
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(500))
    ) as client:
        for status, offered in ((ready, True), (waiting, False)):
            hub = hub_with(client, tmp_path, status)
            await hub.initialize(None)
            await hub.discover()
            view = hub.view()
            groups = [c["group"] for c in view["choices"]]
            order = ["Your subscriptions", "API keys", "On this computer"]
            assert groups == sorted(groups, key=order.index)
            mine = [c for c in view["choices"] if c["id"].startswith("claude-code:")]
            assert bool(mine) is offered
            assert all(c["group"] == "Your subscriptions" for c in mine)
            assert view["engines"][0]["next"] == status.next


async def test_the_sign_in_button_opens_the_vendors_own_command(tmp_path, monkeypatch):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    status = EngineStatus(installed=True)
    asked = []

    async def look():
        asked.append("status")

    h.core._model_hub = SimpleNamespace(
        engines={"claude-code": Program(status)},
        engine_status=look,
        view=lambda: {"selected": "x", "choices": []},
    )
    started = []

    async def start(*command, **options):
        started.append((command, options))
        return SimpleNamespace(wait=lambda: asyncio.sleep(0))

    monkeypatch.setattr(core_module.shutil, "which", lambda _: "/usr/bin/xdg-terminal-exec")
    monkeypatch.setattr(core_module.asyncio, "create_subprocess_exec", start)
    h.core.engine_sign_in("claude-code")
    await h.until(lambda: asked)
    command, options = started[0]
    assert command == ("/usr/bin/xdg-terminal-exec", "/usr/bin/claude", "auth", "login")
    assert options["stdout"] == options["stderr"] == asyncio.subprocess.DEVNULL  # Never read.
    h.core.engine_sign_in("rm -rf")
    assert len(started) == 1
    await h.stop()


async def test_a_scheduled_task_never_uses_a_subscription(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core._session.model = EngineModel(Program(EngineStatus(installed=True)), "x")
    unattended = SimpleNamespace(model="")
    h.core.autonomy.service = SimpleNamespace(config=SimpleNamespace(unattended=unattended))
    fire = SimpleNamespace(schedule=SimpleNamespace(name="Morning"))
    assert await h.core.run_fire(fire) == "failed"
    assert "Scheduled tasks do not use a subscription" in h.texts()
    h.core.autonomy.service = None
    await h.stop()


async def test_a_sign_in_that_cannot_start_says_why(tmp_path, monkeypatch):
    h = Harness(tmp_path, write_then_finish())
    await h.start()

    def busy():
        raise EngineError("engine_busy", "Grok Build is in a running task")

    programs = {
        "grok-build": SimpleNamespace(sign_in=busy),
        "antigravity": Program(EngineStatus(installed=True)),
    }
    h.core._model_hub = SimpleNamespace(
        engines=programs, view=lambda: {"selected": "x", "choices": []}
    )
    h.core.engine_sign_in("grok-build")
    assert "is in a running task" in h.texts()
    monkeypatch.setattr(core_module.shutil, "which", lambda _: None)
    h.core.engine_sign_in("antigravity")
    assert "zoro-models sign-in antigravity" in h.texts()
    await h.stop()


async def test_sign_in_from_a_terminal(monkeypatch, capsys):
    from zoro import engines
    from zoro.intelligence.generative import models_cli

    ready = EngineStatus(installed=True, signed_in=True)

    async def status():
        return ready

    one = SimpleNamespace(
        name="Grok Build", sign_in=lambda: [sys.executable, "-c", ""], status=status
    )
    monkeypatch.setattr(engines, "offered", lambda: {"grok-build": one})
    assert await models_cli.run(["sign-in", "grok-build"]) == 0
    assert "Grok Build is ready" in capsys.readouterr().out
    for wrong in (["add", "grok-build"], ["sign-in", "groq"]):
        with pytest.raises(SystemExit):
            await models_cli.run(wrong)
