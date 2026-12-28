"""Record the README demo: the real window, a real model, throwaway files.

    .venv/bin/python scripts/record_demo.py OUTPUT_FOLDER [--model groq:openai/gpt-oss-20b]

Everything runs in a private headless desktop (tests/private_desktop.py) with its own home and
data folder. Only the model key comes from the person's own keyring: Zoro reads it itself, and this
script never sees it. Voice, desktop control and notifications are off. Linux only."""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

GOAL = "Sort the files in this folder into folders by type: Documents, Music and Pictures"
FILES = {
    "invoice-march.pdf": b"%PDF-1.4 example",
    "holiday.jpg": b"example picture",
    "meeting-notes.txt": b"Example notes",
    "song.mp3": b"example music",
    "garden.png": b"example picture",
    "report.docx": b"example document",
}


def inside(folder: Path, model: str) -> None:
    """Runs in the private desktop."""
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = os.environ["ZORO_DEMO_KEYRING_BUS"]
    import webview

    import zoro.shell.app as app
    from zoro.shell.events import EventLog

    async def silent(*args: object, **kwargs: object) -> bool:
        return False

    app.notify = silent  # type: ignore[assignment]
    frames = folder / "frames"
    frames.mkdir()
    view: dict[str, Any] = {}
    publish = EventLog.publish

    def seen(self: EventLog, next_view: dict[str, Any]) -> None:
        view.update(next_view)
        publish(self, next_view)

    EventLog.publish = seen  # type: ignore[method-assign]
    stop = threading.Event()
    started = time.monotonic()
    marks: list[tuple[float, str]] = []

    def mark(text: str) -> None:
        marks.append((round(time.monotonic() - started, 2), text))

    def record() -> None:
        while not stop.is_set():
            at = time.monotonic() - started
            subprocess.run(["grim", "-t", "jpeg", "-q", "92", f"{frames}/{at:09.3f}.jpg"])
            stop.wait(max(0.0, 0.1 - (time.monotonic() - started - at)))

    def drive() -> None:
        while not webview.windows:
            time.sleep(0.1)
        window = webview.windows[0]
        window.events.loaded.wait(30)

        def press(selector: str) -> None:
            window.run_js(f"document.querySelector({json.dumps(selector)}).click()")

        def wait(what: str, seconds: float) -> bool:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                asked = view.get("approval") is not None
                ended = view.get("running") is False and not asked
                if ended or (asked and what != "done"):
                    return True
                time.sleep(0.1)
            return False

        try:
            end = time.monotonic() + 60
            while not view.get("ready") and time.monotonic() < end:
                time.sleep(0.2)
            time.sleep(1)
            threading.Thread(target=record, daemon=True).start()
            time.sleep(1.5)
            window.run_js("document.getElementById('command').focus()")
            subprocess.run(["wtype", "-d", "28", GOAL])
            time.sleep(0.8)
            mark("sent")
            press("#send")
            time.sleep(1.5)
            for _ in range(6):  # At most six questions; every one is shown before the answer.
                if not wait("question or end", 150) or view.get("approval") is None:
                    break
                mark("question")
                time.sleep(3.5)
                subprocess.run(["wtype", "-M", "ctrl", "-k", "Return", "-m", "ctrl"])
                time.sleep(1)
            wait("done", 120)
            mark("done")
            mark("files: " + ", ".join(tree(folder / "Downloads")))
            time.sleep(6)
            window.run_js("(document.getElementById('rewind') || {click() {}}).click()")
            mark("take back")
            time.sleep(2)
            if view.get("approval") is not None:
                mark("question")
                time.sleep(3)
                subprocess.run(["wtype", "-M", "ctrl", "-k", "Return", "-m", "ctrl"])
            time.sleep(5)
            mark("files: " + ", ".join(tree(folder / "Downloads")))
        finally:
            stop.set()
            (folder / "marks.json").write_text(json.dumps(marks, indent=1))
            window.run_js("window.pywebview.api.quit()")

    from zoro.persona.settings import Companion, save, settings_path

    settings_path().parent.mkdir(parents=True)
    save(settings_path(), Companion(onboarded=True, theme="dark"))
    threading.Thread(target=drive, daemon=True).start()
    sys.argv = ["zoro-shell", "--model", model, "--no-voice"]
    sys.argv += ["--workspace-root", str(folder / "Downloads")]
    sys.argv += ["--workspace-write-root", str(folder / "Downloads")]
    app.main()


def tree(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*") if p.is_file())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--model", default="groq:openai/gpt-oss-20b")
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return inside(args.folder, args.model)
    import private_desktop

    folder = args.folder.resolve()
    (folder / "Downloads").mkdir(parents=True)
    for name, content in FILES.items():
        (folder / "Downloads" / name).write_bytes(content)
    done = private_desktop.run(
        folder,
        [sys.executable, str(Path(__file__).resolve()), str(folder), "--inside"]
        + ["--model", args.model],
        timeout=420,
        floating=True,
        extra={
            "ZORO_DEMO_KEYRING_BUS": os.environ["DBUS_SESSION_BUS_ADDRESS"],
            "LOCALAPPDATA": str(folder / "data"),
            "PLAYWRIGHT_BROWSERS_PATH": str(Path.home() / ".cache/ms-playwright"),
        },
    )
    print(done.returncode, done.stdout[-2000:], done.stderr[-3000:])


if __name__ == "__main__":
    main()
