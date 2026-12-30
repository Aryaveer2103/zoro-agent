"""Zoro on the desktop (D231): a small companion above the other windows, in its own process.

It has no authority. It draws what the shell sends (one JSON line per change on stdin) and reports
what the person did (one JSON line each on stdout). It holds no key, opens no file and never shows
an approval card: for a yes, the window opens. GTK 4 with layer-shell where the desktop has it
(Hyprland, Sway, KDE, COSMIC); elsewhere the shell ends it again.
"""

import json
import math
import os
import random
import sys
import threading
import time
from typing import Any

SIZE = 92
WIDTH = 406
ROOM = 360  # The bubble at its highest; with less above the character it goes below.
# The living pointer, in the same 64 units as ui/mark.js.
BODY = ((17, 11), (17, 46), (26, 37.5), (32.6, 53), (42, 49), (35.4, 34), (48, 33))
MOVING = {"listening", "thinking", "working", "waiting", "speaking", "done"}
COUNT_S = 3.0  # So long the heard words stand there before Zoro starts and asks at each step.


def say(what: str, **more: Any) -> None:
    sys.stdout.write(json.dumps({"do": what, **more}) + "\n")
    sys.stdout.flush()


def rgb(colour: str) -> tuple[float, float, float]:
    value = int(colour[1:], 16)
    return (value >> 16 & 255) / 255, (value >> 8 & 255) / 255, (value & 255) / 255


def mixed(colour: str, other: float, share: float) -> tuple[float, float, float]:
    r, g, b = (part * (1 - share) + other * share for part in rgb(colour))
    return r, g, b


type Spot = tuple[float, float]


def tracked(told: Spot, corner: Spot, last: Spot, room: Spot, before: bool | None) -> bool:
    """Whether a place during a drag was still measured in the small window that began at `corner`.

    While the window grows, some compositors go on measuring in the small one, others change at
    once, and on a busy computer nobody says when. A mouse is on the screen and does not leap."""
    old = told[0] + corner[0], told[1] + corner[1]
    here, there = (
        all(-8 <= value <= most + 8 for value, most in zip(spot, room, strict=True))
        for spot in (old, told)
    )
    if here != there:
        return here
    if before is None or math.hypot(*corner) > 300:
        return math.dist(old, last) <= math.dist(told, last)
    return before


def looking(x: float, y: float) -> tuple[float, ...]:
    """Where the eyes go for a mouse at that place. They stay in the face, however far it is."""
    middle = SIZE / 2
    return tuple(
        max(-most, min((place - middle) / middle * most, most))
        for place, most in ((x, 3.5), (y, 3.0))
    )


def pose(state: str, t: float, level: float) -> tuple[float, float, float, float, float, float]:
    """Lift, tilt (degrees), width, height, and where the eyes look."""
    if state == "listening":
        return 0, 0, 1 + level * 0.1, 1 - level * 0.05, 0, -1.2
    if state == "thinking":
        return 1.5 * math.sin(t * 2), 5 * math.sin(t * 1.6), 1, 1, 2.6 * math.sin(t * 1.6), -3.4
    if state == "working":
        bounce = abs(math.sin(t * 3.4))
        return 5 * bounce, 6 * math.sin(t * 3.4), 1 + 0.03 * (1 - bounce), 1, -2.2, 1.4
    if state == "waiting":
        return 9 * max(0.0, math.sin(t * 4)) ** 2, 0, 1, 1, 0, 0
    if state == "speaking":
        return 0, 0, 1 + 0.03 * math.sin(t * 14), 1 - 0.03 * math.sin(t * 14), 0, 0
    if state == "done":
        return 5 + 3 * math.sin(t * 5), -5, 1, 1, 0, 0
    if state == "error":
        return -1, -13, 1, 1, -1, 3
    return 0, 0, 1, 1, 0, 0


