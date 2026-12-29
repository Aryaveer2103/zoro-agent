"""Phase 5: high-DPI and multi-monitor rect math, key grammar and allowlist parsing (no UI)."""

import json
import sys

import pytest

from zoro.desktop.apps import AllowList, ConfigError
from zoro.desktop.geometry import (
    Monitor,
    absolute_input,
    center,
    frame,
    monitor_for,
    physical,
)
from zoro.desktop.keys import KeyError_, moves_on, parse_keys, presses

LAPTOP = Monitor(index=0, rect=(0, 0, 2880, 1800), dpi=192, primary=True)  # 200 %
LEFT = Monitor(index=1, rect=(-1920, 0, 0, 1080), dpi=96, primary=False)  # 100 %, left of it
ABOVE = Monitor(index=2, rect=(0, -1440, 2560, 0), dpi=144, primary=False)  # 150 %, above


def test_monitor_is_chosen_by_rect_centre_including_negative_coordinates():
    monitors = [LAPTOP, LEFT, ABOVE]
    assert monitor_for((100, 100, 300, 200), monitors) == 0
    assert monitor_for((-1000, 500, -900, 540), monitors) == 1
    assert monitor_for((10, -700, 50, -600), monitors) == 2
    # Straddling: the centre decides, not the larger overlap or the first monitor.
    assert monitor_for((-50, 10, 30, 20), monitors) == 1
    assert monitor_for((5000, 5000, 5010, 5010), monitors) is None


def test_centre_is_inside_the_rect_for_odd_and_negative_sizes():
    assert center((0, 0, 101, 51)) == (50, 25)
    assert center((-1921, -11, -1911, -1)) == (-1916, -6)


def test_logical_to_physical_scales_by_monitor_dpi():
    assert physical((10, 20, 110, 70), 96) == (10, 20, 110, 70)
    assert physical((10, 20, 110, 70), 144) == (15, 30, 165, 105)
    assert physical((10, 20, 110, 70), 192) == (20, 40, 220, 140)


@pytest.mark.parametrize(
    "point, expected",
    [
        ((-1920, -1440), (0, 0)),  # top-left of the virtual desktop
        ((2879, 1799), (65535, 65535)),  # bottom-right pixel
        ((0, 0), (26219, 29136)),  # primary origin: 1920 * 65535 / 4799, 1440 * 65535 / 3239
    ],
)
def test_sendinput_coordinates_are_normalised_over_the_whole_virtual_desktop(point, expected):
    virtual = (-1920, -1440, 2880, 1800)  # left, top, right, bottom
    assert absolute_input(*point, virtual) == expected


def test_point_outside_the_virtual_desktop_is_refused():
    with pytest.raises(ValueError):
        absolute_input(4000, 10, (-1920, -1440, 2880, 1800))


def test_highlight_frame_surrounds_the_element_and_is_clamped_to_its_monitor():
    assert frame((100, 100, 200, 150), (0, 0, 2880, 1800), 3) == (97, 97, 203, 153)
    assert frame((0, 0, 50, 50), (0, 0, 2880, 1800), 3) == (0, 0, 53, 53)


def test_key_grammar_accepts_text_and_named_keys_only():
    assert parse_keys("ab{ENTER}") == (("char", "a"), ("char", "b"), ("vk", 0x0D))
    assert parse_keys("{{x}}") == (("char", "{"), ("char", "x"), ("char", "}"))
    assert parse_keys("\U0001f600") == (("char", "\U0001f600"),)
    assert parse_keys("{CTRL+s}{F2}") == (("chord", "CTRL+S"), ("vk", 0x71))
    assert parse_keys("{SHIFT+CTRL+END}") == (("chord", "CTRL+SHIFT+END"),)
    refused = ("{CTRL+C}", "{CTRL+V}", "{CTRL+SHIFT+V}", "{CTRL+X}", "{CTRL+Q}", "{CTRL+SHIFT+L}")
    refused += ("{ALT+F4}", "{SUPER+R}", "{SHIFT+DELETE}", "{SHIFT+F4}", "{SHIFT+A}", "{CTRL}")
    refused += ("{CTRL+CTRL+S}", "{CTRL+ALT+DELETE}", "{CTRL++}", "{CTRL+INSERT}", "{SHIFT+INSERT}")
    for bad in ("{ALT}", "{F13}", "{", "a}b", "{enter", "", *refused):
        with pytest.raises(KeyError_):
            parse_keys(bad)
    with pytest.raises(KeyError_):
        parse_keys("x" * 201)


