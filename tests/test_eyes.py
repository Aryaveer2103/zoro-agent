"""Eyes that wake on change (D209): what changed comes with the result, sharp and alone; a place is
clicked only when it was found twice; nothing is sent to a model that may not see pictures."""

import sys
import textwrap

import pytest
from desktop_fakes import FakeDesktop
from test_desktop import desktop, element, observe, run

from zoro.desktop import eyes as eyes_module
from zoro.desktop.eyes import tiles
from zoro.desktop.tools import register_desktop_look
from zoro.tools.base import ToolCall, ToolError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Zoom and eyes are for Linux")

SPOT = {"picture": "p1", "what": "the red circle", "sure": True}


class FakeEyes:
    def __init__(self, changed, size=(600, 400)):
        self.changed, self.size, self.closed = changed, size, False

    def change(self):
        return self.changed

    def cut(self, rect):
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        return width, height, bytes(width * height * 3)

    def close(self):
        self.closed = True


class Seeing(FakeDesktop):
    def __post_init__(self):
        super().__post_init__()
        self.opened, self.next = [], (300, 180, 360, 220)

    def eyes(self, hwnd):
        self.opened.append(FakeEyes(self.next))
        return self.opened[-1]


async def zoomed(registry, controller, can=lambda: True):
    register_desktop_look(registry, controller, can)
    await run(registry, "desktop.look")
    return await run(registry, "desktop.zoom", x=300, y=200)


async def call(registry, name, **arguments):
    return await registry.prepare(ToolCall(name=name, arguments=arguments)).execute()


async def test_a_click_brings_only_the_part_that_changed():
    fake = Seeing()
    fake.trees[10] = fake.trees[10][:1]  # The app names nothing but its window.
    async with desktop(fake) as (controller, registry, fake):
        await zoomed(registry, controller)
        result = await call(registry, "desktop.click_at", x=160, y=100, **SPOT)
        assert result.note == "The part that changed is attached; it is the last picture now"
        assert result.picture.data.startswith(b"\x89PNG")
        assert "picture" not in result.model_dump()  # Never into the run's state.
        assert [e.closed for e in fake.opened] == [True]
        # Its points can be zoomed at: 10, 10 in the part is 170 + 10, 100 + 10 in the window.
        await run(registry, "desktop.zoom", x=10, y=10)
        assert controller._views["p2"].first == (100 + 170 + 10, 100 + 100 + 10)


async def test_nothing_changed_and_everything_changed_are_said():
    fake = Seeing()
    fake.trees[10] = fake.trees[10][:1]
    async with desktop(fake) as (controller, registry, fake):
        await zoomed(registry, controller)
        fake.next = None
        result = await call(registry, "desktop.click_at", x=160, y=100, **SPOT)
        assert result.picture is None and "Nothing in the window looks different" in result.note
        assert "do not do it again" in result.note  # A second press can do harm (D216).
        fake.next = (0, 0, 600, 400)
        await run(registry, "desktop.zoom", x=300, y=200)
        result = await call(registry, "desktop.click_at", x=160, y=100, **{**SPOT, "picture": "p2"})
        assert result.picture.media_type == "image/jpeg"  # The small overview again.


async def test_steps_are_looked_at_only_when_the_controls_say_nothing():
    fake = Seeing()
    async with desktop(fake) as (controller, registry, fake):
        step = {"action": "invoke"}
        add = element(await observe(registry), "Add one")["id"]
        await call(registry, "desktop.steps", steps=[{**step, "element_id": add}])
        assert fake.opened == []  # This window was never shown to the model as a picture.
        await zoomed(registry, controller)
        add = element(await observe(registry), "Add one")["id"]
        result = await call(registry, "desktop.steps", steps=[{**step, "element_id": add}])
        assert result.picture is not None and "part that changed" in result.note

        def effect(kind, rid, *_):
            fake.trees[10] = [n for n in fake.trees[10] if n.name != "Drawn"]

        fake.effect = effect
        result = await call(registry, "desktop.steps", steps=[{**step, "element_id": add}])
        assert result.now.gone and result.picture is None
        assert all(e.closed for e in fake.opened)


async def test_no_picture_goes_to_another_model_than_the_one_that_was_agreed_to():
    receiver = ["Claude"]
    fake = Seeing()
    fake.trees[10] = fake.trees[10][:1]
    async with desktop(fake) as (controller, registry, fake):
        register_desktop_look(registry, controller, lambda: True, lambda: receiver[0])
        await run(registry, "desktop.look")
        await run(registry, "desktop.zoom", x=300, y=200)
        receiver[0] = "Another"
        result = await call(registry, "desktop.click_at", x=160, y=100, **SPOT)
    assert result.picture is None and fake.opened == [] and "Look again" in result.note


