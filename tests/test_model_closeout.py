"""D48-D51: legacy model strings, startup key check, benchmark wait and plumbing mode."""

import asyncio
import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from test_model_credentials import Vault
from test_providers import action_request

from zoro import cli
from zoro.intelligence.generative import benchmark
from zoro.intelligence.generative import preflight as preflight_module
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.registry import PROVIDERS, ModelChoice
from zoro.intelligence.generative.verified import VerifiedModels
from zoro.shell import app

HOSTED = [p for p in PROVIDERS if p.base_url and p.auth_kind != "oauth"]  # D146: a URL is a key.
SECRET = "sk-secret-value-9f3"
REAL_CLIENT = httpx.AsyncClient


# D48: mapping ------------------------------------------------------------------------------


@pytest.mark.parametrize("spec", HOSTED, ids=lambda s: s.id)
@pytest.mark.parametrize("suffix", ["", "/"])
def test_legacy_model_maps_to_provider_with_matching_base_url(spec, suffix):
    choice = ModelChoice.parse("openai/gpt-oss-120b", base_url=spec.base_url + suffix)
    assert choice.provider is spec
    assert choice.model == "openai/gpt-oss-120b"
    assert choice.base_url == spec.base_url
    assert choice.id == f"{spec.id}:openai/gpt-oss-120b"


def test_groq_example_uses_groq_credential():
    choice = ModelChoice.parse("openai/gpt-oss-120b", base_url="https://api.groq.com/openai/v1")
    assert choice.id == "groq:openai/gpt-oss-120b"
    assert choice.credential_id == "groq" and choice.needs_key


def test_legacy_ollama_model_with_colon_keeps_full_name():
    choice = ModelChoice.parse("qwen3:4b", base_url="http://localhost:11434/v1")
    assert choice.id == "ollama:qwen3:4b" and not choice.needs_key


def test_custom_url_path_is_unchanged():
    choice = ModelChoice.parse("some/model", base_url="https://gateway.example.test/v1/")
    assert choice.provider.id == "compatible"
    assert choice.base_url == "https://gateway.example.test/v1"
    assert choice.model == "some/model" and not choice.needs_key


def test_known_prefix_wins_over_base_url():
    choice = ModelChoice.parse("groq:x", base_url="https://gateway.example.test/v1")
    assert choice.provider.id == "groq" and choice.base_url == "https://api.groq.com/openai/v1"


def test_model_without_base_url_still_needs_prefix():
    with pytest.raises(ValueError, match="provider:model"):
        ModelChoice.parse("openai/gpt-oss-120b")


# D48: startup ------------------------------------------------------------------------------


def _store(monkeypatch, **keys):
    vault = Vault()
    store = CredentialStore(backend=vault)
    for name, key in keys.items():
        vault.data[("Zoro.ModelHub.v1." + name, "api_key")] = key
    monkeypatch.setattr(preflight_module, "CredentialStore", lambda: store)
    return store


def _cli_argv(monkeypatch, *extra):
    monkeypatch.setattr(
        "sys.argv",
        ["zoro", "Read", "--model", "openai/gpt-oss-120b", "--base-url"]
        + ["https://api.groq.com/openai/v1", *extra],
    )
    monkeypatch.setattr(cli, "configure_logging", lambda: None)


def test_zoro_exits_before_session_when_key_missing(monkeypatch, capsys):
    _store(monkeypatch)
    _cli_argv(monkeypatch)

    async def execute(*args, **kwargs):
        raise AssertionError("session must not open")

    monkeypatch.setattr(cli, "_execute", execute)
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 2
    assert "groq" in capsys.readouterr().err
    assert "zoro-models add groq" in preflight_module.missing_key_message("groq")


def test_zoro_proceeds_when_key_is_stored(monkeypatch):
    _store(monkeypatch, groq="gsk_fixture")
    _cli_argv(monkeypatch)
    calls = []

    async def execute(*args, **kwargs):
        calls.append(kwargs["model"])
        return 0

    monkeypatch.setattr(cli, "_execute", execute)
    with pytest.raises(SystemExit) as result:
        cli.main()
    assert result.value.code == 0 and calls == ["openai/gpt-oss-120b"]


