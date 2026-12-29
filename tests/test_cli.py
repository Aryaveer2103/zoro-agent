import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager

import httpx
import pytest

from zoro import cli
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.tools.browser.page_state import PageState


def test_cli_help():
    result = subprocess.run(
        [sys.executable, "-m", "zoro.cli", "--help"], capture_output=True, text=True
    )
    assert result.returncode == 0
    assert "--max-iterations" in result.stdout
    assert "--action-format" in result.stdout


@pytest.mark.parametrize("value", [None, "tools", "json_object"])
def test_cli_forwards_action_format_with_tools_default(monkeypatch, value):
    received = []

    async def execute(*args, **kwargs):
        received.append(kwargs["action_format"])
        return 0

    monkeypatch.setattr(cli, "_execute", execute)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    argv = ["zoro", "Read", "--model", "test"]
    if value is not None:
        argv.extend(["--action-format", value])
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0
    assert received == [value or "tools"]


def test_cli_rejects_unknown_action_format_before_resources(tmp_path):
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "zoro.cli",
            "Read",
            "--model",
            "test",
            "--action-format",
            "answer",
            "--artifacts",
            str(tmp_path / "runs"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "invalid choice" in result.stderr
    assert not (tmp_path / "runs").exists()


def test_cli_requires_explicit_model(monkeypatch, tmp_path):
    # The CLI also accepts the window's saved choice. Never use the real profile.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("ZORO_MODEL", raising=False)
    result = subprocess.run(
        [sys.executable, "-m", "zoro.cli", "Read a page"], capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "ZORO_MODEL" in result.stderr


def test_default_decision_harness_is_offline():
    import asyncio

    from zoro.intelligence.decision.evaluate import _run

    # Also exercised through the installed entry point during final verification.
    asyncio.run(_run(["deterministic"]))


def test_cli_bad_config_does_not_create_artifacts(tmp_path, monkeypatch):
    monkeypatch.setenv("ZORO_MODEL", "test")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "zoro.cli",
            "Read",
            "--max-iterations",
            "0",
            "--artifacts",
            str(tmp_path / "runs"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert not (tmp_path / "runs").exists()


def test_cli_explains_oversized_goal_before_resources(tmp_path, monkeypatch):
    monkeypatch.setenv("ZORO_MODEL", "test")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "zoro.cli",
            "é" * 4001,
            "--artifacts",
            str(tmp_path / "runs"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "8,000 UTF-8 bytes" in result.stderr
    assert not (tmp_path / "runs").exists()


def test_cli_rejects_ambiguous_trusted_destination_before_resources(tmp_path, monkeypatch):
    monkeypatch.setenv("ZORO_MODEL", "test")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "zoro.cli",
            "Read",
            "--trust-destination",
            "localhost",
            "--artifacts",
            str(tmp_path / "runs"),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 2
    assert "trust-destination" in result.stderr
    assert not (tmp_path / "runs").exists()


def test_cli_records_resource_failure_chain_without_details(tmp_path, monkeypatch):
    class MissingBrowser:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            try:
                raise FileNotFoundError("private path")
            except FileNotFoundError as exc:
                raise RuntimeError("private detail") from exc

        async def __aexit__(self, *exc_info):
            return None

    monkeypatch.setattr(cli, "PlaywrightBackend", MissingBrowser)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    monkeypatch.setattr(sys, "argv", ["zoro", "Read", "--model", "m", "--artifacts", str(tmp_path)])
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 1
    state = json.loads(next(tmp_path.glob("*/state.json")).read_text(encoding="utf-8"))
    assert state["status"] == "failed"
    message = state["failures"][-1]["message"]
    assert "RuntimeError <- FileNotFoundError" in message
    assert "private" not in message


@pytest.mark.parametrize(
    ("timeout_args", "expected"),
    [
        ([], {"connect": 30.0, "read": 120.0, "write": 30.0, "pool": 30.0}),
        (["--timeout", "120"], {"connect": 30.0, "read": 120.0, "write": 30.0, "pool": 30.0}),
        (["--timeout", "0.5"], {"connect": 0.5, "read": 0.5, "write": 0.5, "pool": 0.5}),
    ],
)
def test_cli_propagates_timeout_to_model_http_request(
    timeout_args,
    expected,
    tmp_path,
    monkeypatch,
    capsys,
):
    """Exercise argparse, composition, runtime and real HTTPX request construction."""
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {"function": {"name": "finish", "arguments": '{"result":"OK"}'}}
                            ]
                        }
                    }
                ],
            },
        )

    # Replace network I/O and browser startup only; keep the timeout-owning client real.
    client_type = httpx.AsyncClient

    def local_client(**kwargs):
        return client_type(**kwargs, transport=httpx.MockTransport(respond))

    @asynccontextmanager
    async def unused_browser(**kwargs):
        yield object()

    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    monkeypatch.setattr(cli.httpx, "AsyncClient", local_client)
    monkeypatch.setattr(cli, "PlaywrightBackend", unused_browser)
    monkeypatch.setattr(cli, "configure_logging", lambda: None)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "zoro",
            "Reply OK",
            "--model",
            "fixture",
            "--base-url",
            "http://local/v1",
            "--artifacts",
            str(tmp_path),
            *timeout_args,
        ],
    )
    with pytest.raises(SystemExit) as result:
        cli.main()

    assert result.value.code == 0
    assert len(requests) == 1
    assert "authorization" not in requests[0].headers
    assert requests[0].extensions["timeout"] == expected
    assert capsys.readouterr().out.strip() == "OK"


