"""The doctor in a real private Hyprland with a real Chromium window (D199)."""

import json
import os
import sys
from pathlib import Path

import private_desktop
import pytest

ROOT = Path(__file__).parents[1]
pytestmark = [
    pytest.mark.linux_desktop,
    pytest.mark.skipif(sys.platform != "linux", reason="Linux desktops"),
]


def test_the_doctor_names_a_window_that_hides_its_controls_and_its_fix_works(tmp_path):
    if private_desktop.MISSING or private_desktop.hyprland_missing():
        pytest.skip("needs Hyprland, sway, grim, dbus-run-session and wtype")
    browsers = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(
        Path.home() / ".cache/ms-playwright"
    )
    if not any(Path(browsers).glob("chromium-*")):
        pytest.skip("needs Playwright's Chromium")
    paths = os.pathsep.join(str(ROOT / name) for name in ("src", "tests"))
    command = [sys.executable, str(ROOT / "tests/linux_doctor_child.py"), str(tmp_path)]
    done = private_desktop.run(
        tmp_path,
        command,
        timeout=90,
        hyprland=True,
        extra={"PYTHONPATH": paths, "PLAYWRIGHT_BROWSERS_PATH": browsers},
    )
    assert done.returncode == 0, done.stderr[-3000:]
    report = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    plain, opened = "\n".join(report["plain"]), "\n".join(report["open"])
    assert "hides its controls" in plain and "--force-renderer-accessibility" in plain, plain
    assert "toolkit-accessibility true" in plain and "data:text" not in plain, plain
    assert opened == "OK  Desktop: 1 open windows can be read", opened
