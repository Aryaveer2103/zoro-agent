"""The person's whole data set as one unit: counts, a deterministic export and a full wipe (D91).

Export streams in small batches (never the whole history at once) in a fixed order with sorted
keys, so the same data always produces the same bytes. Wipe deletes every Phase 6 table's rows,
merges every full-text index and (in the service) rewrites the file, so nothing deleted remains
searchable or on disk. Both cover *everything* the viewer can show, held-back text included.
"""

import json
import sqlite3
from collections.abc import Iterator
from typing import Any

from zoro.memory import metrics, profile, projects, runs, schema, shortcuts, skills
from zoro.memory.search import compact_index

EXPORT_FORMAT = "zoro-memory-export"
EXPORT_VERSION = 1
_BATCH = 100


def counts(conn: sqlite3.Connection) -> dict[str, int]:
    def count(table: str) -> int:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608

    return {
        "runs": count("runs"),
        "steps": count("steps"),
        "search_rows": count("runs_fts"),
        "memories": count("memories"),
        "memory_revisions": count("memory_revisions"),
        "memory_search_rows": count("memories_fts"),
        "skills": count("skills"),
        "skill_versions": count("skill_versions"),
        "skill_search_rows": count("skills_fts"),
        "run_metrics": count("run_metrics"),
        "projects": count("projects"),
        "project_folders": count("project_folders"),
        "habits": count("habits"),
        "app_notes": count("app_notes"),
    }


def _line(item: dict[str, Any]) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True)


def _export_memory(conn: sqlite3.Connection, row: sqlite3.Row) -> Iterator[str]:
    """One memory as a sorted-key JSON object whose earlier wordings stream in batches, so even a
    history from before the revision limit is exported whole without being held in memory."""
    item = profile.memory_view(conn, row)
    item.pop("hash", None)  # Derived; an export carries facts, not card guards.
    item["project_id"] = row["project_id"]
    before = {k: v for k, v in item.items() if k < "revisions"}
    after = {k: v for k, v in item.items() if k > "revisions"}
    yield _line(before)[:-1] + ', "revisions": ['
    first, last = True, 0
    while True:
        batch = conn.execute(
            "SELECT * FROM memory_revisions WHERE memory_id = ? AND revision > ?"
            " ORDER BY revision LIMIT ?",
            (row["id"], last, _BATCH),
        ).fetchall()
        if not batch:
            break
        for r in batch:
            yield ("" if first else ", ") + _line(
                {
                    "revision": r["revision"],
                    "changed_at": r["changed_at"],
                    "content": r["content"],
                    "confidence": r["confidence"],
                    "source_ref": r["source_ref"],
                    "reason": r["reason"],
                }
            )
            first = False
        last = batch[-1]["revision"]
    yield "], " + _line(after)[1:]


def iter_export(conn: sqlite3.Connection) -> Iterator[str]:
    yield (
        f'{{"format": "{EXPORT_FORMAT}", "version": {EXPORT_VERSION}, '
        f'"schema_version": {schema.SCHEMA_VERSION}, "memories": ['
    )
    first = True
    for row in conn.execute("SELECT id, project_id FROM memories ORDER BY seq").fetchall():
        full = conn.execute("SELECT * FROM memories WHERE id = ?", (row["id"],)).fetchone()
        yield ("" if first else ",") + "\n  "
        yield from _export_memory(conn, full)
        first = False
    yield '\n], "projects": ' + json.dumps(
        projects.export_projects(conn), ensure_ascii=False, sort_keys=True
    )
    yield ', "skills": ' + json.dumps(
        skills.export_skills(conn), ensure_ascii=False, sort_keys=True
    )
    yield ', "shortcuts": ' + json.dumps(shortcuts.export(conn), ensure_ascii=False, sort_keys=True)
    yield ', "metrics": ' + json.dumps(metrics.rows(conn), ensure_ascii=False, sort_keys=True)
    yield ', "runs": ['
    first, after = True, 0
    while True:
        batch = conn.execute(
            "SELECT seq, id, project_id FROM runs WHERE seq > ? ORDER BY seq LIMIT ?",
            (after, _BATCH),
        ).fetchall()
        if not batch:
            break
        for row in batch:
            detail = runs.get_run(conn, row["project_id"], row["id"])
            yield ("" if first else ",") + "\n  " + _line(detail or {})
            first = False
        after = batch[-1]["seq"]
    yield "\n]}\n"


def wipe(conn: sqlite3.Connection) -> dict[str, int]:
    """Delete every row of every Phase 6 table; returns what was deleted."""
    before = counts(conn)
    conn.execute("DELETE FROM runs")  # Steps and their search rows go with them.
    conn.execute("DELETE FROM memories")  # So do revisions and their search rows.
    conn.execute("DELETE FROM skills")  # So do versions and their search rows.
    conn.execute("DELETE FROM projects")  # So do folder notes.
    conn.execute("DELETE FROM habits")
    conn.execute("DELETE FROM app_notes")
    conn.execute("DELETE FROM unlearned")
    conn.execute("DELETE FROM meta WHERE key = ?", (projects.ACTIVE_KEY,))
    for index in ("runs_fts", "memories_fts", "skills_fts"):
        compact_index(conn, index)
    return before