async def test_two_answers_that_differ_are_looked_at_once_more_and_then_not_pressed():
    fake = Seeing()
    fake.trees[10] = fake.trees[10][:1]

    async def code(**arguments):
        with pytest.raises(ToolError) as error:
            await call(registry, "desktop.click_at", **arguments)
        return error.value

    async with desktop(fake) as (controller, registry, fake):
        await zoomed(registry, controller)
        other = await code(x=20, y=20, **SPOT)
        assert other.code == "desktop_unclear_point" and "again=p1" in str(other)
        await run(registry, "desktop.zoom", x=20, y=20, again="p1")
        still = await code(x=300, y=20, **{**SPOT, "picture": "p2"})
        assert "ask the person" in str(still) and fake.mouse_log == []
        view = controller._views["p2"]
        x, y = view.first[0] - view.rect[0], view.first[1] - view.rect[1]
        await call(registry, "desktop.click_at", x=x, y=y, **{**SPOT, "picture": "p2"})
        assert len(fake.mouse_log) == 1


async def test_a_sharp_part_comes_with_what_the_app_names_there():
    async with desktop() as (controller, registry, _):
        register_desktop_look(registry, controller, lambda: True)
        await run(registry, "desktop.look")
        seen = await run(registry, "desktop.zoom", x=60, y=35)
    assert any(line.startswith('button "Add one" at ') for line in seen["named_here"])
    assert not any("assword" in line for line in seen["named_here"])


def test_the_changed_squares():
    size = (100, 70)
    before = bytes(100 * 70 * 4)
    now = bytearray(before)
    now[(40 * 100 + 70) * 4] = 9
    assert tiles(before, bytes(now), size) == {(2, 1)}
    assert tiles(before, before, size) == set()


class Pictures(eyes_module.Eyes):
    """The real waiting, with pictures from a list instead of a compositor."""

    def __init__(self, pictures):
        self._size, self.before, self.left = (64, 32), bytes(64 * 32 * 4), list(pictures)

    def _picture(self, *, first=False, seconds):
        return self.left.pop(0) if self.left else None


def dot(x, value):
    out = bytearray(64 * 32 * 4)
    out[x * 4] = value
    return bytes(out)


def test_a_change_is_found_and_what_never_rests_is_left_out():
    assert Pictures([]).change() is None
    assert Pictures([dot(3, 5)]).change() == (0, 0, 32, 32)
    assert Pictures([dot(40, n) for n in range(1, 12)]).change() is None  # A video.
    assert Pictures([dot(3, 5), bytes(64 * 32 * 4)]).change() is None  # A flash that is over.


APP = """
import os, sys, gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, GLib
folder = sys.argv[1]
w = Gtk.Window(title="t"); box = Gtk.Fixed(); w.add(box)
word, video, n = Gtk.Label(label="Off"), Gtk.Label(label="0"), [0]
box.put(word, 600, 400); box.put(video, 40, 40); w.show_all()
def tick():
    if os.path.exists(folder + "/go") and word.get_text() == "Off": word.set_text("On")
    if os.path.exists(folder + "/video"): n[0] += 1; video.set_text(str(n[0]))
    return True
GLib.timeout_add(30, tick); Gtk.main()
"""

INSIDE = """
import json, subprocess, sys, time
from pathlib import Path
from zoro.desktop.compositor import detect
from zoro.desktop.eyes import Eyes
folder = Path(sys.argv[1])
app = subprocess.Popen(["/usr/bin/python3", str(folder / "app.py"), str(folder)])
desk = detect()
while not (windows := desk.windows()): time.sleep(0.1)
time.sleep(1)
report, handle = {}, windows[0].handle
eyes = Eyes(handle)
before = time.process_time()
report["idle"] = eyes.change(patience=1.0)
report["cpu"] = time.process_time() - before
(folder / "go").touch()
report["change"] = eyes.change()
eyes.close()
(folder / "video").touch(); time.sleep(0.3)
eyes = Eyes(handle); report["video"] = eyes.change(); eyes.close()
app.kill()
print("REPORT" + json.dumps(report))
"""


@pytest.mark.linux_desktop
@pytest.mark.parametrize("hyprland", [True, False], ids=["hyprland", "sway"])
def test_the_compositor_wakes_them_and_an_idle_window_costs_nothing(tmp_path, hyprland):
    import json

    private_desktop = pytest.importorskip("private_desktop")
    if private_desktop.MISSING or hyprland and private_desktop.hyprland_missing():
        pytest.skip("needs sway or Hyprland, dbus-run-session and wtype")
    (tmp_path / "app.py").write_text(textwrap.dedent(APP))
    (tmp_path / "inside.py").write_text(INSIDE)
    command = [sys.executable, str(tmp_path / "inside.py"), str(tmp_path)]
    done = private_desktop.run(tmp_path, command, timeout=40, hyprland=hyprland)
    line = next((x for x in done.stdout.splitlines() if x.startswith("REPORT")), None)
    assert line is not None, done.stderr[-1500:]
    report = json.loads(line.removeprefix("REPORT"))
    assert report["idle"] is None and report["cpu"] < 0.05
    left, top, right, bottom = report["change"]
    assert left <= 610 <= right and top <= 410 <= bottom and right - left < 200
    assert report["video"] is None
