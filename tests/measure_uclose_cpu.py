"""Part A headless Chromium process CPU proxy; never proves focused WebView2 target.

No models, network, GUI acceptance or extra dependency. CDP enumerates the
dedicated browser's processes. Windows GetProcessTimes supplies kernel+user
counters and process creation identity; nonmonotonic/incomplete samples are invalid.
"""

import argparse
import json
import os
import platform
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright
from ui_harness import STUB, UI, base_view


def counters(session):
    rows = {}
    for process in session.send("SystemInfo.getProcessInfo")["processInfo"]:
        cpu, created = windows_cpu(process["id"]) if os.name == "nt" else (process["cpuTime"], 0)
        rows[process["id"]] = (process["type"], cpu, created)
    return rows


def windows_cpu(pid):
    """GetProcessTimes: monotonic kernel+user seconds and process creation identity."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        created, exited, system, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel.GetProcessTimes(handle, created, exited, system, user):
            raise ctypes.WinError(ctypes.get_last_error())

        def ticks(value):
            return (value.dwHighDateTime << 32) | value.dwLowDateTime

        return (ticks(system) + ticks(user)) / 10_000_000, ticks(created)
    finally:
        kernel.CloseHandle(handle)


def valid_counters(before, after):
    return (
        bool(before)
        and before.keys() == after.keys()
        and all(
            after[pid][0] == before[pid][0]
            and after[pid][2] == before[pid][2]
            and after[pid][1] >= before[pid][1]
            for pid in before
        )
    )


def measure(ui, seconds, warmup, repeats):
    rows = []
    with sync_playwright() as playwright:
        for repeat in range(repeats):
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 960, "height": 680})
                page.add_init_script(STUB)
                page.goto((ui / "index.html").resolve().as_uri())
                page.evaluate("v => window.__zoro.setView(v)", base_view())
                page.click("body", position={"x": 900, "y": 300})
                page.evaluate("""() => {
                  window.focusLosses = 0;
                  window.addEventListener('blur', () => window.focusLosses++);
                }""")
                time.sleep(warmup)
                focused = page.evaluate("document.hasFocus() && !document.hidden")
                session = browser.new_browser_cdp_session()
                before = counters(session)
                start, host = time.perf_counter(), time.process_time()
                time.sleep(seconds)
                host_cpu = time.process_time() - host
                wall = time.perf_counter() - start
                after = counters(session)
                cpu = sum(after[pid][1] - before[pid][1] for pid in before.keys() & after.keys())
                rows.append(
                    {
                        "repeat": repeat + 1,
                        "wall_seconds": wall,
                        "cpu_seconds": cpu,
                        "chromium_one_core_percent": 100 * cpu / wall,
                        "chromium_total_machine_percent": 100 * cpu / wall / os.cpu_count(),
                        "sampler_python_one_core_percent": 100 * host_cpu / wall,
                        "processes_start": before,
                        "processes_end": after,
                        "process_set_stable": before.keys() == after.keys(),
                        "counter_sample_valid": valid_counters(before, after),
                        "page_focused_start": focused,
                        "page_focused_end": page.evaluate(
                            "document.hasFocus() && !document.hidden"
                        ),
                        "focus_losses": page.evaluate("window.focusLosses"),
                        "pose": page.get_attribute("#voice-figure", "data-state"),
                        "animations_at_end": page.evaluate("document.getAnimations().length"),
                        "browser_version": browser.version,
                    }
                )
                print(f"{ui}: repeat {repeat + 1}: {100 * cpu / wall:.3f}% of one core", flush=True)
                session.detach()
            finally:
                browser.close()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--baseline-head", help="Extract only tracked UI files from this Git revision"
    )
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--warmup", type=float, default=25)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if not (1 <= args.repeats <= 10 and 1 <= args.seconds <= 300 and 20 <= args.warmup <= 60):
        parser.error("repeats 1..10, seconds 1..300, warmup 20..60")
    report = {
        "label": "VERIFIED headless proxy; focused WebView2 NOT YET MEASURED",
        "platform": platform.platform(),
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "settings": vars(args) | {"report": str(args.report)},
        "scope": (
            "All processes of dedicated Chromium browser via CDP; excludes Node driver "
            "and host Python. Python reported separately."
        ),
        "units": (
            "100% one_core = one logical core fully used; total_machine = one_core/logical_cpus"
        ),
        "target": "Focused owner window <0.5%; no target verdict from this proxy",
        "cpu_counter": (
            "Windows GetProcessTimes kernel+user seconds, creation-time identity"
            if os.name == "nt"
            else "CDP cumulative CPU; nonmonotonic samples invalid"
        ),
    }
    with tempfile.TemporaryDirectory(prefix="zoro-uclose-baseline-") as directory:
        if args.baseline_head:
            files = subprocess.run(
                ["git", "ls-tree", "-r", "--name-only", args.baseline_head, "src/zoro/shell/ui"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.splitlines()
            baseline = Path(directory)
            for name in files:
                relative = Path(name).relative_to("src/zoro/shell/ui")
                target = baseline / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(
                    subprocess.run(
                        ["git", "show", args.baseline_head + ":" + name],
                        capture_output=True,
                        check=True,
                    ).stdout
                )
            report["baseline"] = measure(baseline, args.seconds, args.warmup, args.repeats)
        report["after"] = measure(UI, args.seconds, args.warmup, args.repeats)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