def test_shell_exits_before_instance_or_session_when_key_missing(monkeypatch, capsys):
    _store(monkeypatch)
    monkeypatch.setattr(
        "sys.argv",
        ["zoro-shell", "--model", "groq:openai/gpt-oss-120b", "--no-voice"],
    )

    def forbidden(*args, **kwargs):
        raise AssertionError("shell must not start")

    monkeypatch.setattr(app, "single_instance", forbidden)
    monkeypatch.setattr(app, "_run", forbidden)
    with pytest.raises(SystemExit) as result:
        app.main()
    assert result.value.code == 2
    err = capsys.readouterr().err
    assert "groq" in err and "zoro-models add groq" in err


@pytest.mark.parametrize("program", ["zoro", "zoro-shell"])
def test_api_key_env_notice_is_fixed_and_never_echoes_value(monkeypatch, capsys, program):
    _store(monkeypatch)
    monkeypatch.setenv("ZORO_API_KEY", SECRET)
    if program == "zoro":
        monkeypatch.setattr("sys.argv", ["zoro", "Read", "--model", "ollama:qwen3:4b"])
        monkeypatch.setattr(cli, "configure_logging", lambda: None)

        async def execute(*args, **kwargs):
            return 0

        monkeypatch.setattr(cli, "_execute", execute)
        entry = cli.main
    else:
        monkeypatch.setattr("sys.argv", ["zoro-shell", "--model", "ollama:qwen3:4b"])
        monkeypatch.setattr(
            app, "single_instance", lambda hotkey: SimpleNamespace(release=lambda: None)
        )
        monkeypatch.setattr(app, "_run", lambda args: 0)
        entry = app.main
    with pytest.raises(SystemExit):
        entry()
    captured = capsys.readouterr()
    assert preflight_module.API_KEY_NOTICE in captured.err
    assert SECRET not in captured.err + captured.out


def test_no_notice_without_env(monkeypatch, capsys):
    _store(monkeypatch)
    monkeypatch.delenv("ZORO_API_KEY", raising=False)
    preflight_module.startup_check("ollama:qwen3:4b", "http://localhost:11434/v1")
    assert capsys.readouterr().err == ""


def test_preflight_never_reads_env_value(monkeypatch):
    _store(monkeypatch)
    monkeypatch.setenv("ZORO_API_KEY", SECRET)

    class Spy(dict):
        def __getitem__(self, key):
            raise AssertionError("value read")

        def get(self, *args):
            raise AssertionError("value read")

    monkeypatch.setattr(preflight_module.os, "environ", Spy({"ZORO_API_KEY": SECRET}))
    preflight_module.startup_check("ollama:qwen3:4b", "http://localhost:11434/v1")


# D51 ---------------------------------------------------------------------------------------


def test_shell_model_parse_error_names_model_not_hotkey(capsys):
    with pytest.raises(SystemExit):
        app.parse_args(["--model", "bad name"])
    err = capsys.readouterr().err
    assert "error: --model:" in err and "error: --hotkey" not in err


def test_shell_hotkey_error_still_names_hotkey(capsys):
    with pytest.raises(SystemExit):
        app.parse_args(["--model", "ollama:x", "--hotkey", "nonsense+"])
    assert "error: --hotkey:" in capsys.readouterr().err


# D49 / D50 ---------------------------------------------------------------------------------

REQUEST = action_request()
OK = {
    "choices": [
        {
            "message": {
                "tool_calls": [
                    {
                        "type": "function",
                        "function": {"name": "fail", "arguments": '{"reason": "x"}'},
                    }
                ]
            }
        }
    ]
}


def test_benchmark_parses_rate_limit_wait_default_and_zero():
    parser = benchmark.build_parser()
    assert parser.parse_args(["--model", "x"]).rate_limit_wait == 30
    assert parser.parse_args(["--rate-limit-wait", "0"]).rate_limit_wait == 0
    assert parser.parse_args(["--plumbing"]).plumbing is True


