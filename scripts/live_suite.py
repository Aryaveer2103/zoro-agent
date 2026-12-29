"""Run the live browser and workspace suites in parallel processes and add them up.

    python scripts/live_suite.py NAME --model M --base-url URL (--unmetered | --cap-usd X)
                                 [--repeat 3] [--jobs 6] [--only browser|workspace] [--interval S]

    python scripts/live_suite.py NAME --model MODEL --chatgpt --jobs 1 --ledger FILE --token-cap N

    python scripts/live_suite.py NAME --model claude-code:claude-sonnet-5-6 --engine --jobs 2 \\
        --ledger FILE --token-cap N
Use one shared ledger for every signed-in run. The route reports usage after the response and
does not accept an output limit. Leave enough room for the last response. An interruption stops
new calls until the missing usage has been accounted for.

Each (repeat, group of tasks) is one `zoro.evals.profile` process with its own fixture network and
its own share of the cap, so the whole campaign can never pass the cap by more than one call per
process. The workers measure memory with psutil, which must be importable. Nothing is retried, and a
run blocked by a limit is shown as blocked, never as a pass."""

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


def run(command: list[str], log: Path) -> bool:
    with log.open("w") as out:
        done = subprocess.run(command, stdout=out, stderr=subprocess.STDOUT, check=False)
        return done.returncode == 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url")
    parser.add_argument("--chatgpt", action="store_true")
    parser.add_argument("--engine", action="store_true", help="your own agent program (D173)")
    parser.add_argument("--token-cap", type=int)
    parser.add_argument("--ledger", type=Path)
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
    if args.engine and args.chatgpt:
        parser.error("Choose --engine or --chatgpt")
    if args.engine or args.chatgpt:
        if args.base_url or args.unmetered or args.cap_usd is not None or args.reasoning_effort:
            parser.error("A subscription uses only its own sign-in and the token meter")
        if not args.token_cap or not 0 < args.token_cap <= 2_500_000 or not args.ledger:
            parser.error("A subscription requires --token-cap (1 to 2500000) and --ledger")
        if args.chatgpt and args.jobs != 1:
            parser.error("Use --jobs 1 for one ChatGPT session")
    elif args.token_cap is not None or args.ledger or not args.base_url:
        parser.error("Choose --base-url or a metered --chatgpt session")
    elif args.unmetered == (args.cap_usd is not None):
        parser.error("Choose exactly one of --unmetered and --cap-usd")
    browser = [t.id for t in select_tasks("dev", tasks=TASKS_V2) if t.script is not None]
    suites = {"browser": browser, "workspace": [t.id for t in V2_TASKS]}
    out = (args.root / args.name).resolve()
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
        command += ["--output", str(folder)]
        if args.chatgpt or args.engine:
            command += [
                "--chatgpt" if args.chatgpt else "--engine",
                "--token-cap",
                str(args.token_cap),
                "--ledger",
                str(args.ledger),
            ]
        else:
            command += ["--base-url", args.base_url]
        command += ["--timeout", str(args.timeout), "--min-call-interval", str(args.interval)]
        if not args.chatgpt and not args.engine:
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
    if args.chatgpt:
        # A stopped meter or failed setup must stop the entire serial campaign.
        complete = all(run(*command) for command in commands)
    else:
        with ThreadPoolExecutor(args.jobs) as pool:
            complete = all(pool.map(lambda c: run(*c), commands))
    report(out)
    if not complete or len(list(out.glob("*/*/profile.json"))) != sum(len(g) for _, _, g in plans):
        raise SystemExit("Campaign incomplete. See the worker logs and the recorded results.")


def measured_sum(values: list[Any]) -> int | float | None:
    if not values or None in values:
        return None
    return sum(values)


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
                "false_done": state.get("status") == "completed"
                and data["result"]["verdict"] != "passed",
                "code": codes[-1] if codes else None,
                "blocked": bool(codes) and codes[-1] in BLOCKED,
                "calls": data["model_calls"],
                "tools": len(state["tool_calls"]),
                "active_s": round((state["elapsed_ms"] - state.get("pacing_ms", 0)) / 1000, 1),
                "tokens_in": measured_sum([u.get("input_tokens") for u in state["usage"]])
                if len(state["usage"]) == data["model_calls"]
                else None,
                "tokens_out": measured_sum([u.get("output_tokens") for u in state["usage"]])
                if len(state["usage"]) == data["model_calls"]
                else None,
                "cost_usd": measured_sum([u.get("cost_usd") for u in state["usage"]])
                if len(state["usage"]) == data["model_calls"]
                else None,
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
            counts = [r["tokens_in"] for r in part]
            median = "unknown" if None in counts else str(statistics.median(counts))
            print(
                f"{kind}: median {statistics.median(r['calls'] for r in part)} calls, "
                f"{statistics.median(r['active_s'] for r in part)} s, "
                f"{median} input tokens; "
                f"total calls {sum(r['calls'] for r in part)}"
            )
    print(f"false done (said it was done, and it was not): {sum(r['false_done'] for r in rows)}")
    cost = measured_sum([r["cost_usd"] for r in rows])
    writes = measured_sum([r["unapproved_writes"] for r in rows])
    print(
        "cost unknown;" if cost is None else f"cost ${cost:.4f} reported;",
        "unapproved writes under the production policy:",
        "unknown" if writes is None else writes,
    )


if __name__ == "__main__":
    main()
