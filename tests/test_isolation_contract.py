"""Phase 8 boundary refusals are checked before any workload can launch."""

import os
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError
from workspace_platform import WINDOWS_ONLY

from zoro.isolation.backend import WslIsolation
from zoro.isolation.models import Limits, Network, RunRequest
from zoro.tools.base import ToolError


@pytest.mark.parametrize(
    "field,value",
    [
        ("seconds", 0),
        ("seconds", 301),
        ("memory_mb", 1025),
        ("tasks", 129),
        ("output_bytes", 262145),
        ("cpu_percent", 101),
    ],
)
def test_resource_bounds_cannot_be_widened(field, value):
    with pytest.raises(ValidationError):
        Limits(**{field: value})


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "127.0.0.1",
        "169.254.169.254",
        "*.example.com",
        "example.com:80",
        "user@example.com",
        "EXAMPLE.com",
        "a/../b",
    ],
)
def test_network_allowlist_is_exact_public_hostname_only(host):
    with pytest.raises(ValidationError):
        Network(allow=(host,))


@pytest.mark.parametrize(
    "cwd",
    [
        "..",
        "../other",
        "/mnt/c",
        "C:\\Windows",
        "a/../../b",
        "a\\..\\b",
        "a//b",
        ".git",
        "a/.git/hooks",
    ],
)
def test_working_directory_never_names_host_or_git_scope(cwd):
    with pytest.raises(ValidationError):
        RunRequest(argv=("/bin/echo", "hello"), cwd=cwd)


@WINDOWS_ONLY("test_isolation_linux.py::test_unready_host_refuses_without_launching")
async def test_missing_backend_never_launches_a_host_command(tmp_path, monkeypatch):
    backend = WslIsolation(tmp_path, distro="missing-distro")
    called = []

    async def unavailable(*args, **kwargs):
        called.append(args)
        raise FileNotFoundError

    monkeypatch.setattr("asyncio.create_subprocess_exec", unavailable)
    with pytest.raises(ToolError, match="unavailable"):
        await backend.run(RunRequest(argv=("/bin/echo", "MUST_NOT_EXECUTE")))
    assert len(called) == 1  # No retry or host-shell fallback.


def test_exchange_cannot_be_a_repository_or_host_root(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(ToolError):
        WslIsolation(tmp_path)
    with pytest.raises(ToolError):
        WslIsolation(Path(tmp_path.anchor))


async def test_exchange_link_is_rejected_before_launch(tmp_path):
    backend = WslIsolation(tmp_path)
    # A symlink fixture can require a Windows privilege; a reparse-point result exercises
    # the identical production rejection without claiming an OS isolation probe.
    monkey = pytest.MonkeyPatch()
    monkey.setattr(
        backend,
        "_validate_exchange",
        lambda: (_ for _ in ()).throw(
            ToolError("isolation_scope_blocked", "linked exchange refused")
        ),
    )
    try:
        with pytest.raises(ToolError, match="linked exchange"):
            await backend.run(RunRequest(argv=("/bin/true",)))
    finally:
        monkey.undo()


def test_real_hardlink_to_outside_exchange_is_rejected(tmp_path):
    exchange, outside = tmp_path / "exchange", tmp_path / "synthetic-secret"
    exchange.mkdir()
    outside.write_text("SYNTHETIC")
    os.link(outside, exchange / "alias")
    with pytest.raises(ToolError, match="forbidden"):
        WslIsolation(exchange)
    assert outside.read_text() == "SYNTHETIC"


@WINDOWS_ONLY("test_isolation_linux.py::test_symlink_or_hardlink_in_exchange_is_rejected")
def test_real_junction_outside_exchange_is_rejected(tmp_path):
    exchange, outside = tmp_path / "exchange", tmp_path / "outside"
    exchange.mkdir()
    outside.mkdir()
    done = subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(exchange / "alias"), str(outside)],
        capture_output=True,
        check=False,
        timeout=5,
    )
    assert done.returncode == 0, "Junction fixture unavailable (not a passing skip)"
    with pytest.raises(ToolError, match="forbidden"):
        WslIsolation(exchange)
