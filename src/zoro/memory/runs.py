"""Run history (6.1): what ran, what it did and what it cited, kept bounded and redacted.

`prepare_run` is pure (no database) and applies every privacy rule; the other functions take the
worker's connection and run inside its transaction. A run's facts are never edited: only the
person's own note is, so provenance cannot be rewritten."""

import re
import sqlite3
from typing import Any

from zoro.agent.state import AgentState, Status
from zoro.memory import metrics, privacy, schema
from zoro.memory.errors import MemoryRefused
from zoro.memory.ids import check_id, stamp
from zoro.memory.search import check_page, check_query, compact_index, fts_query
from zoro.memory.trace import trace

_RUN_ID = re.compile(r"[0-9a-f]{32}")
_FINAL = {Status.COMPLETED, Status.FAILED, Status.TIMED_OUT, Status.CANCELLED}
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")


def prepare_run(
    state: AgentState, project_id: str | None, skill: tuple[str, int] | None = None
) -> dict[str, Any]:
    if state.status not in _FINAL:
        raise MemoryRefused("Only a finished run is kept")
    if not _RUN_ID.fullmatch(state.task_id):
        raise MemoryRefused("That run ID is not valid")
    evidence = set(state.completion.evidence_call_ids) if state.completion else set()
    steps: list[dict[str, Any]] = []
    for item in trace(state)[: schema.MAX_STEPS]:
        call, observation = item.record.call, item.observation
        target = None
        if item.target is not None:
            target = f"{item.target.role} “{item.target.name}”"
        error = observation.error.code if observation and observation.error else None
        steps.append(
            {
                "ordinal": item.index,
                "call_id": call.id,
                "tool": call.name[:100],
                "status": item.record.status,
                "args": privacy.safe_arguments(call.name, call.arguments, target),
                "result": privacy.safe_result(
                    call.name, observation.data if observation else None, error
                ),
                "elapsed_ms": float(item.record.elapsed_ms),
                "cited": call.id in evidence,
            }
        )
    code = None
    if state.status != Status.COMPLETED:
        raw = state.failures[-1].code if state.failures else str(state.status)
        code = raw if _CODE.fullmatch(raw) else "error"
    goal = privacy.clip(privacy.redact(state.goal.replace("\x00", ""))[0], schema.MAX_GOAL_CHARS)
    answer = state.final_result
    if answer is not None:
        answer = privacy.clip(privacy.redact(answer)[0], schema.MAX_ANSWER_CHARS)
    return {
        "id": state.task_id,
        "project_id": project_id,
        "goal": goal,
        "status": str(state.status),
        "verification": state.completion.verification if state.completion else None,
        "failure_code": code,
        "final_result": answer,
        "started_at": stamp(state.started_at or state.finished_at),
        "finished_at": stamp(state.finished_at),
        "elapsed_ms": float(state.elapsed_ms),
        "human_wait_ms": float(state.human_wait_ms),
        "model_calls": state.model_calls,
        "tool_count": len(state.tool_calls),
        "skill_id": skill[0] if skill else None,
        "skill_version": skill[1] if skill else None,
        "metrics": metrics.compute(state, project_id, skill, stamp()),
        "steps": steps,
    }


def store_run(conn: sqlite3.Connection, run: dict[str, Any], max_runs: int) -> tuple[int, int]:
    """Insert (or replace) one run with its steps and search row; prune the oldest beyond the cap.
    Returns the new sequence number and how many older runs were pruned."""
    previous = conn.execute("SELECT note FROM runs WHERE id = ?", (run["id"],)).fetchone()
    note = previous["note"] if previous else ""
    conn.execute("DELETE FROM runs WHERE id = ?", (run["id"],))  # Steps and search row cascade.
    cursor = conn.execute(
        "INSERT INTO runs(id, project_id, goal, status, verification, failure_code, final_result,"
        " note, started_at, finished_at, elapsed_ms, human_wait_ms, model_calls, tool_count,"
        " skill_id, skill_version) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run["id"],
            run["project_id"],
            run["goal"],
            run["status"],
            run["verification"],
            run["failure_code"],
            run["final_result"],
            note,
            run["started_at"],
            run["finished_at"],
            run["elapsed_ms"],
            run["human_wait_ms"],
            run["model_calls"],
            run["tool_count"],
            run["skill_id"],
            run["skill_version"],
        ),
    )
    seq = cursor.lastrowid
    assert seq is not None
    conn.executemany(
        "INSERT INTO steps(run_id, ordinal, call_id, tool, status, args_summary, result_summary,"
        " elapsed_ms, cited) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (
                run["id"],
                s["ordinal"],
                s["call_id"],
                s["tool"],
                s["status"],
                s["args"],
                s["result"],
                s["elapsed_ms"],
                int(s["cited"]),
            )
            for s in run["steps"]
        ],
    )
    metrics.store(conn, run["metrics"])
    index_run(conn, seq, run["goal"], run["final_result"] or "", run["steps"], note)
    excess = max(0, conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] - max_runs)
    if excess > 0:
        conn.execute(
            "DELETE FROM runs WHERE seq IN (SELECT seq FROM runs ORDER BY seq LIMIT ?)", (excess,)
        )
        compact_index(conn, "runs_fts")
    return seq, excess


