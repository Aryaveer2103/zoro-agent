import argparse
import json

import httpx
import pytest
from pydantic import ValidationError
from test_agent_tools import FakeIsolation

from zoro import cli
from zoro.execution.config import LocalReadConfig, Phase8Config, attach_phase8, load_config
from zoro.isolation.models import Network
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

WORKFLOW = {
    "builder": {"provider": "claude", "model": "claude-fixture-builder-5"},
    "reviewer": {"provider": "claude", "model": "claude-fixture-reviewer-5"},
}


async def test_execution_network_is_not_inherited_by_agent_registrations(tmp_path, monkeypatch):
    from zoro.isolation import backend

    isolation = FakeIsolation()
    monkeypatch.setattr(backend, "isolation_class", lambda: lambda *args, **kwargs: isolation)
    config = Phase8Config(
        exchange=str(tmp_path),
        network=Network(allow=("api.anthropic.com",)),
        agents={"claude": "claude-fixture", "codex": "codex-fixture"},
        workflow=WORKFLOW,
    )
    registry = ToolRegistry()
    await attach_phase8(registry, config)
    await registry.prepare(ToolCall(name="agent.claude", arguments={"prompt": "test"})).execute()
    await registry.prepare(
        ToolCall(name="agent_workflow.build", arguments={"prompt": "test"})
    ).execute()
    with pytest.raises(ToolError) as refused:
        registry.prepare(ToolCall(name="agent.codex", arguments={"prompt": "test"}))
    assert refused.value.code == "agent_provider_unavailable"
    assert len(isolation.calls) == 2
    assert all(request.network == Network() for request in isolation.calls)


async def test_each_agent_and_workflow_uses_only_its_registered_network(tmp_path, monkeypatch):
    from zoro.isolation import backend

    isolation = FakeIsolation()
    monkeypatch.setattr(backend, "isolation_class", lambda: lambda *args, **kwargs: isolation)
    config = Phase8Config(
        exchange=str(tmp_path),
        network=Network(allow=("execution.example.com",)),
        agents={"claude": "claude-fixture", "codex": "codex-fixture"},
        agent_networks={
            "claude": Network(allow=("api.anthropic.com",)),
            "codex": Network(allow=("api.openai.com",)),
        },
        workflow=WORKFLOW,
    )
    registry = ToolRegistry()
    await attach_phase8(registry, config)
    for name in (
        "agent.claude",
        "agent_workflow.build",
        "agent_workflow.report",
        "agent_workflow.review",
    ):
        await registry.prepare(
            ToolCall(
                name=name,
                arguments={"prompt": "bounded fixture"}
                if name != "agent_workflow.report" and name != "agent_workflow.review"
                else {},
            )
        ).execute()
    assert [request.network for request in isolation.calls] == [config.agent_networks["claude"]] * 3
    assert [request.argv[5] for request in isolation.calls] == [
        "claude-fixture",
        "claude-fixture-builder-5",
        "claude-fixture-reviewer-5",
    ]
    assert [request.profile for request in isolation.calls] == ["agent", "agent", "reviewer"]


def test_phase8_is_opt_in_and_no_default_registration(tmp_path):
    parser = argparse.ArgumentParser()
    cli.add_run_options(parser)
    args = parser.parse_args([])
    assert args.phase8_config is None
    registry = ToolRegistry()
    assert registry.specs() == []


@pytest.mark.parametrize("layer", ["config", "admission"])
async def test_custom_session_data_roots_remain_protected(tmp_path, layer):
    from zoro.isolation.backend import WslIsolation

    protected = tmp_path / "private-session-data"
    if layer == "admission":
        with pytest.raises(ToolError, match="Trusted"):
            WslIsolation(tmp_path, trusted_paths=(protected,))
    else:
        config_path = tmp_path.parent / (tmp_path.name + "-config.json")
        config_path.write_text(json.dumps({"exchange": str(tmp_path)}))
        with pytest.raises(ToolError, match="Trusted"):
            load_config(config_path, trusted_paths=(protected,))


@pytest.mark.parametrize(
    "bad",
    [
        {"host_shell": True},
        {"exchange": "C:\\"},
        {"network": {"allow": ["localhost"]}},
        {"graph": {"scopes": ["Mail.ReadWrite"]}},
    ],
)
def test_config_cannot_enable_host_fallback_or_broad_oauth(tmp_path, bad):
    path = tmp_path / "config.json"
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    path.write_text(json.dumps({"exchange": str(exchange), **bad}))
    with pytest.raises(ValidationError) as failure:
        load_config(path)
    assert {error["loc"][0] for error in failure.value.errors()} == set(bad)


