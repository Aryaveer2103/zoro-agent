"""Desktop control on Linux (D141): pure parts anywhere, the real path in a private desktop."""

import json
import sys
from pathlib import Path

import private_desktop
import pytest

from zoro import platform
from zoro.desktop.apps import AllowList, ConfigError
from zoro.desktop.compositor import Hyprland, Sway, Window, covering

SWAY_TREE = {
    "type": "root",
    "nodes": [
        {
            "type": "output",
            "name": "__i3",
            "nodes": [
                {
                    "type": "workspace",
                    "floating_nodes": [{"id": 9, "pid": 5, "name": "x", "type": "floating_con"}],
                }
            ],
        },
        {
            "type": "output",
            "name": "HEADLESS-1",
            "rect": {"x": 0, "y": 0, "width": 1280, "height": 800},
            "nodes": [
                {
                    "type": "workspace",
                    "nodes": [
                        {
                            "id": 7,
                            "type": "con",
                            "name": "Notes",
                            "pid": 70,
                            "visible": True,
                            "focused": False,
                            "rect": {"x": 0, "y": 0, "width": 640, "height": 800},
                            "window_rect": {"x": 2, "y": 0, "width": 636, "height": 798},
                        }
                    ],
                    "floating_nodes": [
                        {
                            "id": 8,
                            "type": "floating_con",
                            "name": "Dialog",
                            "pid": 80,
                            "visible": True,
                            "focused": True,
                            "rect": {"x": 100, "y": 100, "width": 200, "height": 100},
                            "window_rect": {"x": 0, "y": 0, "width": 200, "height": 100},
                        }
                    ],
                }
            ],
        },
    ],
}


def test_sway_windows_come_focused_first_with_their_content_rect():
    windows = Sway.parse_tree(SWAY_TREE)
    assert [(w.id, w.pid, w.focused, w.floating) for w in windows] == [
        (8, 80, True, True),
        (7, 70, False, False),
    ]
    assert windows[1].rect == (2, 0, 638, 798)


def test_hyprland_windows_skip_hidden_ones_and_order_by_focus_history():
    row = {"pid": 1, "at": [0, 0], "size": [10, 20], "mapped": True, "hidden": False}
    row |= {"visible": True, "floating": False}
    rows = [
        {**row, "address": "0x10", "title": "b", "focusHistoryID": 1},
        {**row, "address": "0x20", "title": "a", "focusHistoryID": 0},
        {**row, "address": "0x30", "title": "gone", "focusHistoryID": 2, "mapped": False},
        {**row, "address": "0x40", "title": "tab", "focusHistoryID": 3, "hidden": True},
    ]
    windows = Hyprland.parse_clients(rows, active=0x20)
    assert [(w.id, w.title, w.focused, w.rect) for w in windows] == [
        (0x20, "a", True, (0, 0, 10, 20)),
        (0x10, "b", False, (0, 0, 10, 20)),
    ]


def test_a_point_belongs_to_one_window_or_to_nobody():
    tiled = Window(1, "a", 1, (0, 0, 100, 100), focused=True, floating=False, visible=True)
    dialog = Window(2, "b", 2, (10, 10, 50, 50), focused=False, floating=True, visible=True)
    second = Window(3, "c", 3, (20, 20, 60, 60), focused=False, floating=True, visible=True)
    hidden = Window(4, "d", 4, (0, 0, 100, 100), focused=False, floating=True, visible=False)
    assert covering([tiled, hidden], [], 80, 80) == 1
    assert covering([tiled, dialog], [], 15, 15) == 2
    assert covering([tiled, dialog, second], [], 30, 30) is None  # Which is on top is unknown.
    assert covering([tiled], [(0, 0, 100, 20)], 50, 10) is None  # A bar or a notification.
    assert covering([tiled], [], 500, 500) is None


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process names")
def test_the_allowlist_takes_linux_program_names(tmp_path):
    program = tmp_path / "notes"
    program.write_text("#!/bin/sh\n")
    allow = AllowList.parse({"apps": [{"name": "Notes", "process": "gnome-text-editor"}]})
    assert allow.allows("gnome-text-editor") and not allow.allows("gnome-text")
    entry = {"name": "Notes", "process": "notes", "launch": {"exe": str(program)}}
    with pytest.raises(ConfigError):
        AllowList.parse({"apps": [entry]})  # Not executable.
    program.chmod(0o700)
    assert AllowList.parse({"apps": [entry]}).entry("Notes").launch == ("exe", str(program))
    with pytest.raises(ConfigError):
        AllowList.parse({"apps": [{"name": "Bad", "process": "a/b"}]})


@pytest.mark.skipif(sys.platform != "linux", reason="Linux row")
def test_desktop_control_is_implemented_on_linux():
    assert platform.available(platform.Feature.DESKTOP)


def test_typed_characters_get_one_key_each_and_control_characters_none():
    from zoro.desktop.backend import DesktopError
    from zoro.desktop.wayland import keymap, symbol

    assert [symbol(c) for c in "Aé \n"] == ["U0041", "U00E9", "space", "Return"]
    with pytest.raises(DesktopError):
        symbol("\x1b")
    text = keymap(["U0041", "End"]).decode()
    assert "<K1> = 9;" in text and "key <K2> {[ End ]};" in text and text.endswith("\0")