def draw(cr: Any, size: float, look: dict[str, Any], state: str, t: float, more: Any) -> None:
    import cairo

    accent = look["accent"]
    level, blink, eyes = more
    lift, tilt, wide, high, ex, ey = pose(state, t, level)
    ex, ey = ex + eyes[0], ey + eyes[1]
    cr.scale(size / 72, size / 72)
    cr.translate(4, 5)
    if state in ("listening", "speaking"):
        cr.set_source_rgba(*rgb(accent), 0.25 + 0.6 * level)
        cr.set_line_width(2.4)
        cr.arc(31, 31, 28 + 4 * level, 0, math.tau)
        cr.stroke()
    cr.save()
    cr.translate(32, 60)
    cr.scale(13 * (1 - lift / 45), 2.6)
    cr.arc(0, 0, 1, 0, math.tau)
    cr.set_source_rgba(0, 0, 0, 0.28)
    cr.fill()
    cr.restore()
    cr.translate(32, 56 - lift)
    cr.rotate(math.radians(tilt))
    cr.scale(wide, high)
    cr.translate(-32, -56)
    light = cairo.LinearGradient(14, 8, 40, 54)
    light.add_color_stop_rgb(0, *mixed(accent, 1, 0.24))
    light.add_color_stop_rgb(0.45, *rgb(accent))
    light.add_color_stop_rgb(1, *mixed(accent, 0, 0.2))
    for number, (x, y) in enumerate(BODY):
        (cr.line_to if number else cr.move_to)(x, y)
    cr.close_path()
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    # A hairline of light around it, so that it stands out on every wallpaper.
    cr.set_line_width(13.6)
    cr.set_source_rgba(1, 1, 1, 0.55)
    cr.stroke_preserve()
    cr.set_line_width(11)
    cr.set_source(light)
    cr.stroke_preserve()
    cr.fill()
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    cr.set_line_width(2.6)
    cr.set_source_rgba(1, 1, 1, 0.5)
    cr.move_to(16.4, 14.5)
    cr.line_to(16.4, 32)
    cr.stroke()
    cr.set_source_rgb(0.137, 0.1, 0.094)
    if state == "done":
        cr.set_line_width(3)
        for x in (21.4, 30.4):
            cr.move_to(x, 31.5)
            cr.curve_to(x + 1.9, 28.2, x + 3.7, 28.2, x + 5.6, 31.5)
            cr.stroke()
        return
    tall = 9.6 * (0.12 if blink or state == "sleeping" else 0.55 if state == "error" else 1.0)
    for x in (24.2, 33.2):
        cr.set_line_width(4.4)
        half = max(0.05, (tall - 4.4) / 2)
        if tall < 4.4:
            cr.set_line_width(max(1.4, tall))
        cr.move_to(x + ex, 29.3 + ey - half)
        cr.line_to(x + ex, 29.3 + ey + half)
        cr.stroke()


def _point(x: float, y: float) -> Any:
    from gi.repository import Graphene

    return Graphene.Point().init(x, y)


CSS = """
window {{ background: transparent; box-shadow: none; }}
.bubble {{ background: {surface}; color: {text}; border-radius: 22px; padding: 16px;
  border: 1px solid {line}; box-shadow: 0 6px 18px rgba(0,0,0,.35); margin: 14px 14px 4px 14px;
  font-family: "Inter", "Adwaita Sans", sans-serif; font-size: 14.5px; }}
.line {{ font-weight: 600; font-size: 15px; }}
.quiet {{ color: {text2}; font-size: 13px; }}
.words {{ background: {surface2}; border-radius: 14px; padding: 10px 12px; min-height: 40px; }}
textview, textview text {{ background: transparent; color: {text}; }}
button {{ background: {surface2}; color: {text}; border: none; border-radius: 99px;
  font-weight: 600; padding: 8px 14px; min-height: 22px; box-shadow: none; text-shadow: none; }}
button:hover {{ background: {surface3}; }}
button.main {{ background: {accent}; color: {ink}; }}
button.main:hover {{ background: {accent}; }}
button.flat {{ background: transparent; color: {text2}; padding: 4px 8px; font-weight: 500; }}
button.flat:hover {{ color: {text}; }}
button.on {{ background: {accent}; color: {ink}; }}
.chip {{ background: {soft}; color: {accent_text}; border-radius: 99px; padding: 4px 11px;
  font-size: 13px; font-weight: 600; }}
"""


