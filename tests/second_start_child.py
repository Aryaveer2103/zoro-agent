"""Runs inside a private Hyprland (test_second_start.py): the real shell, opened again and again."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from zoro.desktop.compositor import detect

# The same program as another version, or as one from before the new words (alpha.8 and older).
START = """
import sys
from zoro.shell import app, second_start
from zoro.shell.unix_instance import UnixSingleInstance
kind = sys.argv.pop(1)
if kind != "now":
    app.VERSION = second_start.VERSION = "1.0.0-alpha.0"
if kind == "older":
    serve = UnixSingleInstance.serve
    known = ("toggle", "quick", "voice", "stop")
    UnixSingleInstance.serve = lambda self, words: serve(self, {w: words[w] for w in known})
app.main()
"""


def press(name: str) -> bool:
    """Press a button of the question by its name, as a screen reader does."""
    import gi

    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi

    def look(node: Any, depth: int) -> bool:
        if node is None or depth > 8:
            return False
        if node.get_name() == name and node.get_role() == Atspi.Role.PUSH_BUTTON:
            return bool(node.do_action(0))
        return any(
            look(node.get_child_at_index(i), depth + 1) for i in range(node.get_child_count())
        )

    return look(Atspi.get_desktop(0), 0)


def main(folder: Path) -> None:
    here = detect()
    report: dict[str, object] = {}
    errors = open(folder / "shell.txt", "ab")  # noqa: SIM115 - Shared by every start.

    def start(kind: str) -> subprocess.Popen[bytes]:
        command = [sys.executable, "-c", START, kind, "--no-voice"]
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=errors, stderr=errors)

    def windows() -> list[int]:
        return [int(row["pid"]) for row in here._json("clients") if row.get("mapped", True)]

    def wait(condition, seconds: float = 25) -> bool:  # type: ignore[no-untyped-def]
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return True
            time.sleep(0.1)
        return False

    def close(pid: int) -> bool:
        address = next(r["address"] for r in here._json("clients") if r["pid"] == pid)
        for word in (f'eval hl.dispatch(hl.dsp.window.close("address:{address}"))',):
            here._ask(word)
        if not wait(lambda: pid not in windows(), 3):
            here._ask(f"dispatch closewindow address:{address}")
        return wait(lambda: pid not in windows(), 5)

    first = start("now")
    report["opened"] = wait(lambda: first.pid in windows())
    time.sleep(1.5)
    report["closed_but_running"] = close(first.pid) and first.poll() is None
    second = start("now")
    report["opened_again"] = [second.wait(30), wait(lambda: first.pid in windows())]
    report["same_process"] = first.poll() is None
    first.terminate()
    first.wait(20)

    old = start("before")
    assert wait(lambda: old.pid in windows())
    time.sleep(1.5)
    close(old.pid)
    new = start("now")
    report["update_takes_over"] = wait(lambda: new.pid in windows())
    report["old_one_ended"] = wait(lambda: old.poll() is not None, 5)
    new.terminate()
    new.wait(20)

    older = start("older")
    assert wait(lambda: older.pid in windows())
    time.sleep(1.5)
    close(older.pid)
    new = start("now")
    assert wait(lambda: new.pid in windows())  # The question.
    time.sleep(0.5)
    subprocess.run(["grim", str(folder / "question.png")], check=False)
    assert wait(lambda: press("Cancel"), 5)
    report["older_cancel_keeps_it"] = [new.wait(10), older.poll() is None]
    new = start("now")
    assert wait(lambda: new.pid in windows())
    time.sleep(0.5)
    assert wait(lambda: press("Close it and open"), 5)
    report["older_one_ended"] = wait(lambda: older.poll() is not None, 20)
    report["older_yes_takes_over"] = wait(lambda: new.pid in windows())
    new.terminate()
    new.wait(20)
    print("REPORT " + json.dumps(report), flush=True)


if __name__ == "__main__":
    os.environ.pop("ZORO_API_KEY", None)
    main(Path(sys.argv[1]))
