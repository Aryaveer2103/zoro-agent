"""The real widget with a real mouse and keyboard, in a private desktop (see private_desktop.py).

Prints one JSON line: what the widget reported after each thing a person did."""

import json
import subprocess
import sys
import time
from pathlib import Path

from zoro.desktop.wayland import Mouse, click, drag
from zoro.shell.palette import scheme
from zoro.shell.pet_panel import PetProcess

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
    pet.close()
    until("ended")
    report["ended"] = pet._process.poll() is not None
    mouse.close()
    print(json.dumps(report))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
