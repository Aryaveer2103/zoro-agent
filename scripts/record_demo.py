"""Record the README demo: the real window, a real model, throwaway files.

    .venv/bin/python scripts/record_demo.py OUTPUT_FOLDER [--model groq:openai/gpt-oss-20b]

One task three times over: done once by the model, repeated for new files by the shortcut that Zoro
kept (no model), and taken back with one click (D187).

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

NEW = ("invoice-april.pdf", "beach.jpg", "concert.mp3", "letter.docx", "map.png")


def inside(folder: Path, model: str) -> None:
    """Runs in the private desktop."""
    os.environ["DBUS_SESSION_BUS_ADDRESS"] = os.environ["ZORO_DEMO_KEYRING_BUS"]
    if model.startswith("claude-code:"):  # The person's own program, where it is installed.
        for name in ("CONFIG", "DATA", "CACHE", "STATE"):  # Everything of Zoro and GTK stays here.
            os.environ[f"XDG_{name}_HOME"] = str(folder / "home" / name.lower())
        os.environ["HOME"] = os.environ["ZORO_DEMO_HOME"]
        os.environ["PATH"] += os.pathsep + os.environ["ZORO_DEMO_HOME"] + "/.local/bin"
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
            window.run_js(f"document.querySelector({json.dumps(selector)}).click(); null")

        def wait(what: str, seconds: float) -> bool:
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                asked = view.get("approval") is not None
                ended = view.get("running") is False and not asked
                if ended or (asked and what != "done"):
                    return True
                time.sleep(0.1)
            return False

        def task(name: str) -> None:
            window.run_js("document.getElementById('command').focus()")
            subprocess.run(["wtype", "-d", "22", GOAL])
            time.sleep(0.6)
            mark(f"{name} sent")
            before = (view.get("result") or {}).get("receipt")
            press("#send")
            end = time.monotonic() + 10  # Until it has begun, or is over already.
            while (
                time.monotonic() < end and not view.get("running") and view.get("approval") is None
            ):
                if (view.get("result") or {}).get("receipt") not in (None, before):
                    break
                time.sleep(0.05)
            for _ in range(6):  # At most six questions; every one is shown before the answer.
                if not wait("question or end", 150) or view.get("approval") is None:
                    break
                mark(f"{name} question")
                time.sleep(2.5)
                subprocess.run(["wtype", "-M", "ctrl", "-k", "Return", "-m", "ctrl"])
                time.sleep(0.5)
            wait("done", 120)
            mark(f"{name} done")
            mark("files: " + ", ".join(tree(folder / "Downloads")))
            receipt = (view.get("result") or {}).get("receipt") or {}
            spent = {k: receipt.get(k) for k in ("seconds", "waited", "model_calls", "tokens")}
            mark(f"{name} spent: {json.dumps(spent)}")

        try:
            end = time.monotonic() + 60
            while not view.get("ready") and time.monotonic() < end:
                time.sleep(0.2)
            time.sleep(1)
            threading.Thread(target=record, daemon=True).start()
            time.sleep(1.5)
            task("first")
            time.sleep(3)
            subprocess.run(["wtype", "-M", "ctrl", "2", "-m", "ctrl"])
            time.sleep(0.7)
            press("#memory-tabs button:nth-child(2)")
            time.sleep(1)
            mark("offer")
            press("#skill-offer-review")
            time.sleep(3.5)
            subprocess.run(["wtype", "-M", "ctrl", "-k", "Return", "-m", "ctrl"])
            time.sleep(1.5)
            mark("saved")
            for name in NEW:
                (folder / "Downloads" / name).write_bytes(b"example")
            mark("files: " + ", ".join(tree(folder / "Downloads")))
            subprocess.run(["wtype", "-M", "ctrl", "1", "-m", "ctrl"])
            time.sleep(1)
            task("second")
            time.sleep(4)
            mark("take back")
            window.run_js("(document.getElementById('rewind') || {click() {}}).click()")
            time.sleep(4)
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
            "ZORO_DEMO_HOME": str(Path.home()),
            "ZORO_DEMO_KEYRING_BUS": os.environ["DBUS_SESSION_BUS_ADDRESS"],
            "LOCALAPPDATA": str(folder / "data"),
            "PLAYWRIGHT_BROWSERS_PATH": str(Path.home() / ".cache/ms-playwright"),
        },
    )
    print(done.returncode, done.stdout[-2000:], done.stderr[-3000:])


if __name__ == "__main__":
    main()