@pytest.mark.parametrize("workflow", [False, True])
async def test_explicit_config_registers_tools_without_launching_or_acquiring_secrets(
    tmp_path, workflow
):
    config = Phase8Config(
        exchange=str(tmp_path),
        agents={"claude": "claude-fixture", "codex": "codex-fixture"},
        workflow=WORKFLOW if workflow else None,
    )
    registry = ToolRegistry()
    await attach_phase8(registry, config)
    names = {s.name for s in registry.specs()}
    expected = {"execution.shell", "execution.python", "agent.claude", "agent.codex"}
    if workflow:
        # Only the explicit owner workflow block creates the fixed workflow (D112).
        expected |= {"agent_workflow.build", "agent_workflow.report", "agent_workflow.review"}
    assert names == expected
    assert not list(tmp_path.iterdir())


def role(provider, model):
    return {"provider": provider, "model": model}


CLAUDE_X = role("claude", "claude-x-5")


@pytest.mark.parametrize(
    "workflow",
    [
        {"builder": CLAUDE_X, "reviewer": CLAUDE_X},
        {"builder": CLAUDE_X, "reviewer": role("claude", "Claude-X-5")},
        {"builder": CLAUDE_X, "reviewer": role("claude", "claude-x-5-20261001")},
        {"builder": CLAUDE_X, "reviewer": role("codex", "gpt-x-5")},
        {"builder": role("codex", "gpt-x-5"), "reviewer": CLAUDE_X},
        {"builder": role("claude", "opus"), "reviewer": CLAUDE_X},
        {"builder": role("gemini", "gemini-x"), "reviewer": CLAUDE_X},
        {"builder": CLAUDE_X},
        {"builder": CLAUDE_X, "reviewer": {**role("claude", "claude-y-5"), "write": True}},
    ],
    ids=[
        "same",
        "case",
        "snapshot",
        "codex-reviewer",
        "codex-builder",
        "alias",
        "unaudited",
        "no-reviewer",
        "reviewer-write",
    ],
)
def test_workflow_config_requires_distinct_operational_model_identities(tmp_path, workflow):
    path = tmp_path / "config.json"
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    path.write_text(json.dumps({"exchange": str(exchange), "workflow": workflow}))
    with pytest.raises(ValidationError) as failure:
        load_config(path)
    assert {error["loc"][0] for error in failure.value.errors()} == {"workflow"}


@pytest.mark.parametrize(
    "bad",
    [
        {"provider_status": {"codex": "operational"}},
        {"providers": {"codex": {"enabled": True}}},
        {"agents": {"gemini": "gemini-fixture"}},
    ],
)
def test_config_cannot_enable_or_add_a_provider(tmp_path, bad):
    path = tmp_path / "config.json"
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    path.write_text(json.dumps({"exchange": str(exchange), **bad}))
    with pytest.raises(ValidationError):
        load_config(path)


async def test_a_full_codex_binary_record_in_config_still_cannot_enable_it(tmp_path, monkeypatch):
    from zoro.isolation import backend

    isolation = FakeIsolation()
    monkeypatch.setattr(backend, "isolation_class", lambda: lambda *args, **kwargs: isolation)
    record = {
        "sha256": "0" * 64,
        "version": "codex-cli 0.162.1",
        "licence_review": "owner",
        "tool_surface_audit": "claimed audit",
    }
    config = Phase8Config(
        exchange=str(tmp_path),
        agents={"codex": "gpt-fixture-5"},
        agent_binaries={"codex": record},
        agent_networks={"codex": Network(allow=("api.openai.com",))},
    )
    registry = ToolRegistry()
    await attach_phase8(registry, config)
    with pytest.raises(ToolError) as refused:
        registry.prepare(ToolCall(name="agent.codex", arguments={"prompt": "x"}))
    assert refused.value.code == "agent_provider_unavailable"
    assert not isolation.calls


def test_valid_workflow_config_loads(tmp_path):
    path = tmp_path / "config.json"
    exchange = tmp_path / "exchange"
    exchange.mkdir()
    path.write_text(json.dumps({"exchange": str(exchange), "workflow": WORKFLOW}))
    config = load_config(path)
    assert config.workflow is not None
    assert config.workflow.builder.model != config.workflow.reviewer.model


async def test_config_rejects_repository_as_exchange(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(ToolError, match="Exchange"):
        await attach_phase8(ToolRegistry(), Phase8Config(exchange=str(tmp_path)))


async def test_partial_connector_registration_closes_its_http_client(tmp_path, monkeypatch):
    client = httpx.AsyncClient(trust_env=False)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)
    config = Phase8Config(
        exchange=str(tmp_path),
        graph=True,
        local_reads=(
            LocalReadConfig(
                name="connector.mail_headers", server_argv=("/bin/true",), tool="lookup"
            ),
        ),
    )
    with pytest.raises(ValueError, match="already registered"):
        await attach_phase8(ToolRegistry(), config)
    assert client.is_closed
