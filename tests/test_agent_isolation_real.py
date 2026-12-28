"""Agent provisioning, persistence and workflow through real isolation; synthetic credentials.

D111: Claude runs only as a split-plane controller (see test_agent_split_plane_real.py);
Codex has no supported mediated-only interface and stays fail-closed in production.
"""

import json
from dataclasses import replace

import p8_agent_fixture
import pytest
from p8_agent_fixture import guest_command, registration, script
from workspace_platform import WINDOWS_ONLY

from zoro.agent_tools.tools import AgentArgs
from zoro.agent_tools.workflow import BuildReviewWorkflow, EmptyArgs
from zoro.isolation.models import RunRequest
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

# D127 L1c: coding-agent planes are Windows/WSL-only; Linux refuses them typed.
pytestmark = WINDOWS_ONLY(
    "test_isolation_linux.py::test_agent_and_browser_profiles_refuse_typed_on_linux"
)

agent_fixture = p8_agent_fixture.agent_fixture


@pytest.mark.parametrize("review", [False, True])
async def test_codex_production_execution_stays_fail_closed(agent_fixture, review):
    backend, _, _ = agent_fixture
    result = await backend.run(registration("codex").request("must not run", review=review))
    assert result.exit_code != 0 and "agent_auth_scope_unverified" in result.stderr
    assert result.stdout == "" and not list(backend.exchange.iterdir())


@pytest.mark.parametrize("provider", ["claude", "codex"])
async def test_missing_auth_explicitly_refuses_without_host_fallback(agent_fixture, provider):
    backend, _, root = agent_fixture
    await guest_command(
        backend,
        f"from pathlib import Path; Path({root + '/auth/' + provider + '/.zoro-ready'!r}).unlink()",
    )
    result = await backend.run(registration(provider).request("must not run"))
    assert result.exit_code != 0 and "agent_auth_required" in result.stderr


@pytest.mark.parametrize("failure", ["hash", "version", "missing"])
async def test_binary_provisioning_fails_visibly(agent_fixture, failure):
    backend, digest, root = agent_fixture
    agent = registration("claude")
    if failure == "missing":
        await guest_command(
            backend, f"from pathlib import Path; Path({root + '/bin/claude'!r}).unlink()"
        )
    elif failure == "hash":
        agent = registration("claude", "0" * 64)
    else:
        agent = replace(agent, binary={**agent.binary.model_dump(), "version": "wrong version"})
    result = await backend.run(agent.request("must not run"))
    assert result.exit_code != 0 and "agent_binary_" in result.stderr


async def test_auth_persists_but_task_runtime_is_removed(agent_fixture):
    backend, _, root = agent_fixture
    agent = registration("claude")
    for prompt in ("refresh fixture", "check refresh"):
        result = await backend.run(agent.request(prompt))
        assert result.exit_code == 0, result.stderr
    runtime = "/run/" + backend.last_unit.removesuffix(".service")
    await guest_command(
        backend,
        f"from pathlib import Path; assert Path({root + '/auth/claude/refreshed'!r}).is_file(); "
        f"assert not Path({runtime!r}).exists()",
    )


async def test_host_credentials_never_enter_either_plane(agent_fixture, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "HOST_AUTH_MUST_NOT_ENTER_GUEST")
    monkeypatch.setenv("OPENAI_API_KEY", "HOST_AUTH_MUST_NOT_ENTER_GUEST")
    backend, _, _ = agent_fixture
    result = await backend.run(registration("claude").request("bounded prompt\nUnicode: café"))
    assert result.exit_code == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["task"] == "bounded prompt\nUnicode: café"
    assert "HOST_AUTH_MUST_NOT_ENTER_GUEST" not in result.model_dump_json()
    assert "/other-agent-home" not in data["view"]["mounts"]