def test_a_shortcut_counts_as_moving_or_pressing_like_its_key():
    assert presses(parse_keys("{CTRL+ENTER}")) and not presses(parse_keys("{CTRL+S}"))
    assert moves_on(parse_keys("{SHIFT+TAB}x")) and moves_on(parse_keys("{CTRL+TAB}{CTRL+S}"))
    assert not moves_on(parse_keys("{CTRL+S}{TAB}{ESC}"))


def _config(tmp_path, data):
    path = tmp_path / "desktop.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_allowlist_loads_protocol_first_entries(tmp_path):
    exe = tmp_path / "Tool.exe"
    exe.write_bytes(b"MZ")
    exe.chmod(0o700)
    allow = AllowList.load(
        _config(
            tmp_path,
            {
                "apps": [
                    {
                        "name": "Steam",
                        "process": "steam.exe",
                        "launch": {"uri": "steam://open/games"},
                    },
                    {"name": "Tool", "process": "Tool.exe", "launch": {"exe": str(exe)}},
                    {"name": "Desk test", "process": "python.exe"},
                ]
            },
        )
    )
    assert allow.allows("STEAM.EXE") and allow.allows("tool.exe") and not allow.allows("cmd.exe")
    assert allow.entry("Steam").launch == ("uri", "steam://open/games")
    assert allow.entry("Tool").launch == ("exe", str(exe))
    assert allow.entry("Desk test").launch is None
    assert allow.entry("Nope") is None
    assert allow.names() == ("Steam", "Tool", "Desk test")


@pytest.mark.parametrize(
    "app",
    [
        {"name": "x", "process": "x.exe", "launch": {"uri": "file:///C:/Windows/notepad.exe"}},
        {"name": "x", "process": "x.exe", "launch": {"uri": "javascript:alert(1)"}},
        {"name": "x", "process": "x.exe", "launch": {"uri": "steam://x", "exe": "C:\\a.exe"}},
        {"name": "x", "process": "x.exe", "launch": {"exe": "relative.exe"}},
        {"name": "x", "process": "x.exe", "launch": {"exe": "C:\\does\\not\\exist.exe"}},
        {"name": "x", "process": "C:\\x.exe"},
        pytest.param(
            {"name": "x", "process": "x"},
            marks=pytest.mark.skipif(sys.platform != "win32", reason="a normal Linux name"),
        ),
        {"name": "", "process": "x.exe"},
        {"name": "x" * 41, "process": "x.exe"},
        {"name": "x", "process": "x.exe", "extra": 1},
    ],
)
def test_allowlist_rejects_unsafe_or_malformed_entries(tmp_path, app):
    with pytest.raises(ConfigError):
        AllowList.load(_config(tmp_path, {"apps": [app]}))


def test_allowlist_rejects_duplicates_and_oversized_files(tmp_path):
    with pytest.raises(ConfigError):
        AllowList.load(
            _config(
                tmp_path,
                {"apps": [{"name": "a", "process": "a.exe"}, {"name": "b", "process": "A.exe"}]},
            )
        )
    big = tmp_path / "big.json"
    big.write_text(" " * (64 * 1024 + 1), encoding="utf-8")
    with pytest.raises(ConfigError):
        AllowList.load(big)
    with pytest.raises(ConfigError):
        AllowList.load(tmp_path / "missing.json")