def index_run(
    conn: sqlite3.Connection,
    seq: int,
    goal: str,
    answer: str,
    steps: list[dict[str, Any]],
    note: str,
) -> None:
    text = privacy.clip(
        "\n".join(f"{s['tool']} {s['args']} {s['result']}" for s in steps),
        schema.MAX_STEPS_TEXT_CHARS,
    )
    conn.execute("DELETE FROM runs_fts WHERE rowid = ?", (seq,))
    conn.execute(
        "INSERT INTO runs_fts(rowid, goal, answer, steps, note) VALUES (?, ?, ?, ?, ?)",
        (seq, goal, answer, text, note),
    )


def _summary(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "goal": privacy.clip(row["goal"], 200),
        "status": row["status"],
        "verification": row["verification"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "tool_count": row["tool_count"],
        "model_calls": row["model_calls"],
        "has_note": bool(row["note"]),
    }


def list_runs(
    conn: sqlite3.Connection, project_id: str | None, limit: int, before: int | None
) -> dict[str, Any]:
    limit, _ = check_page(limit, 0)
    if before is not None and (type(before) is not int or before < 1):
        raise MemoryRefused("That page is out of range")
    rows = conn.execute(
        "SELECT seq, id, goal, status, verification, started_at, finished_at, tool_count,"
        " model_calls, note FROM runs WHERE project_id IS ? AND (? IS NULL OR seq < ?)"
        " ORDER BY seq DESC LIMIT ?",
        (project_id, before, before, limit + 1),
    ).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {
        "runs": [_summary(r) for r in rows],
        "next_before": rows[-1]["seq"] if more and rows else None,
    }


def search_runs(
    conn: sqlite3.Connection, project_id: str | None, query: str, limit: int, offset: int
) -> dict[str, Any]:
    text = check_query(query)
    limit, offset = check_page(limit, offset)
    match = fts_query(text)
    if match is None:
        return {"results": [], "offset": offset, "has_more": False}
    rows = conn.execute(
        "SELECT r.id, r.goal, r.status, r.finished_at,"
        " snippet(runs_fts, -1, '', '', '…', 16) AS snip"
        " FROM runs_fts JOIN runs r ON r.seq = runs_fts.rowid"
        " WHERE runs_fts MATCH ? AND r.project_id IS ?"
        " ORDER BY bm25(runs_fts), r.seq DESC LIMIT ? OFFSET ?",
        (match, project_id, limit + 1, offset),
    ).fetchall()
    return {
        "results": [
            {
                "id": r["id"],
                "goal": privacy.clip(r["goal"], 200),
                "status": r["status"],
                "finished_at": r["finished_at"],
                "snippet": privacy.clip(privacy.one_line(r["snip"] or ""), 200),
            }
            for r in rows[:limit]
        ],
        "offset": offset,
        "has_more": len(rows) > limit,
    }


def get_run(conn: sqlite3.Connection, project_id: str | None, run_id: str) -> dict[str, Any] | None:
    check_id(run_id, "run")
    row = conn.execute(
        "SELECT * FROM runs WHERE id = ? AND project_id IS ?", (run_id, project_id)
    ).fetchone()
    if row is None:
        return None
    steps = conn.execute(
        "SELECT ordinal, call_id, tool, status, args_summary, result_summary, elapsed_ms, cited"
        " FROM steps WHERE run_id = ? ORDER BY ordinal",
        (run_id,),
    ).fetchall()
    detail = _summary(row)
    detail.update(
        goal=row["goal"],
        final_result=row["final_result"],
        failure_code=row["failure_code"],
        note=row["note"],
        elapsed_ms=row["elapsed_ms"],
        human_wait_ms=row["human_wait_ms"],
        project_id=row["project_id"],
        skill=(
            {"id": row["skill_id"], "version": row["skill_version"]} if row["skill_id"] else None
        ),
        steps=[
            {
                "ordinal": s["ordinal"],
                "call_id": s["call_id"],
                "tool": s["tool"],
                "status": s["status"],
                "args": s["args_summary"],
                "result": s["result_summary"],
                "elapsed_ms": s["elapsed_ms"],
                "cited": bool(s["cited"]),
            }
            for s in steps
        ],
        omitted_steps=max(0, row["tool_count"] - len(steps)),
    )
    return detail


def set_note(conn: sqlite3.Connection, project_id: str | None, run_id: str, note: str) -> bool:
    check_id(run_id, "run")
    if not isinstance(note, str) or len(note) > schema.MAX_NOTE_CHARS:
        raise MemoryRefused(f"A note is at most {schema.MAX_NOTE_CHARS} characters")
    privacy.require_storable(note)
    row = conn.execute(
        "SELECT seq, goal, final_result FROM runs WHERE id = ? AND project_id IS ?",
        (run_id, project_id),
    ).fetchone()
    if row is None:
        return False
    conn.execute("UPDATE runs SET note = ? WHERE id = ?", (note.strip(), run_id))
    steps = conn.execute(
        "SELECT tool, args_summary AS args, result_summary AS result FROM steps WHERE run_id = ?"
        " ORDER BY ordinal",
        (run_id,),
    ).fetchall()
    index_run(
        conn,
        row["seq"],
        row["goal"],
        row["final_result"] or "",
        [dict(s) for s in steps],
        note.strip(),
    )
    return True


def delete_run(conn: sqlite3.Connection, project_id: str | None, run_id: str) -> bool:
    check_id(run_id, "run")
    cursor = conn.execute("DELETE FROM runs WHERE id = ? AND project_id IS ?", (run_id, project_id))
    if cursor.rowcount > 0:
        compact_index(conn, "runs_fts")
    return cursor.rowcount > 0