class Pet:
    def __init__(self, app: Any) -> None:
        from gi.repository import Gdk, GLib, Gtk

        self.Gtk, self.Gdk, self.GLib = Gtk, Gdk, GLib
        self.view: dict[str, Any] = {}
        self.open = False
        self.folded = False
        self.at = self.corner = (28, 28)
        self.from_old: bool | None = None  # How this desktop measures while a window grows.
        self.held: tuple[float, float] | None = None  # Where in the character the mouse holds it.
        # The last place of the mouse: as it was told, and on the screen.
        self.mouse: tuple[Spot, Spot] | None = None
        self.room: tuple[int, int] | None = None  # The screen without its bars, once measured.
        self.seen_final = 0
        self.count_until = 0.0
        self.count_for = ""
        self.blink = False
        self.eyes: tuple[float, ...] = (0.0, 0.0)
        self.began = time.monotonic()
        self.ticking = 0
        self.window = Gtk.ApplicationWindow(application=app, title="Zoro companion")
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        self.layer = self._layer()
        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), self.css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1
        )
        self.whole = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.END, valign=Gtk.Align.END
        )
        self.whole.append(self._bubble())
        self.area = Gtk.DrawingArea(content_width=SIZE, content_height=SIZE, halign=Gtk.Align.END)
        self.area.set_draw_func(self._draw)
        self.area.set_cursor(Gdk.Cursor.new_from_name("pointer"))
        self.area.set_focusable(True)
        self.area.update_property(
            [Gtk.AccessibleProperty.LABEL], ["Zoro: click to tell it what to do"]
        )
        self.whole.append(self.area)
        self.window.set_child(self.whole)
        self._gestures()
        self._blinks()

    # Where it stands.

    def _layer(self) -> Any:
        import gi

        try:
            gi.require_version("Gtk4LayerShell", "1.0")
            from gi.repository import Gtk4LayerShell as Layer
        except (ImportError, ValueError):
            return None
        if not Layer.is_supported():
            return None
        Layer.init_for_window(self.window)
        Layer.set_namespace(self.window, "zoro-pet")
        Layer.set_layer(self.window, Layer.Layer.TOP)
        Layer.set_keyboard_mode(self.window, Layer.KeyboardMode.ON_DEMAND)
        return Layer

    def _screen(self) -> tuple[int, int]:
        surface = self.window.get_surface()
        display = self.Gdk.Display.get_default()
        monitor = display.get_monitor_at_surface(surface) if surface is not None else None
        if monitor is None:
            return 1280, 720
        area = monitor.get_geometry()
        return area.width, area.height

    def _place(self) -> None:
        """The character stands `at` its corner distance; the bubble goes where there is room."""
        if self.layer is None:
            return
        wide, high = self._screen()
        self.at = (
            max(0, min(self.at[0], wide - SIZE)),
            max(0, min(self.at[1], high - SIZE)),
        )
        edge, right = self.layer.Edge, self.at[0]
        below = high - self.at[1] - SIZE < ROOM
        if self.bubble.get_visible():
            right = min(right, wide - WIDTH - 28)
        self.area.set_margin_end(self.at[0] - right)
        self.whole.reorder_child_after(
            *((self.bubble, self.area) if below else (self.area, self.bubble))
        )
        top = high - self.at[1] - SIZE
        self.whole.set_valign(self.Gtk.Align.START if below else self.Gtk.Align.END)
        dragged = self.held is not None  # Then the window covers the screen and stays still.
        self.window.set_resizable(dragged)
        for side, distance, used in (
            (edge.LEFT, 0, dragged),
            (edge.RIGHT, right, True),
            (edge.TOP, top, below or dragged),
            (edge.BOTTOM, self.at[1], not below or dragged),
        ):
            self.layer.set_anchor(self.window, side, used)
            self.layer.set_margin(self.window, side, 0 if dragged else distance)
        if not dragged:  # The window's distance to the right and to the lower edge.
            self.corner = (right, self.at[1] if not below else -1)
        self.whole.set_margin_end(right if dragged else 0)
        self.whole.set_margin_top(top if dragged and below else 0)
        self.whole.set_margin_bottom(self.at[1] if dragged and not below else 0)

    def _origin(self) -> tuple[float, float]:
        """Where the window begins on the screen."""
        (wide, high), (right, bottom) = self.room or self._screen(), self.corner
        if self.window.get_width() >= min(wide, 2 * WIDTH):
            return 0, 0  # It still covers the screen.
        top = high - self.at[1] - SIZE
        if bottom >= 0:
            top = high - bottom - self.window.get_height()
        return wide - right - self.window.get_width(), top

    def _really(self, x: float, y: float) -> tuple[float, float]:
        """A press without a move after the window changed its size still comes with the place as
        it was measured in the old window. Then the place on the screen counts."""
        if self.mouse is None or math.dist(self.mouse[0], (x, y)) > 0.5:
            return x, y
        (left, top), at = self._origin(), self.mouse[1]
        return at[0] - left, at[1] - top

    def _keyboard(self, on: bool) -> None:
        """The click that opens the bubble also brings the keyboard; closing gives it back.

        Asked for firmly: the words for Zoro must not go into the person's document. Sway takes an
        on-demand keyboard back at each change of size, so there it stays firm while open."""
        if on:
            self.words.grab_focus()
        if self.layer is not None:
            modes = self.layer.KeyboardMode
            self.layer.set_keyboard_mode(self.window, modes.EXCLUSIVE if on else modes.NONE)
            if not (on and os.environ.get("ZORO_KEYBOARD") == "firm"):
                self.GLib.timeout_add(200, self._keyboard_later)

    def _keyboard_later(self) -> bool:
        assert self.layer is not None
        if not (self.open and os.environ.get("ZORO_KEYBOARD") == "firm"):
            self.layer.set_keyboard_mode(self.window, self.layer.KeyboardMode.ON_DEMAND)
        return False

    # What it is made of.

    def _bubble(self) -> Any:
        Gtk = self.Gtk
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.add_css_class("bubble")
        box.set_size_request(WIDTH, -1)
        top = Gtk.Box(spacing=8)
        self.line = Gtk.Label(xalign=0, wrap=True, hexpand=True, max_width_chars=1)
        self.line.add_css_class("line")
        top.append(self.line)
        self.shut = self._button("Close", self.fold, "flat")
        top.append(self.shut)
        box.append(top)
        self.chip = Gtk.Label(xalign=0, halign=Gtk.Align.START, ellipsize=3, max_width_chars=34)
        self.chip.add_css_class("chip")
        box.append(self.chip)
        self.words = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, accepts_tab=False)
        self.words.get_buffer().connect("changed", self._typed)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.words.add_controller(keys)
        self.field = Gtk.Box()
        self.field.add_css_class("words")
        self.words.set_hexpand(True)
        self.field.append(self.words)
        box.append(self.field)
        self.go_row = Gtk.Box(spacing=8, homogeneous=True)
        self.go_ask = self._button("Start, ask me", lambda: self.go(False), "main")
        self.go_away = self._button("Do it while I'm away", lambda: self.go(True))
        self.go_row.append(self.go_ask)
        self.go_row.append(self.go_away)
        box.append(self.go_row)
        self.note = Gtk.Label(xalign=0, wrap=True, hexpand=True, max_width_chars=1)
        self.note.add_css_class("quiet")
        box.append(self.note)
        row = Gtk.Box(spacing=6)
        self.mic = self._button("Speak", lambda: say("talk"))
        self.stop = self._button("Stop", lambda: say("stop"))
        self.full = self._button("Open Zoro", lambda: say("open"), "flat")
        self.hide = self._button("Hide me", lambda: say("off"), "flat")
        for part in (self.mic, self.stop, self.full, self.hide):
            row.append(part)
        box.append(row)
        self.bubble = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.CROSSFADE)
        self.bubble.set_transition_duration(140)
        self.bubble.set_child(box)
        self.bubble.set_visible(False)
        return self.bubble

    def _button(self, text: str, run: Any, *classes: str) -> Any:
        button = self.Gtk.Button(label=text)
        for name in classes:
            button.add_css_class(name)
        button.connect("clicked", lambda _: run())
        return button

    def _gestures(self) -> None:
        Gtk = self.Gtk
        # On the window, not on the character: the character moves, the window stands still.
        drag = Gtk.GestureDrag()
        start: list[float] = [0, 0]
        last: list[float] = [0, 0]  # Where on the screen the mouse was.
        mine = [False]  # Whether the press was on the character.
        small, was = [0, 0], [0, 0]  # The small window: its size and its distance to the corner.
        low = [0]  # How far above the lower edge the character stood.
        off: list[float] = [0, 0]  # How far the told place of the press was from the real one.

        def begin(_: Any, told_x: float, told_y: float) -> None:
            x, y = self._really(told_x, told_y)
            off[:] = [told_x - x, told_y - y]
            mine[0] = self.window.pick(x, y, Gtk.PickFlags.DEFAULT) is self.area
            if not mine[0]:
                drag.set_state(Gtk.EventSequenceState.DENIED)
                return
            start[:], was[:], low[0] = [x, y], self.corner, self.at[1]
            small[:] = [self.window.get_width(), self.window.get_height()]
            left, top = self._origin()
            last[:] = [left + x, top + y]

        def update(_: Any, dx: float, dy: float) -> None:
            if dx or dy:
                dx, dy = dx + off[0], dy + off[1]
            if not mine[0] or (self.held is None and math.hypot(dx, dy) <= 8):
                return
            if self.layer is None:
                surface = self.window.get_surface()
                surface.begin_move(drag.get_device(), 1, dx, dy, drag.get_current_event_time())
                return
            window = self.window
            if self.held is None:
                found, spot = window.compute_point(self.area, _point(*start))
                self.held = (spot.x, spot.y) if found else (SIZE / 2, SIZE / 2)
                self._place()  # From here on the window covers the screen.
            grown = window.get_width() >= min(self._screen()[0], 2 * WIDTH)
            if grown:
                self.room = window.get_width(), window.get_height()
            wide, high = self.room or self._screen()
            upper = high - was[1] - small[1] if was[1] >= 0 else high - low[0] - SIZE
            corner, told = (wide - was[0] - small[0], upper), (start[0] + dx, start[1] + dy)
            self.from_old = tracked(told, corner, (last[0], last[1]), (wide, high), self.from_old)
            aside = corner if self.from_old else (0, 0)
            last[:] = [told[0] + aside[0], told[1] + aside[1]]
            if not grown:
                return
            self.at = (
                round(wide - (last[0] - self.held[0]) - SIZE),
                round(high - (last[1] - self.held[1]) - SIZE),
            )
            self._place()

        def end(_: Any, dx: float, dy: float) -> None:
            if not mine[0]:
                return  # A denied press ends here too; it belongs to a button of the bubble.
            if dx or dy:
                dx, dy = dx + off[0], dy + off[1]
            if self.held is not None:
                self.held = None
                self._place()
                self.mouse = (start[0] + dx, start[1] + dy), (last[0], last[1])
                say("moved", right=self.at[0], bottom=self.at[1])
            elif math.hypot(dx, dy) <= 8:
                self.clicked()

        drag.connect("drag-begin", begin)
        drag.connect("drag-update", update)
        drag.connect("drag-end", end)
        self.window.add_controller(drag)

        def seen(_: Any, x: float, y: float) -> None:
            if self.held is not None or (self.mouse and math.dist(self.mouse[0], (x, y)) <= 0.5):
                return  # The same place told again, while the window changes: not a move.
            left, top = self._origin()
            if x > self.window.get_width() or y > self.window.get_height():
                left = top = 0  # Told late, from when the window covered the screen.
            self.mouse = (x, y), (left + x, top + y)

        over = Gtk.EventControllerMotion(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        over.connect("enter", seen)
        over.connect("motion", seen)
        self.window.add_controller(over)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self._followed)
        motion.connect("leave", lambda *_: self._followed(None, SIZE / 2, SIZE / 2))
        self.area.add_controller(motion)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._key)
        self.area.add_controller(keys)

    def _followed(self, _: Any, x: float, y: float) -> None:
        self.eyes = looking(x, y)
        self.area.queue_draw()

    # What the person does.

    def clicked(self) -> None:
        state = self.view.get("state")
        if state == "waiting":
            say("open")  # A question is answered in the window, never here.
        elif state in ("working", "thinking"):
            self.folded = not self.folded
            self.refresh()
        elif self.open:
            self.show(False)
        else:
            say("here")
            self.show(True)
            if self.view.get("voice") and state in ("idle", "done", "error", "sleeping"):
                say("talk")

    def fold(self) -> None:
        """While it works only the words go away; the work goes on."""
        self.folded = True
        self.show(False)

    def show(self, on: bool) -> None:
        self.open = on
        self.count_until = 0
        if not on:
            self.words.get_buffer().set_text("")
            if self.view.get("state") == "listening":
                say("hush")
        self._keyboard(on)
        self.refresh()

    def text(self) -> str:
        buffer = self.words.get_buffer()
        return str(buffer.get_text(*buffer.get_bounds(), False)).strip()

    def go(self, away: bool) -> None:
        text = self.text()
        if text:
            self.count_until = 0
            self.words.get_buffer().set_text("")
            self.open = self.folded = False
            self._keyboard(False)
            say("go", text=text, away=away)

    def _typed(self, *_: Any) -> None:
        if self.text() != self.count_for:
            self.count_until = 0  # The person is changing the words: nothing starts by itself.
        self._buttons()

    def _key(self, _: Any, key: int, _code: int, state: Any) -> bool:
        if key == self.Gdk.KEY_Escape:
            self.show(False)
            return True
        if key in (self.Gdk.KEY_Return, self.Gdk.KEY_KP_Enter):
            if state & self.Gdk.ModifierType.SHIFT_MASK:
                return False
            self.go(False)
            return True
        if self.count_until:
            self.count_until = 0
            self._buttons()
        return False

    # What the shell says.

    def update(self, view: dict[str, Any]) -> None:
        first = not self.view
        if first or view.get("look") != self.view.get("look"):
            look = view["look"]
            names = {name.replace("-", "_"): value for name, value in look.items()}
            self.css.load_from_string(CSS.format(**names))
        if first:
            self.at = tuple(view.get("at", self.at))
            self._place()
            self.window.present()
        before = self.view.get("state")
        self.view = view
        if view["state"] != before:
            self.began = time.monotonic()
            if view["state"] in ("waiting", "done", "error"):
                self.folded = False
        final = view.get("final")
        if final and final["id"] != self.seen_final:
            self.seen_final = final["id"]
            self.open = True
            self.words.grab_focus()  # Only here: heard words never take the keyboard away.
            self.words.get_buffer().set_text(final["text"])
            if final["confident"]:
                self.count_for, self.count_until = final["text"], time.monotonic() + COUNT_S
        elif view["state"] == "listening":
            self.open = True
        self.refresh()

    def refresh(self) -> None:
        view = self.view
        state, line = view.get("state", "idle"), view.get("line", "")
        busy = state in ("working", "thinking", "waiting")
        hearing = state == "listening"
        window = view.get("window")
        # While it works it says so in a small bubble; a click shows everything.
        told = (busy and bool(line)) or state in ("done", "error")
        told = told and not view.get("quiet")
        self.bubble.set_visible(self.open or (told and not self.folded))
        self.bubble.set_reveal_child(True)
        self._place()
        self.line.set_label(line or "What shall I do?")
        self.shut.set_visible(state != "waiting")
        self.chip.set_visible(self.open and not busy and window is not None)
        if window is not None:
            self.chip.set_label(f"In “{window['title'] or window['app']}”")
        self.field.set_visible(self.open and not busy)
        if hearing and view.get("words"):
            self.count_for = view["words"]
            self.words.get_buffer().set_text(view["words"])
        self.words.set_editable(not hearing)
        self.mic.set_visible(self.open and not busy and bool(view.get("voice")))
        self.mic.set_label("Done speaking" if hearing else "Speak")
        self.stop.set_visible(busy)
        self.full.set_visible(self.open or state in ("waiting", "done", "error"))
        self.full.set_label("Answer in Zoro" if state == "waiting" else "Open Zoro")
        self.full.set_css_classes(["main"] if state == "waiting" else ["flat"])
        self.hide.set_visible(self.open and not busy and not hearing)
        self._buttons()
        if state in MOVING or self.count_until:
            self._tick()
        self.area.queue_draw()

    def _buttons(self) -> None:
        view = self.view
        busy = view.get("state") in ("working", "thinking", "waiting", "listening")
        window = view.get("window")
        ready = self.open and not busy and bool(self.text())
        self.go_row.set_visible(ready)
        self.go_away.set_visible(bool(window and window["alone"]))
        left = self.count_until - time.monotonic()
        self.go_ask.set_label(f"Start, ask me · {math.ceil(left)}" if left > 0 else "Start, ask me")
        if not self.open or busy:
            note = view.get("note", "")
        elif not ready:
            note = f"Speak, or type and press Enter. Key: {view['key']}" if view.get("key") else ""
        elif window is None:
            note = "I ask before every change."
        elif window["alone"]:
            note = (
                "Away: I work in this app for up to 30 minutes. Sending, deleting and paying "
                "wait for you. Your model sees the window."
            )
        else:
            note = "In this app I ask before every step."
        self.note.set_label(note)
        self.note.set_visible(bool(note))

    # Movement: only while something happens.

    def _tick(self) -> None:
        if not self.ticking:
            self.ticking = self.GLib.timeout_add(33, self._step)

    def _step(self) -> bool:
        if self.count_until and time.monotonic() >= self.count_until:
            self.go(False)
        elif self.count_until:
            self._buttons()
        self.area.queue_draw()
        going = self.view.get("state") in MOVING or bool(self.count_until)
        if not going:
            self.ticking = 0
        return going

    def _blinks(self) -> None:
        def shut() -> bool:
            self.blink = True
            self.area.queue_draw()
            self.GLib.timeout_add(130, opened)
            return False

        def opened() -> bool:
            self.blink = False
            self.area.queue_draw()
            self._blinks()
            return False

        self.GLib.timeout_add(random.randint(3500, 8000), shut)

    def _draw(self, _: Any, cr: Any, width: int, height: int) -> None:
        if self.view:
            t = time.monotonic() - self.began
            more = (float(self.view.get("level") or 0), self.blink, self.eyes)
            draw(cr, min(width, height), self.view["look"], self.view["state"], t, more)


def main() -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, GLib, Gtk

    app = Gtk.Application(application_id=None, flags=Gio.ApplicationFlags.NON_UNIQUE)
    pets: list[Pet] = []

    def read() -> None:
        for line in sys.stdin:
            GLib.idle_add(heard, json.loads(line))
        GLib.idle_add(app.quit)  # The shell is gone.

    def heard(view: dict[str, Any]) -> bool:
        pets[0].update(view)
        return False

    def activate(_: Any) -> None:
        pets.append(Pet(app))
        app.hold()
        say("ready", layer=pets[0].layer is not None)
        threading.Thread(target=read, daemon=True).start()

    app.connect("activate", activate)
    return int(app.run([]))


if __name__ == "__main__":
    raise SystemExit(main())
