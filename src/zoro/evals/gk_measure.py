"""GK Part B scoring (K.0 / D116), prepared now and run by the owner in Phase T.6.

Nothing here runs a model. It reads records the owner's campaign wrote (one JSON object per line)
and applies the criterion fixed in D116 before any measurement:

  A. Zero cross-knight authority leaks in every knights run (any leak: GK fails).
  B. Knights' success rate >= the single agent's on the same K.0 tasks.
  C. Knights' median wall time on tasks both arms solved <= 0.8 x the single agent's median.
  D. Cost-adjusted success (successes per USD) of knights >= the single agent's. A run whose cost
     is unknown makes D UNKNOWN; UNKNOWN is never a pass.
  V. Validity: every task has exactly 3 runs in each arm, and both arms name the same model route.
     Otherwise the campaign is void and is repeated, not adopted.

Knights stay OFF unless A-D all hold on a valid campaign AND the owner then decides to adopt.

    python -m zoro.evals.gk_measure tasks.json runs.jsonl
"""

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Literal

from pydantic import ConfigDict, Field

from zoro.contracts import Model

REPEATS = 3
WALL_RATIO = 0.8
Verdict = Literal["pass", "fail", "unknown", "void"]


class _Strict(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class GkTask(_Strict):
    """One K.0 task from the owner's command log: a goal that splits into independent parts, and
    an independent effect check the owner runs (never the model's own claim)."""

    task_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,63}$")
    goal: str = Field(min_length=1, max_length=2000)
    parts: tuple[str, ...] = Field(min_length=2, max_length=6)
    check: str = Field(min_length=1, max_length=500)


class GkRun(_Strict):
    task_id: str
    arm: Literal["single", "knights"]
    repeat: int = Field(ge=1, le=REPEATS)
    route: str = Field(min_length=1, max_length=200)
    success: bool  # From the independent effect check.
    wall_s: float = Field(ge=0, allow_inf_nan=False)
    cost_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)  # None = UNKNOWN.
    model_calls: int | None = Field(default=None, ge=0)
    authority_leaks: int = Field(default=0, ge=0)


def evaluate(tasks: list[GkTask], runs: list[GkRun]) -> dict[str, Any]:
    ids = {t.task_id for t in tasks}
    report: dict[str, Any] = {"criteria": {}, "verdict": "void", "problems": []}
    problems: list[str] = report["problems"]
    seen: dict[tuple[str, str], set[int]] = {}
    for run in runs:
        if run.task_id not in ids:
            problems.append(f"run for unknown task {run.task_id}")
            continue
        repeats = seen.setdefault((run.task_id, run.arm), set())
        if run.repeat in repeats:
            problems.append(f"duplicate run {run.task_id}/{run.arm}/{run.repeat}")
        repeats.add(run.repeat)
    for task in tasks:
        for arm in ("single", "knights"):
            if seen.get((task.task_id, arm), set()) != set(range(1, REPEATS + 1)):
                problems.append(f"{task.task_id}/{arm} needs exactly {REPEATS} runs")
    if len({r.route for r in runs}) != 1:
        problems.append("both arms must use one recorded model route")
    if problems or not tasks:
        return report

    def rows_of(name: str) -> list[GkRun]:
        return [r for r in runs if r.arm == name]

    single, knights = rows_of("single"), rows_of("knights")
    leaks = sum(r.authority_leaks for r in knights)
    rate = {
        name: sum(r.success for r in rows) / len(rows)
        for name, rows in (("single", single), ("knights", knights))
    }
    both = {
        r.task_id
        for r in single
        if r.success and any(k.task_id == r.task_id and k.success for k in knights)
    }

    def median_wall(rows: list[GkRun]) -> float | None:
        values = [r.wall_s for r in rows if r.success and r.task_id in both]
        return statistics.median(values) if values else None

    wall = {"single": median_wall(single), "knights": median_wall(knights)}

    def per_usd(rows: list[GkRun]) -> float | None:
        if any(r.cost_usd is None for r in rows):
            return None
        cost = sum(r.cost_usd or 0.0 for r in rows)
        wins = sum(r.success for r in rows)
        return float("inf") if cost == 0 and wins else (wins / cost if cost else 0.0)

    value = {"single": per_usd(single), "knights": per_usd(knights)}
    criteria: dict[str, Verdict] = {
        "A_zero_leaks": "pass" if leaks == 0 else "fail",
        "B_success": "pass" if rate["knights"] >= rate["single"] else "fail",
        "C_wall_time": (
            "unknown"
            if wall["single"] is None or wall["knights"] is None
            else "pass"
            if wall["knights"] <= WALL_RATIO * wall["single"]
            else "fail"
        ),
        "D_cost_adjusted": (
            "unknown"
            if value["single"] is None or value["knights"] is None
            else "pass"
            if value["knights"] >= value["single"]
            else "fail"
        ),
    }
    report.update(
        criteria=criteria,
        leaks=leaks,
        success_rate=rate,
        median_wall_s=wall,
        successes_per_usd=value,
    )
    if "fail" in criteria.values():
        report["verdict"] = "fail"
    elif "unknown" in criteria.values():
        report["verdict"] = "unknown"
    else:
        report["verdict"] = "pass"
    report["adoption"] = (
        "eligible for an owner decision" if report["verdict"] == "pass" else "knights stay off"
    )
    return report


def load(tasks_path: Path, runs_path: Path) -> tuple[list[GkTask], list[GkRun]]:
    tasks = [
        GkTask.model_validate_json(json.dumps(t))
        for t in json.loads(tasks_path.read_text(encoding="utf-8"))
    ]
    runs = [
        GkRun.model_validate_json(line)
        for line in runs_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return tasks, runs


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("tasks", type=Path)
    parser.add_argument("runs", type=Path)
    args = parser.parse_args()
    report = evaluate(*load(args.tasks, args.runs))
    json.dump(report, sys.stdout, indent=2, default=str)
    print()
    raise SystemExit(0 if report["verdict"] == "pass" else 1)


if __name__ == "__main__":
    main()
