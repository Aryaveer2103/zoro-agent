"""Independent-review regressions; no real provider or account credentials."""

import asyncio
import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_connectors import FakeIsolation

from zoro.connectors.tools import LocalConnector, register_local
from zoro.execution.config import load_config
from zoro.isolation.backend import WslIsolation, isolation_class
from zoro.isolation.models import Network, RunRequest
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry


async def read_egress_probe(tmp_path, monkeypatch, sabotage=False):
    from zoro.connectors import tools

    inherited = Network(allow=("api.anthropic.com",))
    if sabotage:
        monkeypatch.setattr(tools, "Network", lambda: inherited)
    code = """
import os,pathlib,socket,json,sys
for line in sys.stdin:
    message=json.loads(line)
    if message['method']=='initialize':
        result={'protocolVersion':'2025-06-18'}
    elif message['method']=='tools/call':
        exposed=(pathlib.Path('/run/egress.sock').exists() or
                 any('proxy' in k.lower() for k in os.environ))
        for host in ('1.1.1.1','169.254.169.254','127.0.0.1'):
            s=socket.socket();s.settimeout(.1)
            try: s.connect((host,443));exposed=True
            except OSError: pass
            finally: s.close()
        result={'content':[{'type':'text','text':'EGRESS_EXPOSED' if exposed else 'ZERO_EGRESS'}]}
    else: continue
    print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result}),flush=True)
"""
    registry = ToolRegistry()
    register_local(
        registry,
        isolation_class()(tmp_path),
        LocalConnector(
            "connector.egress_probe",
            ("/usr/bin/python3", "-I", "-c", code),
            "lookup",
            ActionRisk.READ,
        ),
        network=inherited,
    )
    result = await registry.prepare(ToolCall(name="connector.egress_probe")).execute()
    return "EGRESS_EXPOSED" in result.content


async def test_real_read_connector_has_zero_egress_with_global_provider_allowlist(
    tmp_path, monkeypatch
):
    assert not await read_egress_probe(tmp_path, monkeypatch)


async def test_networked_non_read_connector_waits_for_approval():
    from test_g8_gate import Script, action

    from zoro.agent.runtime import AgentRuntime
    from zoro.agent.state import AgentState, Status

    registry, isolation = ToolRegistry(), FakeIsolation()
    register_local(
        registry,
        isolation,
        LocalConnector(
            "connector.networked",
            ("/bin/true",),
            "lookup",
            ActionRisk.EXTERNAL_WRITE,
        ),
        network=Network(allow=("api.anthropic.com",)),
    )
    state = AgentState(goal="perform a networked connector request")
    await AgentRuntime(Script(action("connector.networked")), registry).run(state)
    assert state.status == Status.WAITING_APPROVAL
    assert not isolation.calls


async def test_agent_profile_cannot_run_arbitrary_project_or_system_code(tmp_path):
    with pytest.raises(ToolError, match="agent|Agent"):
        await isolation_class()(tmp_path).run(
            RunRequest(
                argv=("/usr/bin/python3", "-c", 'print("unscoped")'),
                profile="agent",
            )
        )


async def git_guest_probe(tmp_path, monkeypatch, sabotage=False):
    (tmp_path / "sub" / ".GIT").mkdir(parents=True)
    (tmp_path / "sub" / ".GIT" / "config").write_text("synthetic Git metadata")
    backend = isolation_class().__new__(isolation_class())
    # Keep host admission out of this detector: this pair tests the guest's own guard.
    monkeypatch.setattr(WslIsolation, "_validate_exchange", lambda self: None)
    backend.__init__(tmp_path)
    if sabotage:
        original = backend._runtime_sources

        def changed():
            sources = original()
            sources["launcher.py"] = sources["launcher.py"].replace(b".casefold()", b"")
            return sources

        monkeypatch.setattr(backend, "_runtime_sources", changed)
    result = await backend.run(RunRequest(argv=("/bin/echo", "GIT_METADATA_ACCEPTED")))
    return "GIT_METADATA_ACCEPTED" in result.stdout


async def test_guest_independently_refuses_nested_uppercase_git(tmp_path, monkeypatch):
    assert not await git_guest_probe(tmp_path, monkeypatch)


async def test_runtime_launcher_is_root_owned_and_not_drvfs_executed(tmp_path):
    result = await isolation_class()(tmp_path).run(
        RunRequest(
            argv=(
                "/usr/bin/python3",
                "-I",
                "-c",
                "import pathlib,os; p=pathlib.Path('/run/launcher.py'); "
                "print(p.stat().st_uid,oct(p.stat().st_mode & 0o777)); "
                "print(pathlib.Path('/proc/self/mountinfo').read_text())",
            )
        )
    )
    assert result.exit_code == 0, result.stderr
    # Outer root maps to 65534 inside this user namespace; mode/mount prove provenance.
    assert result.stdout.startswith("65534 0o500\n")
    launcher_mount = next(
        line for line in result.stdout.splitlines() if " /run/launcher.py " in line
    )
    assert " - tmpfs " in launcher_mount


