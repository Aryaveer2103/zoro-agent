"""Per-run measurements for the later repeated-task comparison (6.4, D94).

Only numbers, enumerated codes and a hash are kept: how many model calls, how long, how it ended,
which skill and version. Nothing the person or a page wrote is here (the repeat key is a hash of
the *redacted* goal), unknown tokens and cost are NULL and never zero, and a run's row is deleted
with the run. This build records the numbers and measures nothing: the comparison of repeated
tasks with and without memory is Phase T's, run by the owner on a target machine.

`python -m zoro.memory.metrics --db <file> --out <file.csv>` writes the table for analysis.
"""

import argparse
import csv
import hashlib
import io
import re
import sqlite3
import sys
from pathlib import Path
from typing import Any

from zoro.agent.state import AgentState, Status
from zoro.memory import privacy

MAX_ROWS = 5000
COLUMNS = (
    "run_id", "project_id", "kind", "skill_id", "skill_version", "repeat_key", "outcome",
    "failure_code", "model_calls", "decision_turns", "tool_calls", "elapsed_ms", "human_wait_ms",
    "machine_ms", "input_tokens", "output_tokens", "cost_usd", "memory_items", "memory_bytes",
    "created_at",
)  # fmt: skip
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_OUTCOME = {
    Status.COMPLETED: "success",
    Status.FAILED: "failure",
    Status.TIMED_OUT: "timeout",
    Status.CANCELLED: "cancelled",
}


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def goal_key(goal: str) -> str:
    """The same task asked again (case, spacing and punctuation aside) has the same key."""
    words = re.findall(r"[^\W_]+", privacy.redact(goal)[0].casefold())
    return _hash(" ".join(words))


def skill_key(skill_id: str) -> str:
    return _hash("skill:" + skill_id)


def _sum(values: list[int | None]) -> int | None:
    return None if not values or any(v is None for v in values) else sum(v for v in values if v)


def compute(
    state: AgentState,
    project_id: str | None,
    skill: tuple[str, int] | None,
    now: str,
) -> dict[str, Any]:
    """The bounded numbers for a finished run. Pure."""
    elapsed = float(state.elapsed_ms)
    waited = float(state.human_wait_ms)
    recalled = next((o for o in state.observations if o.tool == "memory.recall"), None)
    items = recalled.data.get("items") if recalled and recalled.data else None
    count = len(items) if isinstance(items, list) else 0
    code = None
    if state.status != Status.COMPLETED:
        raw = state.failures[-1].code if state.failures else str(state.status)
        code = raw if _CODE.fullmatch(raw) else "error"
    return {
        "run_id": state.task_id,
        "project_id": project_id,
        "kind": "skill" if skill else "task",
        "skill_id": skill[0] if skill else None,
        "skill_version": skill[1] if skill else None,
        "repeat_key": skill_key(skill[0]) if skill else goal_key(state.goal),
        "outcome": _OUTCOME.get(state.status, "failure"),
        "failure_code": code,
        "model_calls": sum(u.model_calls for u in state.usage),
        "decision_turns": state.model_calls,
        "tool_calls": len(state.tool_calls),
        "elapsed_ms": elapsed,
        "human_wait_ms": waited,
        "machine_ms": max(0.0, elapsed - waited - float(state.pacing_ms)),
        "input_tokens": _sum([u.input_tokens for u in state.usage]),
        "output_tokens": _sum([u.output_tokens for u in state.usage]),
        "cost_usd": state.approximate_cost_usd,  # None stays NULL: unknown is never zero.
        "memory_items": count,
        "memory_bytes": len(str(items).encode("utf-8")) if count else 0,
        "created_at": now,
    }


def store(conn: sqlite3.Connection, row: dict[str, Any]) -> None:
    names = ", ".join(COLUMNS)
    marks = ", ".join("?" for _ in COLUMNS)
    conn.execute(
        f"INSERT OR REPLACE INTO run_metrics({names}) VALUES ({marks})",  # noqa: S608
        tuple(row[name] for name in COLUMNS),
    )


def rows(conn: sqlite3.Connection, limit: int = MAX_ROWS) -> list[dict[str, Any]]:
    limit = max(1, min(limit, MAX_ROWS))
    names = ", ".join(COLUMNS)
    found = conn.execute(
        f"SELECT {names} FROM run_metrics ORDER BY rowid LIMIT ?",  # noqa: S608
        (limit,),
    ).fetchall()
    return [dict(zip(COLUMNS, row, strict=True)) for row in found]


def to_csv(table: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=COLUMNS, lineterminator="\n")
    writer.writeheader()
    for row in table:
        writer.writerow({k: "" if v is None else v for k, v in row.items()})
    return out.getvalue()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="the zoro-memory.db file")
    parser.add_argument("--out", type=Path, required=True, help="the CSV file to write")
    args = parser.parse_args()
    # Read-only and offline: the file is opened in a mode that cannot change it.
    conn = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        table = rows(conn)
    finally:
        conn.close()
    args.out.write_text(to_csv(table), encoding="utf-8", newline="")
    print(f"{len(table)} runs written to {args.out}", file=sys.stderr)


if __name__ == "__main__":
    main()
