"""The optional powers (D150): one file, both front ends, and the person's own sign-ins."""

import asyncio
import json
import sys
from pathlib import Path

import private_desktop
import pytest
from test_runtime import ScriptedModel
from test_shell_core import Harness

from zoro import cli, powers
from zoro.agent.runtime import RuntimeConfig
from zoro.notify import Notice
from zoro.powers import Powers, PowersError, session_options
from zoro.session import open_session


def test_choices_are_kept_and_a_broken_file_never_switches_anything_on(tmp_path):
    assert powers.load(tmp_path) == Powers()
    assert not (Powers().clipboard or Powers().own_browser)
    powers.save(tmp_path, Powers(web=False))
    assert powers.load(tmp_path).web is False
    (tmp_path / "powers.json").write_text("{}")
    with pytest.raises(PowersError, match="cannot be used"):
        powers.load(tmp_path)


def test_every_power_is_explained():
    assert set(powers.EXPLAIN) == set(Powers.model_fields)


def test_options_follow_the_switches(tmp_path):
    off = session_options(
        Powers(**dict.fromkeys(Powers.model_fields, False)), tmp_path, lambda: True
    )
    assert not any(off.values())
    on = session_options(Powers(**dict.fromkeys(Powers.model_fields, True)), tmp_path, lambda: True)
    assert on["web"] and on["can_see"]() and on["browser_profile"] == tmp_path / "browser"
    assert on["mcp_config"] is None  # No server was ever added.
    (tmp_path / "mcp.json").write_text("{}")
    assert session_options(Powers(), tmp_path, lambda: True)["mcp_config"] is not None


class NoBrowser:
    def __init__(self, **_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


async def tools(tmp_path, chosen):
    async with open_session(
        RuntimeConfig(),
        model="m",
        base_url="http://localhost:1/v1",
        api_key="",
        artifact_root=tmp_path,
        headless=True,
        browser_factory=NoBrowser,
        **session_options(chosen, tmp_path, lambda: False),
    ) as session:
        return {spec.name for spec in session.registry.specs()}


async def test_a_power_that_is_off_has_no_tools(tmp_path):
    assert {"web.search", "web.read"} <= await tools(tmp_path, Powers())
    assert not {n for n in await tools(tmp_path, Powers(web=False)) if n.startswith("web.")}


def test_the_command_switches_one_power(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(powers, "data_folder", lambda: tmp_path)
    monkeypatch.setattr("sys.argv", ["zoro", "powers", "on", "clipboard"])
    cli.main()
    assert powers.load(tmp_path) == Powers(clipboard=True)
    assert "on   clipboard" in capsys.readouterr().out


async def test_the_window_notifies_for_a_card_and_for_a_long_task(tmp_path):
    model = ScriptedModel(
        {"kind": "tool", "call": {"name": "write", "arguments": {"text": "x"}}},
        {"kind": "finish", "result": "ok", "evidence_call_ids": []},
        {"kind": "finish", "result": "quick", "evidence_call_ids": []},
    )
    shell, told = Harness(tmp_path, model), []

    async def notify(notice):
        told.append(notice)
        return True

    shell.core.notify = notify
    await shell.start()
    shell.core.submit("long")
    await shell.pending()
    shell.now += 60
    shell.core.approve(shell.view()["approval"]["call_id"])
    await shell.finished()
    await shell.until(lambda: len(told) == 2)
    shell.core.submit("quick")
    await shell.finished()
    await asyncio.sleep(0.02)
    assert told == [Notice.APPROVAL, Notice.DONE]
    shell.core.quit()
    await shell.serving


@pytest.mark.linux_desktop
@pytest.mark.skipif(
    sys.platform != "linux" or bool(private_desktop.MISSING),
    reason="needs sway, dbus-run-session and wtype",
)
def test_a_sign_in_by_the_person_is_there_when_zoro_opens_the_profile(tmp_path):
    child = Path(__file__).with_name("linux_signin_child.py")
    browsers = {"PLAYWRIGHT_BROWSERS_PATH": str(Path.home() / ".cache" / "ms-playwright")}
    done = private_desktop.run(
        tmp_path, [sys.executable, str(child), str(tmp_path)], extra=browsers
    )
    result = tmp_path / "signin.json"
    assert result.exists(), done.stderr[-3000:]
    assert json.loads(result.read_text()) == {"True": True, "False": True}
