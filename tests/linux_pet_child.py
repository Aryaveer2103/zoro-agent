"""The real widget with a real mouse and keyboard, in a private desktop (see private_desktop.py).

Prints one JSON line: what the widget reported after each thing a person did."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from zoro.desktop.wayland import Mouse, click, drag
from zoro.shell.palette import scheme
from zoro.shell.pet_panel import PetProcess

BAR_LIB = "libgtk4-layer-shell.so.0"
# A bar along the upper edge, as on most of these desktops: it takes its place from every other.
BAR = """
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gtk, Gtk4LayerShell as L
def start(app):
    w = Gtk.ApplicationWindow(application=app, title="bar")
    L.init_for_window(w)
    for edge in (L.Edge.TOP, L.Edge.LEFT, L.Edge.RIGHT):
        L.set_anchor(w, edge, True)
    w.set_child(Gtk.Label(label="bar", height_request=30))
    L.auto_exclusive_zone_enable(w); w.present()
app = Gtk.Application(); app.connect("activate", start); app.run([])
"""
HERE = (1280 - 28 - 46, 800 - 28 - 46)  # The middle of the character in the corner.


def look() -> dict[str, str]:
    colours = scheme("zoro", True)
    plain = ("line", "text", "accent", "surface")
    return {
        **{name: colours[name] for name in plain},
        "surface2": colours["surface-2"],
        "surface3": colours["surface-3"],
        "accent-text": colours["accent-text"],
        "text2": colours["text-2"],
        "ink": colours["accent-ink"],
        "soft": colours["accent-soft"],
    }


def main(folder: Path) -> None:
    heard, report = [], {}
    view = {
        "state": "idle", "line": "", "level": 0, "words": "", "final": None, "voice": True,
        "key": "Super+Alt+Z", "note": "", "look": look(), "at": [28, 28],
        "window": {"title": "Quarterly review.odp", "app": "soffice.bin", "alone": True},
    }  # fmt: skip
    bar = subprocess.Popen(
        ["/usr/bin/python3", "-c", BAR], env={**os.environ, "LD_PRELOAD": BAR_LIB}
    )
    pet = PetProcess(heard.append)

    def show(**changes) -> None:
        view.update(changes)
        pet.send(json.dumps(view))
        time.sleep(0.5)

    def until(what: str, limit: float = 6.0) -> bool:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if any(message["do"] == what for message in heard):
                return True
            time.sleep(0.05)
        return False

    def did(name: str) -> None:
        report[name] = list(heard)
        subprocess.run(["grim", str(folder / f"{name}.png")], check=False, capture_output=True)
        heard.clear()

    report["started"] = until("ready")
    heard.clear()
    show()
    time.sleep(0.5)
    mouse = Mouse((0, 0, 1280, 800), lambda: None)
    click(mouse, *HERE, lambda: True)
    until("talk")
    did("click")
    show(state="listening", line="I'm listening", words="Finish this")
    said = {"id": 1, "text": "Finish this presentation", "confident": False}
    show(state="idle", line="", words="", final=said)
    time.sleep(3.5)
    did("unsure")  # Nothing may start by itself.
    subprocess.run(["wtype", " with a summary"], check=False)
    time.sleep(0.3)
    subprocess.run(["wtype", "-k", "Return"], check=False)
    until("go")
    did("typed")
    sure = {"id": 2, "text": "Make the titles bold", "confident": True}
    show(final=sure)
    until("go", 5)
    did("sure")
    show(state="working", line="Making the titles bold", final=None)
    show(state="waiting", line="I need your answer.")
    click(mouse, *HERE, lambda: True)
    until("open")
    did("waiting")
    show(state="idle", line="")
    drag(mouse, HERE, (HERE[0] - 300, HERE[1] - 200), lambda: True)
    until("moved")
    did("dragged")
    # The computer is busy: the widget hears of the mouse late, and of much at once.
    x, y = HERE[0] - 300, HERE[1] - 200
    mouse.move(x + 1, y)
    mouse.move(x, y)
    mouse.button("left", True)
    for step in range(1, 61):
        if step in (4, 34):
            pet._process.send_signal(signal.SIGSTOP)
        mouse.move(x - 5 * step, y - 4 * step)
        time.sleep(0.008)
        if step in (28, 50):
            pet._process.send_signal(signal.SIGCONT)
    time.sleep(0.3)
    drag_on = [(x - 300 + 8 * step, y - 240 + 6 * step) for step in range(1, 41)]
    for place in drag_on:
        mouse.move(*place)
        time.sleep(0.008)
    mouse.button("left", False)
    until("moved")
    did("busy")
    time.sleep(0.8)
    for down in (True, False):  # Where it was dropped, without moving the mouse in between.
        mouse.button("left", down)
        time.sleep(0.07)
    until("here", 3)
    did("again")
    time.sleep(0.8)
    for down in (True, False):  # And once more: the bubble has opened above it, so it closes.
        mouse.button("left", down)
        time.sleep(0.07)
    time.sleep(0.6)
    did("closed")
    for down in (True, False):
        mouse.button("left", down)
        time.sleep(0.07)
    until("here", 3)
    did("opened")
    pet.close()
    until("ended")
    report["ended"] = pet._process.poll() is not None
    mouse.close()
    bar.kill()
    print(json.dumps(report))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