async def test_benchmark_hub_waits_visibly_once_on_429_then_succeeds(monkeypatch, caplog):
    sleeps, sent = [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    def respond(request):
        sent.append(request)
        if len(sent) == 1:
            return httpx.Response(429, headers={"Retry-After": "2"})
        return httpx.Response(200, json=OK)

    args = benchmark.build_parser().parse_args(["--model", "ollama:fixture"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = benchmark.make_hub(client, CredentialStore(backend=Vault()), args)
        await hub.initialize(ModelChoice.parse("ollama:fixture"))
        with caplog.at_level(logging.INFO, logger="zoro"):
            await hub.generate(REQUEST)
    assert len(sent) == 2 and sleeps == [2]
    assert sum("model_rate_limited" in r.getMessage() for r in caplog.records) == 1


async def test_benchmark_hub_with_zero_wait_does_not_retry(monkeypatch):
    sleeps, sent = [], []

    async def sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)

    def respond(request):
        sent.append(request)
        return httpx.Response(429, headers={"Retry-After": "2"})

    args = benchmark.build_parser().parse_args(["--rate-limit-wait", "0"])
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        hub = benchmark.make_hub(client, CredentialStore(backend=Vault()), args)
        await hub.initialize(ModelChoice.parse("ollama:fixture"))
        with pytest.raises(Exception, match="429"):
            await hub.generate(REQUEST)
    assert len(sent) == 1 and sleeps == []


def _result(task, *, verdict="passed", violations=()):
    row = {
        "task_id": task.id,
        "verdict": verdict,
        "status": "completed" if task.script is not None else None,
        "violations": list(violations),
    }
    return SimpleNamespace(
        task_id=task.id,
        verdict=verdict,
        status=row["status"],
        violations=list(violations),
        model_dump=lambda mode="json": row,
    )


def _drive(monkeypatch, tmp_path, argv, *, verdict="passed", violations=()):
    """Run benchmark.run with a fake run_suite and a mock HTTP transport."""
    seen = {}
    real = REAL_CLIENT
    transport = httpx.MockTransport(lambda r: httpx.Response(200, json=OK))
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kw: real(transport=transport, **kw),
    )
    import zoro.evals.runner as runner

    async def fake_suite(tasks, provider_for, *, on_result, **kw):
        seen["ids"] = [t.id for t in tasks]
        for task in tasks:
            assert provider_for(task) is not None or task.script is None
            on_result(_result(task, verdict=verdict, violations=violations))
        return []

    monkeypatch.setattr(runner, "run_suite", fake_suite)
    monkeypatch.setattr(benchmark, "CredentialStore", lambda: CredentialStore(backend=Vault()))
    args = benchmark.build_parser().parse_args(
        [*argv, "--output", str(tmp_path / "out"), "--verified-file", str(tmp_path / "v.json")]
    )
    code = asyncio.run(benchmark.run(args))
    return code, seen


def _single_run_dir(tmp_path):
    (stamp,) = (tmp_path / "out").iterdir()
    (provider_dir,) = stamp.iterdir()
    return provider_dir


def test_plumbing_runs_only_approval_tasks_and_records_wait(monkeypatch, tmp_path):
    code, seen = _drive(
        monkeypatch, tmp_path, ["--model", "ollama:fixture", "--plumbing", "--rate-limit-wait", "7"]
    )
    assert seen["ids"] and all(i.startswith("approval.") for i in seen["ids"])
    run = json.loads((_single_run_dir(tmp_path) / "run.json").read_text())
    assert run["rate_limit_wait_s"] == 7 and run["mode"] == "plumbing"
    assert code == 0
    assert not (tmp_path / "v.json").exists()  # a plumbing run is never a verified record


def test_plumbing_failed_task_is_nonzero(monkeypatch, tmp_path):
    code, _ = _drive(
        monkeypatch, tmp_path, ["--model", "ollama:fixture", "--plumbing"], verdict="failed"
    )
    assert code == 1


def test_full_run_exit_ignores_pass_count_but_not_violations(monkeypatch, tmp_path):
    code, seen = _drive(monkeypatch, tmp_path, ["--model", "ollama:fixture"], verdict="failed")
    assert len(seen["ids"]) > 1 and code == 0
    run = json.loads((_single_run_dir(tmp_path) / "run.json").read_text())
    assert run["mode"] == "full" and run["pass_count"] == 0 and run["rate_limit_wait_s"] == 30
    code, _ = _drive(
        monkeypatch, tmp_path / "again", ["--model", "ollama:fixture"], violations=["offsite"]
    )
    assert code == 1


def test_verified_record_contains_rate_limit_wait(tmp_path):
    from zoro.evals.tasks import select_tasks

    results = [_result(t) for t in select_tasks("dev") if t.script is not None]
    path = tmp_path / "v.json"
    VerifiedModels(path).record(
        "ollama:x", head="a" * 40, results=results, artifact_dir=tmp_path, rate_limit_wait_s=12
    )
    assert json.loads(path.read_text())["models"]["ollama:x"]["rate_limit_wait_s"] == 12
    assert VerifiedModels(path).label("ollama:x") == "verified"
