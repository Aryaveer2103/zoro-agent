"""Phase T OWNER command: real focused shell process-tree idle CPU, no model calls.

Attach only to an owner-started WebView2 on localhost CDP; never launches a model,
closes the owner's window or changes its task state. Start the shell with --no-voice,
show it and click the composer. See UCLOSE_REPORT.md for the exact commands.
"""

import argparse
import json
import os
import platform
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from measure_uclose_cpu import valid_counters
from playwright.sync_api import Error, sync_playwright


def stop_observing(page):
    try:
        page.evaluate("""() => {
          window.ucloseProbe.abort();
          delete window.ucloseProbe;
          delete window.ucloseFocusLosses;
          delete window.ucloseActivities;
        }""")
    except Error:
        # The page may have closed during a failed/cancelled owner run.
        print("Focus observer cleanup could not reach the closed/disconnected page")


def snapshot(root_pid):
    """Cumulative kernel+user seconds; process IDs/parents only, no command lines."""
    script = """
      $rows = @(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId)
      $ids = [System.Collections.Generic.HashSet[int]]::new()
      [void]$ids.Add(ROOT_PID)
      do {
        $changed = $false
        foreach ($row in $rows) {
          if ($ids.Contains([int]$row.ParentProcessId) -and $ids.Add([int]$row.ProcessId)) {
            $changed = $true
          }
        }
      } while ($changed)
      $data = @{}
      foreach ($id in $ids) {
        $process = Get-Process -Id $id -ErrorAction Stop
        $data[[string]$id] = @{
          name=$process.ProcessName;cpu=$process.TotalProcessorTime.TotalSeconds
          created=$process.StartTime.ToUniversalTime().Ticks
        }
      }
      ConvertTo-Json -InputObject $data -Compress
    """.replace("ROOT_PID", str(int(root_pid)))
    started = time.perf_counter()
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    ended = time.perf_counter()
    return json.loads(done.stdout), (started + ended) / 2, ended - started


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shell-pid", type=int, required=True)
    parser.add_argument("--cdp-url", default="http://127.0.0.1:9223")
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmup", type=float, default=25)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    url = urlsplit(args.cdp_url)
    if (
        os.name != "nt"
        or args.shell_pid <= 0
        or url.scheme != "http"
        or url.hostname != "127.0.0.1"
        or not url.port
        or url.path not in ("", "/")
        or url.username
        or url.password
        or url.query
        or url.fragment
    ):
        parser.error("Windows, positive shell PID and localhost-only CDP URL required")
    if not (1 <= args.repeats <= 10 and 30 <= args.seconds <= 300 and 20 <= args.warmup <= 60):
        parser.error("repeats 1..10, seconds 30..300, warmup 20..60")
    report = {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "logical_cpus": os.cpu_count(),
        "target_one_core_percent": 0.5,
        "scope": (
            "Owner shell Python and ALL descendants, including WebView2, warm Chromium and Node"
        ),
        "settings": vars(args) | {"report": str(args.report)},
        "samples": [],
    }
    with sync_playwright() as playwright, ExitStack() as cleanup:
        browser = playwright.chromium.connect_over_cdp(args.cdp_url)
        pages = [
            page
            for context in browser.contexts
            for page in context.pages
            if page.url.endswith("/shell/ui/index.html")
        ]
        if len(pages) != 1:
            raise RuntimeError("Expected one production Zoro shell page; no window is closed")
        page = pages[0]
        # Reject wrong PID/CDP pairing: the connected browser must belong to this process tree.
        tree, _, _ = snapshot(args.shell_pid)
        cdp = browser.new_browser_cdp_session()
        cleanup.callback(cdp.detach)
        pids = {str(p["id"]) for p in cdp.send("SystemInfo.getProcessInfo")["processInfo"]}
        if not pids <= tree.keys():
            raise RuntimeError("CDP process IDs are outside the selected shell tree")
        page.evaluate("""() => {
          if (window.ucloseProbe) window.ucloseProbe.abort();
          window.ucloseProbe = new AbortController();
          window.ucloseFocusLosses = 0;
          window.ucloseActivities = 0;
          window.addEventListener('blur', () => window.ucloseFocusLosses++,
                                  {signal: window.ucloseProbe.signal});
          for (const event of ['keydown', 'mousedown', 'input', 'wheel']) {
            document.addEventListener(event, () => window.ucloseActivities++,
              {signal: window.ucloseProbe.signal, capture: true, passive: true});
          }
        }""")
        cleanup.callback(stop_observing, page)
        for repeat in range(args.repeats):
            time.sleep(args.warmup)
            start_view = page.evaluate("""() => ({
              focused: document.hasFocus() && !document.hidden,
              idle: document.getElementById('cancel').disabled,
              state: document.getElementById('voice-figure').dataset.state,
              activity: window.ucloseActivities,
              losses: window.ucloseFocusLosses
            })""")
            before, begin, overhead_before = snapshot(args.shell_pid)
            time.sleep(args.seconds)
            after, end, overhead_after = snapshot(args.shell_pid)
            end_view = page.evaluate("""() => ({
              focused: document.hasFocus() && !document.hidden,
              idle: document.getElementById('cancel').disabled,
              state: document.getElementById('voice-figure').dataset.state,
              activity: window.ucloseActivities,
              losses: window.ucloseFocusLosses
            })""")
            stable = valid_counters(
                {pid: (p["name"], p["cpu"], p["created"]) for pid, p in before.items()},
                {pid: (p["name"], p["cpu"], p["created"]) for pid, p in after.items()},
            )
            seconds = sum(
                after[pid]["cpu"] - before[pid]["cpu"] for pid in before.keys() & after.keys()
            )
            one_core = 100 * seconds / (end - begin)
            valid = (
                stable
                and start_view["focused"]
                and end_view["focused"]
                and start_view["idle"]
                and end_view["idle"]
                and start_view["state"] == end_view["state"] == "sleeping"
                and start_view["losses"] == end_view["losses"]
                and start_view["activity"] == end_view["activity"]
            )
            report["samples"].append(
                {
                    "repeat": repeat + 1,
                    "wall_seconds": end - begin,
                    "one_core_percent": one_core,
                    "total_machine_percent": one_core / os.cpu_count(),
                    "cpu_seconds": seconds,
                    "valid_focused_idle": valid,
                    "start_view": start_view,
                    "end_view": end_view,
                    "processes_start": before,
                    "processes_end": after,
                    "snapshot_overhead_seconds": [overhead_before, overhead_after],
                }
            )
            print(f"Repeat {repeat + 1}: {one_core:.4f}% one core; valid={valid}", flush=True)
        # Playwright disconnects on exit. Do NOT browser.close() the owner's running shell.
    report["verdict"] = (
        "PASS"
        if all(s["valid_focused_idle"] and s["one_core_percent"] < 0.5 for s in report["samples"])
        else "NOT PASSED"
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(report["verdict"])


if __name__ == "__main__":
    main()
