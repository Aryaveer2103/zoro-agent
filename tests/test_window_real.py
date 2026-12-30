"""D165: the real WebKitGTK window with the real page in a private headless desktop: the bundled
font loads, the bar is small, and the window grows back. Never the person's own desktop."""

import json
import sys
from pathlib import Path

import private_desktop
import pytest

pytestmark = [
    pytest.mark.linux_desktop,
    pytest.mark.skipif(
        sys.platform != "linux" or bool(private_desktop.MISSING),
        reason="needs sway, dbus-run-session and wtype",
    ),
]


def test_the_real_window_shows_the_page_shrinks_to_the_bar_and_grows_back(tmp_path):
    child = Path(__file__).with_name("linux_window_child.py")
    done = private_desktop.run(tmp_path, [sys.executable, str(child), str(tmp_path)], floating=True)
    lines = [line for line in done.stdout.splitlines() if line.startswith("REPORT ")]
    assert lines, done.stderr[-3000:]
    report = json.loads(lines[-1].removeprefix("REPORT "))
    assert "error" not in report, report
    full, quick, back = report["full"], report["quick"], report["back"]
    # pywebview kept a window that was created hidden invisible for ever; the page looked fine.
    assert full["on_screen"] and quick["on_screen"] and back["on_screen"] and report["hidden"]
    assert full["font"] and full["message"] and full["conversation"] and not full["side"]
    assert full["mark"] == "idle" and full["state"] == "Ready" and not full["wide"]
    assert quick["message"] and not quick["conversation"] and not quick["wide"]
    assert quick["size"][1] < 260
    assert back["conversation"] and back["size"] == full["size"]
