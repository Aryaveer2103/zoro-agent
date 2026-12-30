"""The new hands in a real private Hyprland (D192-D195): only what each app wrote down counts."""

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


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    if private_desktop.MISSING or private_desktop.hyprland_missing():
        pytest.skip("needs Hyprland, sway, grim, dbus-run-session and wtype")
    folder = tmp_path_factory.mktemp("hands")
    paths = os.pathsep.join(str(ROOT / name) for name in ("src", "scripts", "tests"))
    command = [sys.executable, str(ROOT / "tests/linux_hands_child.py"), str(folder)]
    done = private_desktop.run(
        folder, command, timeout=150, hyprland=True, extra={"PYTHONPATH": paths}
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads((folder / "report.json").read_text(encoding="utf-8"))


FORM = {"first": "Ada", "last": "Keller", "city": "Bremen", "newsletter": True, "terms": True}


@pytest.mark.parametrize(
    "task, key, value",
    [
        ("context", "archived", ["May report"]),
        ("menus", "turned", ["Turn right"]),
        ("double", "opened", ["Emma"]),
        ("drag", "done", ["Write tests"]),
        ("slider", "applied", 70),
        ("table", "booked", [["19:30", 4]]),
        ("log", "loaded", 240),
        ("form", "registered", [FORM]),
        ("canvas", "pressed", ["Start"]),
        ("hidden-form", "registered", [FORM]),
        ("hidden-keys", "ran", ["status all"]),
    ],
)
def test_each_new_hand_really_reaches_the_app(report, task, key, value):
    assert report[task]["app"].get(key) == value, report[task]


def test_a_click_in_a_drawing_says_what_the_eyes_saw(report):
    note = report["canvas"]["result"][-1]["note"]
    assert "changed" in note or "looks different" in note, report["canvas"]["result"]


@pytest.mark.parametrize("task", ["hidden-form", "hidden-keys", "hidden-look"])
def test_work_in_the_background_changes_no_focus_workspace_or_pointer(report, task):
    row = report[task]
    assert (row["events"], row["pointers"], row["letter"]) == ([], 1, True), row
    assert "error" not in row["result"]


def test_a_marked_button_is_pressed_by_the_person_and_the_mark_goes_away(report):
    shown = report["show"]["result"]
    assert (shown["person_acted"], shown["early"], shown["outline"]) == (True, False, [1, 0])
    assert "Cancelled" in [e["name"] for e in shown["now"]["changed"]]


def test_a_scrolled_gtk_list_is_read_to_its_last_row(report):
    assert "240 Backup verified" in report["log"]["result"]["names"]


def test_a_really_locked_screen_stops_everything(report):
    assert '"locked": true' in report["locked"]["said"]
    assert report["locked"]["result"]["error"] == "desktop_locked"
    assert report["unlocked"].get("done")
