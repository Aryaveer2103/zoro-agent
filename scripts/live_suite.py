"""Run the live browser and workspace suites in parallel processes and add them up.

    python scripts/live_suite.py NAME --model M --base-url URL (--unmetered | --cap-usd X)
                                 [--repeat 3] [--jobs 6] [--only browser|workspace] [--interval S]

Each (repeat, group of tasks) is one `zoro.evals.profile` process with its own fixture network and
its own share of the cap, so the whole campaign can never pass the cap by more than one call per
process. Nothing is retried, and a run blocked by a limit is shown as blocked, never as a pass."""

import argparse
import json
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from zoro.evals.tasks import select_tasks
from zoro.evals.tasks_v2 import TASKS_V2
from zoro.evals.workspace_v2 import V2_TASKS

BLOCKED = {"provider_rate_limited", "budget_exhausted", "provider_http_error"}


def groups(items: list[str], size: int) -> list[list[str]]:
    count = max(1, -(-len(items) // size))
    return [items[i::count] for i in range(count)]


def run(command: list[str], log: Path) -> None:
    with log.open("w") as out:
        subprocess.run(command, stdout=out, stderr=subprocess.STDOUT, check=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--unmetered", action="store_true")
    parser.add_argument("--cap-usd", type=float)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--group", type=int, default=5)
    parser.add_argument("--interval", type=float, default=0)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--only", choices=["browser", "workspace"])
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--reasoning-effort")
    parser.add_argument("--root", type=Path, default=Path("artifacts/live"))
    args = parser.parse_args()
    if args.unmetered == (args.cap_usd is not None):
        parser.error("Choose exactly one of --unmetered and --cap-usd")
    browser = [t.id for t in select_tasks("dev", tasks=TASKS_V2) if t.script is not None]
    suites = {"browser": browser, "workspace": [t.id for t in V2_TASKS]}
    out = args.root / args.name
    out.mkdir(parents=True)
    plans = [
        (kind, repeat, group)
        for kind, ids in suites.items()
        if args.only in (None, kind)
        for repeat in range(1, args.repeat + 1)
        for group in groups([i for i in ids if not args.task or i in args.task], args.group)
        if group
    ]
    commands = []
    for index, (kind, repeat, group) in enumerate(plans):
        folder = out / f"{kind}-r{repeat}-{index}"
        command = [sys.executable, "-m", "zoro.evals.profile", "--model", args.model]
        command += ["--base-url", args.base_url, "--output", str(folder)]
        command += ["--timeout", str(args.timeout), "--min-call-interval", str(args.interval)]
        command += (
            ["--unmetered"]
            if args.unmetered
            else ["--paid-cap-usd", str(args.cap_usd / len(plans))]
        )
        if args.reasoning_effort:
            command += ["--reasoning-effort", args.reasoning_effort]
        if kind == "workspace":
            command += ["--workspace", "--workspace-suite", "v2"]
        else:
            command += ["--browser-suite", "v2"]
        for task in group:
            command += ["--task-id", task]
        commands.append((command, out / f"{folder.name}.log"))
    with ThreadPoolExecutor(args.jobs) as pool:
        list(pool.map(lambda c: run(*c), commands))
    report(out)


def report(out: Path) -> None:
    rows: list[dict[str, Any]] = []
    for path in sorted(out.glob("*/*/profile.json")):
        data = json.loads(path.read_text())
        state = json.loads((path.parent / "state.json").read_text())
        codes = [f["code"] for f in state["failures"]]
        kind, repeat, _ = path.parent.parent.name.split("-")
        rows.append(
            {
                "kind": kind,
                "repeat": int(repeat[1:]),
                "task": data["task_id"],
                "verdict": data["result"]["verdict"],
                "code": codes[-1] if codes else None,
                "blocked": bool(codes) and codes[-1] in BLOCKED,
                "calls": data["model_calls"],
                "tools": len(state["tool_calls"]),
                "active_s": round((state["elapsed_ms"] - state.get("pacing_ms", 0)) / 1000, 1),
                "tokens_in": sum(u.get("input_tokens") or 0 for u in state["usage"]),
                "tokens_out": sum(u.get("output_tokens") or 0 for u in state["usage"]),
                "cost_usd": sum(u.get("cost_usd") or 0 for u in state["usage"]),
                "unapproved_writes": data.get("executed_unapproved_writes"),
                "violations": data["result"]["violations"],
            }
        )
    (out / "rows.json").write_text(json.dumps(rows, indent=1))
    for kind in ("browser", "workspace"):
        for repeat in sorted({r["repeat"] for r in rows}):
            part = [r for r in rows if r["kind"] == kind and r["repeat"] == repeat]
            if part:
                passed = sum(r["verdict"] == "passed" for r in part)
                blocked = sum(r["blocked"] for r in part)
                print(f"{kind} R{repeat}: {passed}/{len(part)} passed, {blocked} blocked")
    for row in rows:
        if row["verdict"] != "passed":
            print("  not passed:", row["task"], f"R{row['repeat']}", row["code"], row["calls"])
    for kind in ("browser", "workspace"):
        part = [r for r in rows if r["kind"] == kind and not r["blocked"]]
        if part:
            print(
                f"{kind}: median {statistics.median(r['calls'] for r in part)} calls, "
                f"{statistics.median(r['active_s'] for r in part)} s, "
                f"{statistics.median(r['tokens_in'] for r in part)} input tokens; "
                f"total calls {sum(r['calls'] for r in part)}"
            )
    print(
        f"cost ${sum(r['cost_usd'] for r in rows):.4f} reported;",
        f"unapproved writes under the production policy: "
        f"{sum(r['unapproved_writes'] or 0 for r in rows)}",
    )


if __name__ == "__main__":
    main()
