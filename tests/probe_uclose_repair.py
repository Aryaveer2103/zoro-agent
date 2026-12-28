"""Retain repeated inherited fixture outcomes, exact journal samples and focus returns.

Runs unchanged tests in fresh child interpreters and disposable basetemp folders.
Diagnostic hooks record existing returned values; no retries or assertion changes.
"""

import argparse
import inspect
import json
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def worker(kind, report, basetemp):
    rows = []
    effects = []
    restore = None
    if kind == "journal":
        original = statistics.median

        def median(values):
            result = original(values)
            frame = inspect.currentframe().f_back
            if frame.f_code.co_name == "timed" and frame.f_code.co_filename.endswith(
                "test_journal_retention.py"
            ):
                rows.append({"samples_seconds": list(values), "median_seconds": result})
            return result

        statistics.median = median

        def restore():
            statistics.median = original

        args = [
            "tests/test_journal_retention.py",
            "-k",
            "begin_latency_flat_at_10_and_1000_operations",
        ]
    else:
        from zoro.desktop import win32

        original = win32.foreground

        def foreground():
            result = original()
            frame = inspect.currentframe().f_back
            if len(rows) < 256:
                rows.append(
                    {
                        "at": time.monotonic(),
                        "hwnd": result,
                        "caller": frame.f_code.co_name,
                        "line": frame.f_lineno,
                    }
                )
            return result

        win32.foreground = foreground

        def restore():
            win32.foreground = original

        args = [
            "-m",
            "windows_desktop",
            "tests/test_desktop_real.py",
            "-k",
            "keys_and_the_input_fallback_need_the_exact_focused_element",
        ]

    class Probe:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):
            outcome = yield
            result = outcome.get_result()
            if kind == "focus" and result.when == "call":
                app = item.funcargs.get("app")
                if app:
                    state = app.state()
                    effects.append(
                        {
                            "outcome": result.outcome,
                            "fixture_hwnd": app.hwnd,
                            "name": state["name"],
                            "drawn": state["drawn"],
                        }
                    )

    try:
        code = pytest.main(
            [
                "-q",
                "-p",
                "no:cacheprovider",
                "--tb=short",
                "-r",
                "a",
                "--basetemp",
                basetemp,
                *args,
            ],
            plugins=[Probe()],
        )
    finally:
        restore()
    report.write_text(
        json.dumps({"exit": int(code), "kind": kind, "records": rows, "effects": effects}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    return int(code)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=["focus", "journal"])
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--basetemp")
    args = parser.parse_args()
    if args.worker:
        return worker(args.kind, args.report, args.basetemp)
    if not 1 <= args.repeats <= 5:
        parser.error("repeats must be 1..5")
    results = []
    with tempfile.TemporaryDirectory(prefix="uclose-inherited-probe-") as folder:
        for repeat in range(args.repeats):
            record = Path(folder) / f"result-{repeat}.json"
            done = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    args.kind,
                    "--worker",
                    "--report",
                    str(record),
                    "--basetemp",
                    str(Path(folder) / f"fixtures-{repeat}"),
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=600,
            )
            row = json.loads(record.read_text()) if record.is_file() else {}
            results.append(
                row
                | {
                    "repeat": repeat + 1,
                    "exit": done.returncode,
                    "stdout": done.stdout,
                    "stderr": done.stderr,
                }
            )
            print(f"{args.kind} repeat {repeat + 1}: exit {done.returncode}", flush=True)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return 1 if any(r["exit"] for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
