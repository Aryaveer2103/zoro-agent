"""D231: the widget on a real (private) desktop, used with a mouse and a keyboard."""

import json
import subprocess
import sys
from pathlib import Path

import private_desktop
import pytest

from zoro.shell.pet import looking, tracked
from zoro.shell.pet_panel import possible

pytestmark = [
    pytest.mark.linux_desktop,
    pytest.mark.skipif(bool(private_desktop.MISSING), reason=f"needs {private_desktop.MISSING}"),
]


@pytest.mark.parametrize("hyprland", [False, True])
def test_a_person_can_click_it_talk_type_and_move_it(tmp_path, hyprland):
    if not possible():
        pytest.skip("needs GTK 4")
    if hyprland and (why := private_desktop.hyprland_missing()):
        pytest.skip(why)
    child = Path(__file__).with_name("linux_pet_child.py")
    command = [sys.executable, str(child), str(tmp_path)]
    done = private_desktop.run(tmp_path, command, timeout=45, hyprland=hyprland)
    assert done.returncode == 0, done.stderr[-2000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    if not seen["started"]:
        pytest.skip("the desktop has no layer shell")
    assert [m["do"] for m in seen["click"]] == ["here", "talk"]
    assert seen["unsure"] == []
    assert seen["typed"] == [
        {"do": "go", "text": "Finish this presentation with a summary", "away": False}
    ]
    assert seen["sure"] == [{"do": "go", "text": "Make the titles bold", "away": False}]
    assert [m["do"] for m in seen["waiting"]] == ["open"]
    (moved,) = seen["dragged"]
    assert abs(moved["right"] - 328) < 12 and abs(moved["bottom"] - 228) < 12
    (moved,) = seen["busy"]
    assert abs(moved["right"] - 308) < 12 and abs(moved["bottom"] - 228) < 12
    assert [m["do"] for m in seen["again"]] == ["here", "talk"]
    assert seen["closed"] == []
    assert [m["do"] for m in seen["opened"]] == ["here", "talk"]
    assert seen["ended"]


@pytest.mark.parametrize("hyprland", [False, True])
def test_a_job_is_done_while_the_person_is_away_but_sending_waits(tmp_path, hyprland):
    """The real Zoro from the click on: only the model is made up."""
    if not possible():
        pytest.skip("needs GTK 4")
    if hyprland and (why := private_desktop.hyprland_missing()):
        pytest.skip(why)
    child = Path(__file__).with_name("linux_widget_flow_child.py")
    size = [1280, 720] if hyprland else [1280, 800]
    done = private_desktop.run(
        tmp_path,
        [sys.executable, str(child), str(tmp_path), json.dumps(size), "[144, 259]"],
        timeout=58,
        floating=True,
        hyprland=hyprland,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["title"] and seen["app"] == seen["after"] == ["title Two weeks in Kerala", ""]


@pytest.mark.parametrize(
    ("told", "last", "before", "old"),
    [
        ((40, 30), (1206, 730), None, True),  # Measured in the small window.
        ((1100, 640), (1200, 720), None, False),  # Already in the big one.
        ((1100, 640), (2260, 1300), True, False),  # Once taken wrongly: it comes right by itself.
        ((-500, -300), (680, 390), None, True),
        ((60, 40), (30, 30), False, False),  # Small corner: both could be, so it stays as it was.
    ],
)
def test_a_place_is_read_in_the_window_it_was_measured_in(told, last, before, old):
    corner = (20, 10) if before is False else (1160, 680)
    assert tracked(told, corner, last, (1280, 800), before) is old


def test_the_eyes_stay_in_the_face():
    assert looking(46, 46) == (0, 0)
    assert looking(-2000, 3000) == (-3.5, 3.0)


def test_the_widget_gets_no_keys_of_zoro(monkeypatch):
    from zoro.shell import pet_panel

    started = {}

    class Fake:
        stdin = stdout = None

        def __init__(self, command, **options):
            started.update(options, command=command)

    monkeypatch.setenv("GROQ_API_KEY", "not-for-the-widget")
    monkeypatch.setattr(pet_panel.PetProcess, "_read", lambda self: None)
    monkeypatch.setattr(subprocess, "Popen", Fake)
    pet_panel.PetProcess(lambda message: None)
    assert "not-for-the-widget" not in str(started) and "HOME" in started["env"]
    assert started["command"][1:] == ["-I", "-m", "zoro.shell.pet"]