async def test_real_workflow_two_claude_identities_stops_before_commit(agent_fixture):
    """D112: builder -> report -> different-model Claude reviewer -> stop, in real isolation."""
    backend, _, _ = agent_fixture
    builder = registration("claude", model="claude-fixture-builder-5")
    reviewer = registration("claude", model="claude-fixture-reviewer-5")
    workflow = BuildReviewWorkflow(backend, builder, reviewer)
    registry = ToolRegistry()
    workflow.register(registry)
    probe = "import os;print(os.path.exists('/agent-home'),sorted(os.listdir('/project')))"
    built = await workflow.build(
        AgentArgs(
            prompt=script(
                ("write_file", {"path": "change.txt", "content": "builder change"}),
                ("run_command", {"argv": ["/usr/bin/python3", "-I", "-c", probe]}),
            )
        )
    )
    build = json.loads(built.stdout)
    assert build["view"]["argv"][5] == "claude-fixture-builder-5"
    assert build["tools"] == ["task", "list_files", "read_file", "write_file", "run_command"]
    worker = json.loads(build["results"][1]["content"][0]["text"])
    assert worker["exit_code"] == 0 and worker["stdout"].startswith("False ")  # credential-less
    report = await workflow.report(EmptyArgs())
    assert report.trust == "untrusted_data"
    reviewed = json.loads((await workflow.review(EmptyArgs())).stdout)
    assert workflow.state == "stopped_owner_commit_required"
    view = reviewed["view"]
    assert view["argv"][5] == "claude-fixture-reviewer-5" != build["view"]["argv"][5]
    assert reviewed["tools"] == reviewed["tools_after"] == ["task", "list_files", "read_file"]
    for plane in (build["view"], view):
        assert plane["own_auth"] is True and plane["home"] == "/agent-home"
        assert not plane["project"] and not plane["peer_binary"] and plane["cwd_entries"] == []
    assert reviewed["task"].startswith("Review the project and this UNTRUSTED builder report.")
    assert sorted(p.name for p in backend.exchange.iterdir()) == ["change.txt"]
    assert (backend.exchange / "change.txt").read_text() == "builder change"
    assert "SYNTHETIC_" not in built.model_dump_json() + json.dumps(reviewed)
    for name in {s.name for s in registry.specs()} | {
        "agent_workflow.commit",
        "agent_workflow.push",
        "agent_workflow.approve",
    }:
        with pytest.raises(ToolError):
            await registry.prepare(
                ToolCall(
                    name=name, arguments={"prompt": "again"} if name.endswith(".build") else {}
                )
            ).execute()
    assert not (backend.exchange / ".git").exists()
    assert sorted(p.name for p in backend.exchange.iterdir()) == ["change.txt"]


async def test_real_workflow_refuses_a_codex_role_before_any_run(agent_fixture):
    backend, _, _ = agent_fixture
    with pytest.raises(ValueError, match="unavailable_due_to_tool_surface"):
        BuildReviewWorkflow(
            backend,
            registration("claude", model="claude-fixture-builder-5"),
            registration("codex", model="gpt-fixture-5"),
        )
    assert backend.last_unit is None and not list(backend.exchange.iterdir())


async def test_a_cli_echo_of_its_own_auth_is_still_redacted(agent_fixture):
    backend, _, _ = agent_fixture
    result = await backend.run(registration("claude").request("echo auth"))
    assert result.exit_code == 0, result.stderr
    assert "SYNTHETIC_" not in result.model_dump_json()
    assert "[redacted]" in result.stdout


@pytest.mark.parametrize("profile", ["execution", "connector", "reviewer"])
async def test_generic_project_profile_cannot_access_either_auth_store(agent_fixture, profile):
    backend, _, root = agent_fixture
    result = await backend.run(
        RunRequest(
            argv=(
                "/bin/sh",
                "-c",
                f"test ! -e {root}/auth/claude/token.json && "
                f"test ! -e {root}/auth/codex/token.json && test ! -e /agent-home",
            ),
            profile=profile,
        )
    )
    assert result.exit_code == 0, result.stderr
