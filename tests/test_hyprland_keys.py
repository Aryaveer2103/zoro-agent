"""Zoro's own keys on Hyprland (D226): free ones only, back after a reload, gone at the end."""

import json
import shlex
import socket
import sys
import time
from pathlib import Path

import private_desktop
import pytest

from zoro.desktop.backend import DesktopError
from zoro.shell import hyprland_keys
from zoro.shell.hyprland_keys import HyprlandKeys, choices, taken_by

WANTED = {"voice": "ctrl+alt+v", "toggle": "ctrl+alt+z"}


class Desk:
    """Hyprland's side: a list of keys."""

    def __init__(self, *binds):
        self.rows = [dict(b) for b in binds]
        self.near, self.far = socket.socketpair()

    def binds(self):
        return self.rows

    def bind(self, held, key, command, note):
        mask = sum({"CTRL": 4, "ALT": 8, "SHIFT": 1, "SUPER": 64}[h] for h in held)
        self.rows.append({"modmask": mask, "key": key, "description": note, "command": command})
        return True

    def unbind(self, held, key):
        mask = sum({"CTRL": 4, "ALT": 8, "SHIFT": 1, "SUPER": 64}[h] for h in held)
        self.rows = [r for r in self.rows if (r["modmask"], r["key"]) != (mask, key)]

    def events(self):
        return self.near


def theirs(mask, key, **more):
    return {"modmask": mask, "key": key, "description": "Clipboard", **more}


def test_free_keys_are_set_and_only_run_a_fixed_word():
    desk = Desk()
    keys = HyprlandKeys(desk, WANTED)
    assert keys.claim() == {"voice": "Ctrl+Alt+V", "toggle": "Ctrl+Alt+Z"}
    for row, word in zip(desk.rows, ("voice", "toggle"), strict=True):
        program, *flags, file, said = shlex.split(row["command"])
        assert (program, flags, said) == (sys.executable, ["-I", "-S"], word)
        assert Path(file).name == "unix_instance.py"


@pytest.mark.parametrize("key", [{"key": "V"}, {"key": "", "keycode": 55}])
def test_a_key_that_does_something_is_left_alone(key):
    mine = {**theirs(12, ""), **key}
    desk = Desk(mine)
    keys = HyprlandKeys(desk, WANTED)
    assert keys.claim()["voice"] == "Super+Alt+V"
    keys.close()
    assert desk.rows == [mine]


def test_no_free_key_means_no_key():
    desk = Desk(*(theirs(mask, "v") for mask in (12, 72, 13)))
    assert "voice" not in HyprlandKeys(desk, WANTED).claim()


def test_a_key_in_another_mode_or_with_other_modifiers_is_not_the_same_key():
    assert taken_by([theirs(12, "V", submap="resize"), theirs(4, "V")], "ctrl+alt+v") is None
    assert taken_by([theirs(12, "v")], "ctrl+alt+v") == "Clipboard"
    assert choices("voice", "win+alt+v")[0] == "win+alt+v"


def test_keys_left_by_a_killed_zoro_are_replaced_not_doubled():
    desk = Desk()
    HyprlandKeys(desk, WANTED).claim()
    HyprlandKeys(desk, WANTED).claim()
    assert len(desk.rows) == 2


def test_after_a_reload_the_keys_come_back(monkeypatch):
    desk = Desk()
    keys, labels = hyprland_keys.start(WANTED, find=lambda: desk)
    assert (keys, labels) == (None, {})  # Not Hyprland: nothing is touched.
    monkeypatch.setattr(hyprland_keys, "Hyprland", Desk)
    keys, labels = hyprland_keys.start(WANTED, find=lambda: desk)
    assert labels["voice"] == "Ctrl+Alt+V"
    desk.rows = []
    desk.far.sendall(b"openwindow>>1,1,a,b\nconfigrel")
    desk.far.sendall(b"oaded>>\n")
    for _ in range(200):
        if len(desk.rows) == 2:
            break
        time.sleep(0.01)
    assert len(desk.rows) == 2
    keys.close()
    assert desk.rows == [] and keys.claim() == {}


def test_a_desktop_that_does_not_answer_is_no_problem():
    def nothing():
        raise DesktopError("desktop_unavailable", "no")

    assert hyprland_keys.start(WANTED, find=nothing) == (None, {})


@pytest.mark.linux_desktop
@pytest.mark.skipif(sys.platform != "linux", reason="Linux desktops")
def test_a_real_key_press_reaches_zoro_in_a_real_hyprland(tmp_path):
    if private_desktop.MISSING or private_desktop.hyprland_missing():
        pytest.skip("needs Hyprland, sway, grim, dbus-run-session and wtype")
    child = Path(__file__).with_name("hyprland_keys_child.py")
    done = private_desktop.run(tmp_path, [sys.executable, str(child)], timeout=60, hyprland=True)
    assert done.returncode == 0, done.stderr[-2000:]
    told = json.loads(str(done.stdout).strip().splitlines()[-1])
    assert told == {
        "labels": {"voice": "Super+Alt+V", "toggle": "Ctrl+Alt+Z"},
        "pressed": ["voice", "toggle"],
        "after_reload": ["voice"],
        "left": ["Mine"],
    }
