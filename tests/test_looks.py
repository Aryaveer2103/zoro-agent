"""D230: the look of the window is data. A picture is known by its bytes, a shared look holds only
checked values, and nothing about it reaches a task."""

import asyncio
import base64
import json

import pytest
from test_runtime import ScriptedModel
from test_shell_core import Harness

from zoro.persona.settings import LOOK_FIELDS, Companion
from zoro.shell import looks

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4000


def test_a_background_is_copied_known_by_its_bytes_and_read_in_pieces(tmp_path):
    source = tmp_path / "holiday.txt"
    source.write_bytes(PNG)
    kept = tmp_path / "data"
    kept.mkdir()
    assert looks.keep(source, kept) == ".png"
    source.unlink()
    whole, at = b"", 0
    while True:
        part = looks.part(kept, at)
        assert part["kind"] == "image/png" and part["size"] == len(PNG)
        whole += base64.b64decode(part["data"])
        at = part["next"]
        if at >= part["size"]:
            break
    assert whole == PNG
    looks.remove(kept)
    assert looks.current(kept) is None and looks.part(kept, 0)["data"] == ""


@pytest.mark.parametrize("data", [b"", b"<svg onload=x>", b"<html>", b"%PDF-1.7", b"RIFF1234WAVE"])
def test_anything_else_is_refused_and_the_old_background_stays(tmp_path, data):
    (tmp_path / "good").write_bytes(PNG)
    looks.keep(tmp_path / "good", tmp_path)
    (tmp_path / "bad.png").write_bytes(data)
    with pytest.raises(ValueError):
        looks.keep(tmp_path / "bad.png", tmp_path)
    assert looks.part(tmp_path, 0)["size"] == len(PNG)


def test_a_background_that_is_too_large_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(looks, "MOST", 1000)
    (tmp_path / "big.png").write_bytes(PNG)
    with pytest.raises(ValueError, match="60 MB"):
        looks.keep(tmp_path / "big.png", tmp_path)


@pytest.mark.parametrize("place", [".local/state/omarchy/current", ".config/omarchy/current"])
def test_the_colours_and_wallpaper_of_the_desktop(tmp_path, place):
    folder = tmp_path / place
    (folder / "theme").mkdir(parents=True)
    env = {"HOME": str(tmp_path)}
    assert looks.desktop_folder(env) is None
    colours = folder / "theme/colors.toml"
    colours.write_text('background = "#0B1426"\naccent = "#f29a1f"\n', encoding="utf-8")
    (tmp_path / "wall.png").write_bytes(PNG)
    (folder / "background").symlink_to(tmp_path / "wall.png")
    found = looks.desktop_folder(env)
    assert looks.desktop_colours(found) == ("#0b1426", "#f29a1f")
    assert looks.wallpaper(found) == (tmp_path / "wall.png").resolve()
    for damage in ('background = "red;}"\naccent = "#f29a1f"\n', "= broken", ""):
        colours.write_text(damage, encoding="utf-8")
        assert looks.desktop_colours(found) is None


def test_only_computed_schemes_send_colours():
    assert looks.colours(Companion(), ("#0b1426", "#f29a1f")) is None
    assert looks.colours(Companion(palette="desktop"), None) is None
    sets = looks.colours(Companion(palette="own"), None)
    assert sets["dark"]["accent"] == "#e2372b" and set(sets) == {"dark", "light"}


def test_a_shared_look_holds_values_only_and_comes_back(tmp_path):
    mine = Companion(palette="own", own_accent="#00aaff", scene="picture", person="Mira", dim=40)
    text = looks.share(mine)
    assert "Mira" not in text and set(json.loads(text)) == {"format", *LOOK_FIELDS}
    path = tmp_path / "look.json"
    path.write_text(text, encoding="utf-8")
    changes = looks.read_shared(path)
    assert changes["own_accent"] == "#00aaff" and changes["scene"] == "none"


@pytest.mark.parametrize(
    "data",
    [
        [],
        {},
        {"format": "zoro-look-1"},
        {"format": "zoro-look-1", "model": "x"},
        {"format": "zoro-look-1", "onboarded": True},
        {"format": "zoro-look-1", "palette": "url(https://example.com)"},
        {"format": "zoro-look-1", "css": "body{}"},
    ],
)
def test_a_look_that_is_something_else_is_refused(tmp_path, data):
    path = tmp_path / "look.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        looks.read_shared(path)


async def until(what):
    for _ in range(200):
        if what():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("did not happen")


async def test_the_window_can_take_a_picture_share_a_look_and_open_one(tmp_path):
    h = Harness(tmp_path, ScriptedModel(), settings_path=tmp_path / "settings.json")
    await h.start()
    panel = h.core.looks
    (tmp_path / "me.png").write_bytes(PNG)
    panel.opener = lambda done, how: done(str(tmp_path / "me.png")) or True
    h.core.look("picture")
    await until(lambda: h.view()["companion"]["scene"] == "picture")
    assert h.view()["look"]["background"].endswith(".png")
    assert (await h.core.background_part(0))["size"] == len(PNG)
    h.core.settings({"palette": "ocean", "person": "Mira"})
    panel.saver = lambda done, how: done(str(tmp_path / "out.json")) or True
    h.core.look("save")
    await until((tmp_path / "out.json").is_file)
    h.core.settings({"palette": "rose"})
    panel.opener = lambda done, how: done(str(tmp_path / "out.json")) or True
    h.core.look("open")
    await until(lambda: h.view()["companion"]["palette"] == "ocean")
    assert h.view()["companion"]["person"] == "Mira"
    (tmp_path / "out.json").write_text('{"format": "zoro-look-1", "palette": "neon"}')
    h.core.look("open")
    await until(lambda: "palette must be one of" in str(h.view()))
    h.core.look("no_picture")
    await until(lambda: h.view()["look"]["background"] == "")
    await h.stop()