async def test_next_launch_implementation_cannot_be_modified_from_workload(tmp_path):
    backend = isolation_class()(tmp_path)
    original = backend._launcher().read_bytes()
    result = await backend.run(
        RunRequest(
            argv=(
                "/bin/sh",
                "-c",
                "printf malicious > /run/launcher.py; printf malicious > /run/mcp_client.py",
            )
        )
    )
    assert result.exit_code != 0
    assert backend._launcher().read_bytes() == original
    result = await backend.run(RunRequest(argv=("/bin/echo", "NEXT_LAUNCH_INTACT")))
    assert result.exit_code == 0 and result.stdout.strip() == "NEXT_LAUNCH_INTACT"


async def test_runtime_hash_mismatch_refuses_before_guest_executes(tmp_path, monkeypatch):
    original = asyncio.create_subprocess_exec

    async def corrupt_hash(*argv, **kwargs):
        command = list(argv)
        if "/usr/bin/systemd-run" in command:
            assert len(command[-1]) == 64
            command[-1] = "0" * 64
        return await original(*command, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", corrupt_hash)
    result = await isolation_class()(tmp_path).run(
        RunRequest(argv=("/bin/echo", "MUST_NOT_EXECUTE"))
    )
    assert result.exit_code != 0 and "isolation_runtime_hash_refused" in result.stderr
    assert "MUST_NOT_EXECUTE" not in result.stdout


async def test_read_registration_cannot_inherit_any_provider_network():
    registry, isolation = ToolRegistry(), FakeIsolation()
    register_local(
        registry,
        isolation,
        LocalConnector("connector.review_read", ("/bin/true",), "lookup", ActionRisk.READ),
        network=Network(allow=("api.anthropic.com",)),
    )
    await registry.prepare(ToolCall(name="connector.review_read")).execute()
    assert isolation.calls[0].network == Network()


@pytest.mark.parametrize("relative", ["src/zoro/isolation", "src", ".venv"])
@pytest.mark.parametrize("layer", ["admission", "config"])
def test_trusted_runtime_overlap_refused_at_admission_and_config(tmp_path, relative, layer):
    exchange = Path(__file__).parents[1] / relative
    if layer == "admission":
        with pytest.raises(ToolError, match="[Tt]rusted"):
            isolation_class()(exchange)
        return
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"exchange": str(exchange)}))
    with pytest.raises((ValueError, ToolError), match="[Tt]rusted"):
        load_config(config)


def test_canonical_windows_overlap_handles_case_and_dot_segments(tmp_path):
    from zoro.isolation.paths import refuse_trusted_overlap

    trusted = tmp_path / "Trusted" / "Runtime"
    with pytest.raises(ToolError, match="Trusted"):
        refuse_trusted_overlap(
            tmp_path / "trusted" / "RUNTIME" / ".." / "runtime" / "project", trusted
        )


def test_zoro_data_override_is_trusted(tmp_path, monkeypatch):
    monkeypatch.setenv("ZORO_AUTONOMY_DIR", str(tmp_path / "private-data"))
    with pytest.raises(ToolError, match="Trusted"):
        isolation_class()(tmp_path)


def test_default_artifact_data_root_is_not_an_exchange(tmp_path):
    from zoro.isolation.paths import refuse_trusted_overlap

    with pytest.raises(ToolError, match="Trusted"):
        refuse_trusted_overlap(Path.cwd() / "artifacts" / "phase8-exchange")


def test_exchange_containing_a_trusted_runtime_is_refused(tmp_path, monkeypatch):
    runtime = tmp_path / "launcher"
    runtime.mkdir()
    monkeypatch.setattr(sys, "prefix", str(runtime))
    with pytest.raises(ToolError, match="[Tt]rusted"):
        isolation_class()(tmp_path)


@pytest.mark.parametrize("name", [".GIT", ".Git", "sub/.GIT/config"])
def test_git_names_casefold_on_admission(tmp_path, name):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch()
    with pytest.raises(ToolError, match="forbidden"):
        isolation_class()(tmp_path)


@pytest.mark.parametrize("cwd", [".GIT", "sub/.Git/config"])
def test_git_cwd_casefold(cwd):
    with pytest.raises(ValidationError):
        RunRequest(argv=("/bin/true",), cwd=cwd)
