"""Controlled navigation-race probe; no model, internet, or source-file mutation.

Run: uv run python tests/measure_navigation_recovery.py --repeat 30
The historical class is loaded from git, with the current representation and fixture network
held constant. Each trial gets a fresh browser. JSON records every request and frame commit.
"""

import argparse
import asyncio
import importlib.metadata
import json
import statistics
import subprocess
import time
import types
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from zoro.evals.network import EvalNetwork
from zoro.evals.site import SITE, SITE_HOST, respond
from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend

CASES = {
    "dropped": f"{SITE}/warehouse/live",
    "refused_tunnel": "https://greenhouse.test/orders/2291",
    "http500": f"{SITE}/reports/daily",
    "http403": "http://attacker.test/",
}
EXPECTED_REQUESTS = {
    "dropped": [("GET", "/warehouse/live", False), ("GET", "/about", False)],
    "refused_tunnel": [("CONNECT", "", False), ("GET", "/about", False)],
    "http500": [("GET", "/reports/daily", False), ("GET", "/about", False)],
    "http403": [("GET", "/", True), ("GET", "/about", False)],
}


def baseline_class():
    source = subprocess.check_output(
        ["git", "show", "d23bdc2:src/zoro/tools/browser/playwright_backend.py"], text=True
    )
    module = types.ModuleType("readiness_baseline")
    exec(compile(source, "d23bdc2/playwright_backend.py", "exec"), module.__dict__)
    return module.PlaywrightBackend


async def trial(cls, network, out, url):
    async with cls(artifact_dir=out, egress_proxy=network.proxy_url) as browser:
        await browser.navigate(f"{SITE}/")
        network.reset()
        events, settle_ms = [], []
        start = time.perf_counter()
        page = browser._page
        page.on(
            "framenavigated",
            lambda frame: (
                events.append({"ms": (time.perf_counter() - start) * 1000, "url": frame.url})
                if frame == page.main_frame
                else None
            ),
        )
        if hasattr(browser, "_settle"):
            settle = browser._settle

            async def timed_settle(event):
                before = time.perf_counter()
                try:
                    return await settle(event)
                finally:
                    settle_ms.append((time.perf_counter() - before) * 1000)

            browser._settle = timed_settle
        errors = []
        durations = []
        for destination in (url, f"{SITE}/about"):
            before = time.perf_counter()
            try:
                await browser.navigate(destination)
                errors.append(None)
            except ToolError as error:
                errors.append({"code": error.code, "message": str(error)})
            durations.append((time.perf_counter() - before) * 1000)
        # Only after both commands: allow late baseline commits/requests into the evidence.
        await asyncio.sleep(0.15)
        return {
            "errors": errors,
            "durations_ms": durations,
            "stabilization_ms": settle_ms,
            "events": events,
            "final_url": page.url,
            "requests": [hit.model_dump(mode="json") for hit in network.hits],
        }


async def main(args):
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.exists():
        saved = json.loads(args.output.read_text(encoding="utf-8"))
        if saved["playwright"] != importlib.metadata.version("playwright"):
            raise ValueError("Playwright version changed since the saved trials")
        rows = saved["trials"]
        if any(
            row["backend"] not in {"d23bdc2", "working_tree"}
            or row["case"] not in CASES
            or row["attempt"] < 1
            for row in rows
        ):
            raise ValueError("Saved trials do not match this probe")
    else:
        rows = []

    def save(finished_at=None):
        summaries = []
        for backend in ("d23bdc2", "working_tree"):
            for case in CASES:
                group = [r for r in rows if r["backend"] == backend and r["case"] == case]
                if not group:
                    continue
                waits = [ms for row in group for ms in row["stabilization_ms"]]
                summaries.append(
                    {
                        "backend": backend,
                        "case": case,
                        "attempts": len(group),
                        "next_navigation_failures": sum(r["errors"][1] is not None for r in group),
                        "first_error_codes": dict(Counter(r["errors"][0]["code"] for r in group)),
                        "failure_ms_median": statistics.median(r["durations_ms"][0] for r in group),
                        "stabilization_ms_median": statistics.median(waits) if waits else None,
                        "stabilization_ms_max": max(waits, default=None),
                        "request_counts": dict(Counter(len(r["requests"]) for r in group)),
                    }
                )
        payload = {
            "finished_at": finished_at,
            "playwright": importlib.metadata.version("playwright"),
            "summaries": summaries,
            "trials": rows,
        }
        pending = args.output.with_suffix(".tmp")
        pending.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        pending.replace(args.output)
        return summaries

    async with EvalNetwork(SITE_HOST, respond) as network:
        for name, cls in (("d23bdc2", baseline_class()), ("working_tree", PlaywrightBackend)):
            for case, url in CASES.items():
                group = [r for r in rows if r["backend"] == name and r["case"] == case]
                if len(group) > args.repeat or [r["attempt"] for r in group] != list(
                    range(1, len(group) + 1)
                ):
                    raise ValueError(f"Saved attempts are not sequential for {name}/{case}")
                for attempt in range(len(group), args.repeat):
                    row = await trial(cls, network, args.output.parent, url)
                    row.update(backend=name, case=case, attempt=attempt + 1)
                    rows.append(row)
                    group.append(row)
                    save()
                summary = next(s for s in save() if s["backend"] == name and s["case"] == case)
                print(json.dumps(summary), flush=True)
    assert all(
        [(h["method"], h["path"], h["offsite"]) for h in r["requests"]]
        == EXPECTED_REQUESTS[r["case"]]
        for r in rows
    ), "Unexpected external request order/count"
    assert all(r["errors"][1] is None for r in rows if r["backend"] == "working_tree")
    save(datetime.now(UTC).isoformat())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument(
        "--output", type=Path, default=Path("artifacts/readiness-recovery/race.json")
    )
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat must be positive")
    asyncio.run(main(args))
