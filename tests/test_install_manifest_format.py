"""10.1 installer metadata only. No install, download, login or real profile change."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell installer")


@pytest.mark.parametrize("marker", [2, "1", True, -1])
def test_uninstall_refuses_unknown_manifest_before_deleting_anything(tmp_path, marker):
    root = tmp_path / "fake-install"
    root.mkdir()
    manifest = root / "install.json"
    original = json.dumps(
        {"version": "0.1.0", "_format_version": marker, "shortcuts": [], "registry_key": ""}
    ).encode()
    manifest.write_bytes(original)
    done = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "installer/uninstall.ps1"),
            "-InstallRoot",
            str(root),
            "-Quiet",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode != 0 and "format" in done.stderr.lower(), done.stderr
    assert manifest.read_bytes() == original
