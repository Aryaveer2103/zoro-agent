"""Start time, idle memory and idle processor use of the real window, in a private desktop.

    .venv/bin/python scripts/measure_window.py [--runs 3] [--seconds 30]

The window has no model and no voice, and nothing is asked of it. Memory is PSS: shared pages are
divided between the programs that use them. Linux with sway only."""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))


def family() -> list[int]:
    """This process and everything it started."""
    parents = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                stat = (entry / "stat").read_text()
            except OSError:
                continue
            parents[int(entry.name)] = int(stat.rsplit(")", 1)[1].split()[1])
    found = [os.getpid()]
    for pid in found:
        found += [child for child, parent in parents.items() if parent == pid]
    return found


def memory_mb() -> float:
    total = 0
    for pid in family():
        try:
            text = Path(f"/proc/{pid}/smaps_rollup").read_text()
        except OSError:
            continue
        total += sum(int(line.split()[1]) for line in text.splitlines() if line.startswith("Pss:"))
    return total / 1024


def memory_parts() -> dict[str, float]:
    """The same memory by program: the largest first."""
    parts: dict[str, float] = {}
    for pid in family():
        try:
            name = Path(f"/proc/{pid}/comm").read_text().strip()
            text = Path(f"/proc/{pid}/smaps_rollup").read_text()
        except OSError:
            continue
        used = sum(int(line.split()[1]) for line in text.splitlines() if line.startswith("Pss:"))
        parts[name] = parts.get(name, 0) + used / 1024
    return {k: round(v) for k, v in sorted(parts.items(), key=lambda i: -i[1])}


def processor_s() -> float:
    ticks = 0
    for pid in family():
        try:
            fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        except OSError:
            continue
        ticks += int(fields[11]) + int(fields[12])
    return ticks / os.sysconf("SC_CLK_TCK")


def inside(seconds: float) -> None:
    began = time.time() - (time.clock_gettime(time.CLOCK_BOOTTIME) - _started_after_boot())
    report: dict[str, Any] = {}

    def watch() -> None:
        while (
            '"pid"'
            not in subprocess.run(
                ["swaymsg", "-t", "get_tree"], capture_output=True, text=True
            ).stdout
        ):
            time.sleep(0.02)
        report["shown_s"] = round(time.time() - began, 2)
        time.sleep(10)  # Let it settle.
        before = processor_s()
        time.sleep(seconds)
        report["cpu_percent"] = round((processor_s() - before) / seconds * 100, 2)
        report["memory_mb"] = round(memory_mb())
        report["parts_mb"] = memory_parts()
        print("REPORT " + json.dumps(report), flush=True)
        import webview

        webview.windows[0].run_js("window.pywebview.api.quit()")

    threading.Thread(target=watch, daemon=True).start()
    from zoro.shell import app

    sys.argv = ["zoro-shell", "--no-voice"]
    app.main()


def _started_after_boot() -> float:
    fields = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()
    return int(fields[19]) / os.sysconf("SC_CLK_TCK")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return inside(args.seconds)
    import private_desktop

    rows = []
    for _ in range(args.runs):
        with tempfile.TemporaryDirectory(prefix="zoro-window-") as name:
            command = [sys.executable, str(Path(__file__).resolve()), "--inside"]
            done = private_desktop.run(
                Path(name),
                [*command, "--seconds", str(args.seconds)],
                timeout=args.seconds + 60,
                extra={"LOCALAPPDATA": str(Path(name) / "data")},
            )
            line = [x for x in done.stdout.splitlines() if x.startswith("REPORT ")]
            if not line:
                raise SystemExit(done.stderr[-2000:])
            rows.append(json.loads(line[0][7:]))
            print(rows[-1])
    for key in (k for k in rows[0] if k != "parts_mb"):
        print(f"median {key}: {statistics.median(row[key] for row in rows)}")


if __name__ == "__main__":
    main()
