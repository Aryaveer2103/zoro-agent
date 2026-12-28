"""D127 L1c: the Linux Bubblewrap controller, its readiness refusals and the Windows bytes it
must not change. The real negative controls are tests/test_isolation_real.py (both platforms)."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

from zoro.isolation import backend, guest
from zoro.isolation.backend import BwrapIsolation, WslIsolation, isolation_class
from zoro.isolation.models import Limits, RunRequest
from zoro.tools.base import ToolCall, ToolError

LINUX = sys.platform.startswith("linux")
linux_only = pytest.mark.skipif(not LINUX, reason="Linux controller")

WINDOWS_COMMAND_TAIL = [
    "/usr/bin/env",
    "-i",
    "PATH=/usr/bin:/bin",
    "/usr/bin/systemd-run",
    "--quiet",
    "--wait",
    "--pipe",
    "--collect",
    "--service-type=exec",
    "--unit=zoro-p8-" + "a" * 32 + ".service",
    "-p",
    "RuntimeDirectory=zoro-p8-" + "a" * 32,
    "-p",
    "MemoryMax=536870912",
    "-p",
    "MemorySwapMax=0",
    "-p",
    "MemoryAccounting=yes",
    "-p",
    "OOMPolicy=kill",
    "-p",
    "CPUQuota=100%",
    "-p",
    "TasksMax=64",
    "-p",
    "RuntimeMaxSec=60",
    "-p",
    "TimeoutStopSec=2",
    "-p",
    "KillMode=control-group",
    "-p",
    "SendSIGKILL=yes",
    "-p",
    "LimitCORE=0",
    "-p",
    "NoNewPrivileges=yes",
    "-p",
    "RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
    "-p",
    "SystemCallArchitectures=native",
    "-p",
    "LimitFSIZE=16777216",
    "/usr/bin/env",
    "-i",
    "PATH=/usr/bin:/bin",
    "/usr/bin/python3",
    "-I",
    "-c",
]
UNIT = "zoro-p8-" + "a" * 32 + ".service"
LIMITS = Limits(memory_mb=512, cpu_percent=100, tasks=64, seconds=60)
SOURCES = {"launcher.py": b"guest", "mcp_client.py": b"client"}


def ready() -> None:
    return None


def test_isolation_class_follows_the_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert isolation_class() is WslIsolation
    monkeypatch.setattr(sys, "platform", "linux")
    assert isolation_class() is BwrapIsolation


def test_windows_launch_bytes_are_unchanged(monkeypatch):
    """The extracted hooks return exactly what WslIsolation.run used inline before D127."""
    import hashlib

    monkeypatch.setattr(sys, "platform", "win32")
    wsl = object.__new__(WslIsolation)
    wsl.distro = "Ubuntu"
    prefix = wsl._prefix()
    assert prefix[1:] == ["--distribution", "Ubuntu", "--user", "root", "--exec"]
    command = wsl._command(prefix, UNIT, LIMITS, SOURCES)
    hashes = [hashlib.sha256(data).hexdigest() for data in SOURCES.values()]
    assert command == [*prefix, *WINDOWS_COMMAND_TAIL, backend.BOOTSTRAP, *hashes]
    assert wsl._spawn_options() == {}
    assert wsl._systemctl("stop", UNIT) == [*prefix, "/usr/bin/systemctl", "stop", UNIT]
    assert wsl._launch_failed == "WSL2 isolation unavailable"
    assert "st_uid != 0" in backend.BOOTSTRAP and "/run/user" not in backend.BOOTSTRAP


def test_the_wsl_backend_refuses_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(ToolError) as caught:
        WslIsolation._prefix(object.__new__(WslIsolation))
    assert caught.value.code == "isolation_unavailable"
    assert "Windows only" in str(caught.value)


@linux_only
def test_linux_command_is_a_private_user_unit_with_the_same_limits(tmp_path):
    controller = BwrapIsolation(tmp_path, readiness=ready)
    command = controller._command([], UNIT, LIMITS, SOURCES)
    assert command[:2] == ["/usr/bin/systemd-run", "--user"]
    assert "/usr/bin/env" not in command[: command.index("/usr/bin/systemd-run")]
    windows = WINDOWS_COMMAND_TAIL[WINDOWS_COMMAND_TAIL.index("--quiet") :]
    for prop in [item for item in windows if "=" in item and item != "PATH=/usr/bin:/bin"]:
        assert prop in command, prop
    at = command.index("RuntimeDirectory=zoro-p8-" + "a" * 32)
    assert command[at + 1 : at + 3] == ["-p", "RuntimeDirectoryMode=0700"]
    assert command[command.index("-c") + 1] == backend.LINUX_BOOTSTRAP
    assert "/run/user/[0-9]+/zoro-p8-" in backend.LINUX_BOOTSTRAP
    assert backend.LINUX_BOOTSTRAP.count("os.getuid()") == 2
    env = controller._spawn_options()["env"]
    assert set(env) <= {"PATH", "LANG", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"}
    paths = controller._envelope_paths(UNIT)
    assert paths["host"] == "linux" and paths["exchange"] == str(tmp_path)
    assert paths["runtime"] == f"/run/user/{os.getuid()}/zoro-p8-" + "a" * 32
    assert controller._systemctl("stop", UNIT) == ["/usr/bin/systemctl", "--user", "stop", UNIT]


@linux_only
async def test_unready_host_refuses_without_launching(tmp_path, monkeypatch):
    """Twin of the Windows missing-WSL control: no prerequisite, no process, typed refusal."""
    launched = []

    async def spy(*args, **kwargs):
        launched.append(args)
        raise AssertionError("nothing may launch")

    controller = BwrapIsolation(tmp_path, readiness=lambda: "Bubblewrap cannot create namespaces")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)
    with pytest.raises(ToolError) as caught:
        await controller.run(RunRequest(argv=("/bin/echo", "MUST_NOT_EXECUTE")))
    assert caught.value.code == "isolation_unavailable"
    assert "Bubblewrap cannot create namespaces" in str(caught.value)
    assert launched == []
    assert sorted(p.name for p in tmp_path.iterdir()) == []


@linux_only
@pytest.mark.parametrize("missing", ["tool", "runtime", "controllers", "namespaces"])
def test_readiness_names_each_missing_prerequisite(monkeypatch, missing):
    import subprocess

    if missing == "tool":
        monkeypatch.setattr(backend, "_root_owned_tool", lambda path: "bwrap" not in path)
    elif missing == "runtime":
        monkeypatch.setenv("XDG_RUNTIME_DIR", "/tmp")
    elif missing == "controllers":
        monkeypatch.setattr(Path, "read_text", lambda self, *a, **k: "cpu pids")
    else:
        real = subprocess.run

        def no_userns(argv, **kwargs):
            if argv[0] == "/usr/bin/bwrap":
                return subprocess.CompletedProcess(argv, 1, b"", b"No permissions")
            return real(argv, **kwargs)

        monkeypatch.setattr(subprocess, "run", no_userns)
    reason = backend.linux_readiness()
    assert reason is not None
    expected = {
        "tool": "bwrap",
        "runtime": "XDG_RUNTIME_DIR",
        "controllers": "delegated",
        "namespaces": "user namespaces",
    }[missing]
    assert expected in reason


@linux_only
def test_this_host_is_ready():
    assert backend.linux_readiness() is None


@linux_only
async def test_agent_and_browser_profiles_refuse_typed_on_linux(tmp_path):
    """Twin of the agent-plane controls: coding agents and the knight browser are Windows-only.
    Both the controller and the guest refuse; nothing launches."""
    controller = BwrapIsolation(tmp_path, readiness=ready)
    for request in (
        RunRequest(argv=("/opt/zoro-agents/claude",), profile="agent", agent_provider="claude"),
        RunRequest(argv=("/bin/true",), profile="reviewer", agent_provider="claude"),
    ):
        with pytest.raises(ToolError) as caught:
            await controller.run(request)
        assert caught.value.code == "agent_profile_blocked"
    base = {"host": "linux", "exchange": str(tmp_path), "cwd": "."}
    with pytest.raises(guest.AgentReadinessError):
        guest.launch({**base, "profile": "agent", "agent_provider": "claude"})
    with pytest.raises(ValueError):
        guest.launch({**base, "profile": "browser"})


@linux_only
def test_knight_browser_refuses_typed_on_linux():
    from types import SimpleNamespace

    from zoro.knights import session as knights

    refused = knights.knight_browser_refusal()
    assert refused is not None and refused.code == "platform_unavailable"
    assert "isolated browser" in str(refused)
    config = SimpleNamespace(browser=object(), exchange="/tmp", distro="Ubuntu")
    assert knights.tool_names(SimpleNamespace(phase8=config), browser=True) == knights.KNIGHT_TOOLS
    problem = asyncio.run(knights.browser_problem(SimpleNamespace(phase8=config)))
    assert problem == "platform_unavailable"


@linux_only
@pytest.mark.parametrize("kind", ["symlink", "hardlink", "git"])
def test_symlink_or_hardlink_in_exchange_is_rejected(tmp_path, kind):
    """Twin of the junction exchange control."""
    exchange, outside = tmp_path / "exchange", tmp_path / "outside"
    exchange.mkdir()
    outside.mkdir()
    (outside / "f").write_text("x")
    if kind == "symlink":
        (exchange / "alias").symlink_to(outside)
    elif kind == "hardlink":
        os.link(outside / "f", exchange / "f")
    else:
        (exchange / ".git").mkdir()
    with pytest.raises(ToolError) as caught:
        BwrapIsolation(exchange, readiness=ready)
    assert caught.value.code == "isolation_scope_blocked"


@linux_only
def test_guest_also_blocks_a_git_program_that_a_link_leads_to(tmp_path, monkeypatch):
    """Debian: /usr/bin/git-clang-format-16 -> /usr/lib/llvm-16/bin/git-clang-format."""
    program = "/usr/lib/llvm-16/bin/git-clang-format"
    (tmp_path / "request.json").write_text('{"host": "linux"}')
    real, is_file = os.path.realpath, Path.is_file
    monkeypatch.setattr(
        guest.os.path, "realpath", lambda p: program if Path(p).is_symlink() else real(p)
    )
    monkeypatch.setattr(Path, "is_file", lambda self: str(self) == program or is_file(self))
    argv = guest.sandbox(tmp_path)
    assert argv[argv.index(program) - 2 : argv.index(program)] == ["--ro-bind", "/usr/bin/false"]
    assert argv.count(program) == 1


@linux_only
@pytest.mark.parametrize(
    ("target", "refused"),
    [
        ("/usr/bin/elsewhere", True),
        ("/usr/share/elsewhere", True),
        ("/opt/elsewhere", False),  # Not in the sandbox: the link points to nothing there.
        ("/usr/local/elsewhere", False),  # An empty folder in the sandbox.
    ],
)
def test_guest_refuses_a_git_symlink_it_cannot_block(tmp_path, monkeypatch, target, refused):
    """Bubblewrap cannot bind over a symlink; a git* link is allowed only if it resolves to a
    blocked git program or to nothing the sandbox can see. Any other one refuses the launch."""
    links = [p for p in Path("/usr/bin").glob("git*") if p.is_symlink()]
    if not links:
        pytest.fail("this check needs a git* symlink in /usr/bin (Arch ships git-receive-pack)")
    (tmp_path / "request.json").write_text('{"host": "linux"}')
    argv = guest.sandbox(tmp_path)  # The real host: every link resolves to a blocked program.
    assert "/usr/bin/git" in argv
    real = os.path.realpath
    monkeypatch.setattr(
        guest.os.path, "realpath", lambda p: target if Path(p).is_symlink() else real(p)
    )
    if not refused:
        guest.sandbox(tmp_path)
        return
    with pytest.raises(ValueError, match="Unblockable"):
        guest.sandbox(tmp_path)


@linux_only
@pytest.mark.parametrize(
    ("value", "ok"),
    [("/home/me/zoro-exchange", True), ("relative/x", False), ("/", False), ("/a/../b", False)],
)
def test_phase8_exchange_is_a_local_linux_directory(value, ok):
    from pydantic import ValidationError

    from zoro.execution.config import Phase8Config

    if ok:
        assert Phase8Config(exchange=value).exchange == value
    else:
        with pytest.raises(ValidationError):
            Phase8Config(exchange=value)


@linux_only
async def test_session_attaches_linux_isolation(tmp_path):
    """--phase8-config on Linux registers the isolated terminal over BwrapIsolation."""
    import json

    from zoro.execution.config import attach_phase8, load_config
    from zoro.tools.registry import ToolRegistry

    exchange = tmp_path / "exchange"
    exchange.mkdir()
    config_path = tmp_path / "phase8.json"
    config_path.write_text(json.dumps({"exchange": str(exchange)}))
    config = load_config(config_path)
    registry = ToolRegistry()
    resources = await attach_phase8(registry, config)
    try:
        assert {"execution.shell", "execution.python"} <= {spec.name for spec in registry.specs()}
        action = registry.prepare(
            ToolCall(name="execution.shell", arguments={"command": "echo hello; id -u"})
        )
        result = await action.execute()
        assert result.stdout.split() == ["hello", "65534"]
    finally:
        await resources.close()