@pytest.mark.parametrize(
    ("answers", "expected_status", "expected_clicks"),
    [
        (["yes"], Status.COMPLETED, ["s1e1"]),
        (["", "maybe", "yes"], Status.COMPLETED, ["s1e1"]),
        (["no"], Status.COMPLETED, []),
        ([], Status.CANCELLED, []),
        (["interrupt"], Status.CANCELLED, []),
    ],
)
async def test_cli_approval_keeps_browser_open_and_fails_closed_on_eof(
    answers, expected_status, expected_clicks, tmp_path, monkeypatch, capsys
):
    browser = None

    class Browser:
        def __init__(self, **kwargs):
            nonlocal browser
            browser = self
            self.open = False
            self.clicks = []

        async def __aenter__(self):
            self.open = True
            return self

        async def __aexit__(self, *exc_info):
            self.open = False

        async def click(self, element_id):
            assert self.open
            self.clicks.append(element_id)
            return PageState(url="http://local", title="result", text="done")

    def read(prompt):
        assert browser.open
        assert browser.clicks == []
        assert "browser.click" in prompt
        assert "s1e1" in prompt
        if answers:
            answer = answers.pop(0)
            if answer == "interrupt":
                raise KeyboardInterrupt
            return answer
        raise EOFError

    responses = iter(
        [
            '{"kind":"tool","call":{"name":"browser.click","arguments":{"element_id":"s1e1"}}}',
            '{"kind":"finish","result":"done"}',
        ]
    )

    def respond(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": next(responses)}}]})

    client_type = httpx.AsyncClient

    def local_client(**kwargs):
        return client_type(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(cli, "PlaywrightBackend", Browser)
    monkeypatch.setattr(cli, "input", read, raising=False)
    monkeypatch.setattr(cli.httpx, "AsyncClient", local_client)
    state = AgentState(goal="click")
    if expected_status == Status.CANCELLED:
        with pytest.raises(asyncio.CancelledError):
            await cli._execute(
                state,
                RuntimeConfig(),
                model="test",
                base_url="http://local/v1",
                artifact_root=tmp_path,
                headed=False,
                action_format="json_object",
            )
    else:
        assert (
            await cli._execute(
                state,
                RuntimeConfig(),
                model="test",
                base_url="http://local/v1",
                artifact_root=tmp_path,
                headed=False,
                action_format="json_object",
            )
            == 0
        )
    assert state.status == expected_status
    assert browser.clicks == expected_clicks
    assert not browser.open
    assert (
        json.loads((tmp_path / state.task_id / "state.json").read_text())["status"]
        == expected_status
    )
    assert "external_write" in capsys.readouterr().err


def test_the_terminal_uses_the_model_chosen_in_the_window_and_says_so(
    tmp_path, monkeypatch, capsys
):
    from zoro.persona.settings import Companion, save, settings_path

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("ZORO_MODEL", raising=False)
    assert cli.default_artifacts() == tmp_path / "Zoro" / "runs"
    assert cli.chosen_model() == ""
    monkeypatch.setattr(sys, "argv", ["zoro", "Read"])
    with pytest.raises(SystemExit):
        cli.main()
    assert "Choose a model" in capsys.readouterr().err
    settings_path().parent.mkdir(parents=True)
    save(settings_path(), Companion(model="ollama:qwen3:4b"))
    asked = []
    monkeypatch.setattr(cli, "startup_check", lambda model, url: asked.append(model))
    monkeypatch.setattr(cli, "configure_logging", lambda: (_ for _ in ()).throw(SystemExit(7)))
    folder = str(tmp_path / "files")
    monkeypatch.setattr(sys, "argv", ["zoro", "Read", "--workspace-write-root", folder])
    with pytest.raises(BaseException):  # noqa: B017  Stopped before anything opens.
        cli.main()
    assert asked == ["ollama:qwen3:4b"]
    assert "chosen in the window" in capsys.readouterr().err