@pytest.fixture(scope="module", params=["sway", "hyprland"])
def report(request, tmp_path_factory):
    if sys.platform != "linux" or private_desktop.MISSING:
        pytest.skip("needs sway, dbus-run-session and wtype")
    hyprland = request.param == "hyprland"
    if hyprland and private_desktop.hyprland_missing():
        pytest.skip(private_desktop.hyprland_missing())
    folder = tmp_path_factory.mktemp("desk")
    child = Path(__file__).with_name("linux_desktop_child.py")
    command = [sys.executable, str(child), str(folder)]
    done = private_desktop.run(folder, command, hyprland=hyprland)
    path = folder / "report.json"
    assert path.exists(), done.stderr[-3000:]
    return json.loads(path.read_text(encoding="utf-8"))


real = [
    pytest.mark.linux_desktop,
    pytest.mark.skipif(
        sys.platform != "linux" or bool(private_desktop.MISSING),
        reason="needs sway, dbus-run-session and wtype",
    ),
]


class TestPrivateDesktop:
    pytestmark = real

    def test_the_tree_names_the_controls_but_not_their_contents(self, report):
        shot = report["snapshot"]
        named = {e["name"]: e for e in shot["elements"]}
        assert named["Add one"]["role"] == "button" and named["Add one"]["actions"] == ["invoke"]
        assert named["Name"]["role"] == "edit" and "value" in named["Name"]["actions"]
        assert "password" in named["Secret"]["state"]
        assert "off" in named["Remember me"]["state"]
        assert shot["window"]["title"] == "Zoro throwaway"
        x, y, right, bottom = named["Add one"]["rect"]
        assert 0 <= x < right <= 1280 and 0 <= y < bottom <= 800
        assert report["windows"]["windows"][0]["allowed"] is True

    def test_actions_reach_the_app(self, report):
        for step in ("invoke", "set_text", "toggle", "keys", "click", "right_click"):
            assert report[step].get("done"), (step, report[step])
        state = report["state"]
        assert (state["added"], state["remember"], state["drawn"]) == (1, True, 2)
        assert state["name"] == "Ada Łovelace{}"
        assert report["click"]["method"] == "input"

    def test_the_window_can_be_seen(self, report):
        assert (report["look"]["width"], report["look"]["height"]) == (1024, 640)
        assert 1_000 < report["picture"] < 400_000

    def test_refusals_hold(self, report):
        assert report["password"]["error"] == "desktop_password_field"
        assert report["into_password"]["error"] == "desktop_password_field"
        assert report["buy"]["error"] == "desktop_financial_blocked"
        assert report["stale"]["error"] == "desktop_stale_element"
        assert report["not_allowed"]["error"] == "desktop_app_not_allowed"
        assert (report["state"]["secret"], report["state"]["buy"]) == ("", 0)

    def test_two_windows_with_one_title_are_never_mixed_up(self, report):
        assert report["not_front"]["error"] == "desktop_not_foreground"
        assert report["focus"].get("done") and report["click_after_focus"].get("done")
        assert report["state_after"]["drawn"] == 3 and report["other"]["drawn"] == 0


@pytest.mark.linux_desktop
@pytest.mark.linux_desktop
def test_an_outline_is_shown_before_acting_and_is_gone_afterwards(report):
    amber = 0
    for name in ("outline.png", "no_outline.png"):
        amber, before = _amber(Path(report["folder"]) / name), amber
        if name == "outline.png":
            assert amber > 200
        else:
            assert amber == 0 and before > 200
    assert report["outline_open"] == 1 and report["outline_left"] == 0
    assert "error" not in report["after_outline"]


def _amber(path):
    import io

    import av
    import numpy

    with av.open(io.BytesIO(path.read_bytes())) as picture:
        pixels = next(picture.decode(video=0)).to_ndarray(format="rgb24").astype(int)
    return int((numpy.abs(pixels - [255, 140, 0]).sum(axis=2) < 12).sum())


@pytest.mark.linux_desktop
@pytest.mark.linux_desktop
def test_the_clipboard_takes_and_gives_text_but_not_a_password(report):
    assert report["clip_empty"]["error"] in ("clipboard_empty", "clipboard_not_text")
    assert report["clip_write"] == {"characters": 26}
    assert report["clip_read"]["text"] == "Ada wrote\n\tprogram no. 1 ✓"
    assert report["clip_hidden_character"]["error"] == "invalid_arguments"
    assert report["clip_secret"]["error"] == "clipboard_secret"


@pytest.mark.linux_desktop
@pytest.mark.linux_desktop
def test_a_notification_has_fixed_words_and_no_buttons(report):
    from zoro.notify import Notice

    assert report["notify_nobody"] is False and report["notify"] is True
    assert report["note"] == ["Zoro", "Zoro", Notice.APPROVAL.value, []]


def test_the_outline_is_a_frame_with_nothing_inside():
    from zoro.desktop.outline import BORDER, picture

    pixels = picture(20, 12)
    assert len(pixels) == 20 * 12 * 4
    middle = (6 * 20 + 10) * 4
    assert pixels[middle : middle + 4] == bytes(4) and pixels[3] == 255
    assert picture(2 * BORDER, 3).count(b"\xff") >= 3 * 2 * BORDER
