"""Projects (6.5): named scopes that bundle memory, skills and history (D95).

A project is a *label on data*, never access. Its folders are text notes ("reference only"): they
are never opened, checked or turned into a grant here, and the shell's one read-only folder grant
still comes only from the person choosing a folder in the system dialog. Everything else (memory,
skills, runs) carries the project's ID and is returned only for that exact ID; a row whose project
text is malformed, empty or names no project matches no scope at all.

Deleting a project deletes what is scoped to it: its memories, skills, runs (with their steps,
metrics and search text) and folder notes. Items that belong to no project are untouched.
"""

import ntpath
import sqlite3
import unicodedata
from typing import Any

from zoro.memory import privacy, profile, scan
from zoro.memory.errors import MemoryRefused
from zoro.memory.ids import check_id, new_id
from zoro.memory.search import compact_index
from zoro.policy.approvals import _DIRECTION

MAX_PROJECTS = 50
MAX_FOLDERS = 20
MAX_NAME_CHARS = 60
MAX_DESCRIPTION_CHARS = 300
MAX_PATH_CHARS = 400
STATUS_ITEMS = 5
ACTIVE_KEY = "active_project"
_ILLEGAL = frozenset('<>"|?*')
NOT_FOUND = "That project is not in your projects"


def name_key(name: str) -> str:
    return " ".join(name.split()).casefold()


def _name(value: object) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise MemoryRefused("A project name is plain text")
    text = " ".join(value.split())
    if not text:
        raise MemoryRefused("A project needs a name")
    if len(text) > MAX_NAME_CHARS:
        raise MemoryRefused(f"A project name is at most {MAX_NAME_CHARS} characters")
    if any(c in _DIRECTION or unicodedata.category(c)[0] == "C" for c in text):
        raise MemoryRefused("A project name is plain text")
    privacy.require_storable(text)
    return text


def _description(value: object) -> str:
    if not isinstance(value, str):
        raise MemoryRefused("A description is text")
    text = " ".join(value.replace("\x00", " ").split())
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise MemoryRefused(f"A description is at most {MAX_DESCRIPTION_CHARS} characters")
    privacy.require_storable(text)
    return text


def folder_path(value: object) -> tuple[str, str]:
    """(normalised path, label) for an ordinary absolute Windows path or UNC share, or refuse.
    Pure text work: the path is not looked up, opened or created."""
    if not isinstance(value, str) or not value.strip():
        raise MemoryRefused("A folder is an absolute path such as C:\\Work\\Project")
    if len(value) > MAX_PATH_CHARS:
        raise MemoryRefused(f"A folder path is at most {MAX_PATH_CHARS} characters")
    if any(c in _DIRECTION or unicodedata.category(c)[0] == "C" for c in value):
        raise MemoryRefused("A folder path is plain text")
    from zoro.platform import System, current

    if current() is System.LINUX and value.strip().startswith("/"):
        # D127: on Linux also an absolute Linux path (pure text, as ever; never a grant).
        import posixpath

        norm = posixpath.normpath(value.strip())
        if norm.startswith("//") or len(norm) > MAX_PATH_CHARS:
            raise MemoryRefused("A folder is an absolute path such as /home/you/Project")
        if ".." in value.split("/"):
            raise MemoryRefused("A folder path cannot step up with ..")
        privacy.require_storable(norm)
        return norm, privacy.clip(posixpath.basename(norm.rstrip("/")) or "/", 60)
    norm = ntpath.normpath(value.strip())
    drive, tail = ntpath.splitdrive(norm)
    if not drive or not tail.startswith("\\") or len(norm) > MAX_PATH_CHARS:
        raise MemoryRefused("A folder is an absolute path such as C:\\Work\\Project")
    if (_ILLEGAL | {":"}) & set(tail) or ".." in tail.split("\\"):
        raise MemoryRefused("That folder path has characters Windows does not allow")
    privacy.require_storable(norm)
    label = ntpath.basename(norm.rstrip("\\")) or drive
    return norm, privacy.clip(label, 60)


def _row(conn: sqlite3.Connection, project_id: str) -> sqlite3.Row:
    check_id(project_id, "project")
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        raise MemoryRefused(NOT_FOUND)
    return row  # type: ignore[no-any-return]


def counts_of(conn: sqlite3.Connection, project_id: str) -> dict[str, int]:
    def count(table: str) -> int:
        return int(
            conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id = ?",  # noqa: S608
                (project_id,),
            ).fetchone()[0]
        )

    return {
        "memories": count("memories"),
        "skills": count("skills"),
        "runs": count("runs"),
        "folders": count("project_folders"),
    }


def active(conn: sqlite3.Connection) -> str | None:
    """The chosen project, only if it still exists (a stale choice is dropped)."""
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (ACTIVE_KEY,)).fetchone()
    if row is None:
        return None
    exists = conn.execute("SELECT 1 FROM projects WHERE id = ?", (row["value"],)).fetchone()
    if exists is None:
        conn.execute("DELETE FROM meta WHERE key = ?", (ACTIVE_KEY,))
        return None
    return str(row["value"])


def _view(conn: sqlite3.Connection, row: sqlite3.Row, current: str | None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "active": row["id"] == current,
        "counts": counts_of(conn, row["id"]),
    }


def _folders(conn: sqlite3.Connection, project_id: str) -> list[dict[str, Any]]:
    return [
        {
            "id": f["id"],
            "label": f["label"],
            "path": f["path"],
            "added_at": f["added_at"],
            "access": "reference only",
        }
        for f in conn.execute(
            "SELECT * FROM project_folders WHERE project_id = ? ORDER BY seq", (project_id,)
        )
    ]


def create(
    conn: sqlite3.Connection, name: str, description: str, now: str, limit: int
) -> dict[str, Any]:
    title, text = _name(name), _description(description)
    if conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] >= limit:
        raise MemoryRefused(f"Projects are full ({limit}); delete one first")
    project_id = new_id()
    try:
        conn.execute(
            "INSERT INTO projects(id, name, name_key, description, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (project_id, title, name_key(title), text, now, now),
        )
    except sqlite3.IntegrityError:
        raise MemoryRefused("You already have a project with that name") from None
    return get(conn, project_id) or {}


def list_all(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    current = active(conn)
    rows = conn.execute("SELECT * FROM projects ORDER BY name_key LIMIT ?", (MAX_PROJECTS,))
    return [_view(conn, r, current) for r in rows.fetchall()]


def get(conn: sqlite3.Connection, project_id: str) -> dict[str, Any] | None:
    check_id(project_id, "project")
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    if row is None:
        return None
    view = _view(conn, row, active(conn))
    view["folders"] = _folders(conn, project_id)
    return view


def edit(
    conn: sqlite3.Connection, project_id: str, name: str | None, description: str | None, now: str
) -> dict[str, Any]:
    row = _row(conn, project_id)
    title = _name(name) if name is not None else row["name"]
    text = _description(description) if description is not None else row["description"]
    try:
        conn.execute(
            "UPDATE projects SET name = ?, name_key = ?, description = ?, updated_at = ?"
            " WHERE id = ?",
            (title, name_key(title), text, now, project_id),
        )
    except sqlite3.IntegrityError:
        raise MemoryRefused("You already have a project with that name") from None
    return get(conn, project_id) or {}


def add_folder(conn: sqlite3.Connection, project_id: str, path: str, now: str) -> dict[str, Any]:
    _row(conn, project_id)
    norm, label = folder_path(path)
    existing = [
        r["path"].casefold()
        for r in conn.execute(
            "SELECT path FROM project_folders WHERE project_id = ?", (project_id,)
        )
    ]
    if norm.casefold() in existing:
        raise MemoryRefused("That folder is already noted for this project")
    if len(existing) >= MAX_FOLDERS:
        raise MemoryRefused(f"A project notes at most {MAX_FOLDERS} folders")
    folder_id = new_id()
    conn.execute(
        "INSERT INTO project_folders(id, project_id, label, path, added_at) VALUES (?, ?, ?, ?, ?)",
        (folder_id, project_id, label, norm, now),
    )
    return {
        "id": folder_id,
        "label": label,
        "path": norm,
        "added_at": now,
        "access": "reference only",
    }


def remove_folder(conn: sqlite3.Connection, project_id: str, folder_id: str) -> bool:
    check_id(project_id, "project")
    check_id(folder_id, "folder")
    cursor = conn.execute(
        "DELETE FROM project_folders WHERE id = ? AND project_id = ?", (folder_id, project_id)
    )
    return cursor.rowcount > 0


def set_active(conn: sqlite3.Connection, project_id: str | None) -> None:
    if project_id is None:
        conn.execute("DELETE FROM meta WHERE key = ?", (ACTIVE_KEY,))
        return
    _row(conn, project_id)
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (ACTIVE_KEY, project_id))


def find(conn: sqlite3.Connection, name: str) -> str | None:
    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS * 2:
        return None
    row = conn.execute("SELECT id FROM projects WHERE name_key = ?", (name_key(name),)).fetchone()
    return str(row["id"]) if row else None


def names(conn: sqlite3.Connection) -> dict[str, str]:
    """name key -> project ID, for the shell's "status of <project>" check."""
    return {r["name_key"]: r["id"] for r in conn.execute("SELECT id, name_key FROM projects")}


def delete(conn: sqlite3.Connection, project_id: str) -> dict[str, int]:
    """Remove the project and everything scoped to it; return what was removed."""
    _row(conn, project_id)
    removed = counts_of(conn, project_id)
    conn.execute("DELETE FROM runs WHERE project_id = ?", (project_id,))  # steps, metrics, search
    conn.execute("DELETE FROM memories WHERE project_id = ?", (project_id,))  # revisions, search
    conn.execute("DELETE FROM skills WHERE project_id = ?", (project_id,))  # versions, search
    conn.execute("DELETE FROM habits WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM app_notes WHERE project_id = ?", (project_id,))
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))  # folder notes
    conn.execute("DELETE FROM meta WHERE key = ? AND value = ?", (ACTIVE_KEY, project_id))
    for index in ("runs_fts", "memories_fts", "skills_fts"):
        compact_index(conn, index)
    return removed


def status(conn: sqlite3.Connection, project_id: str) -> dict[str, Any]:
    """What "status of <project>" may say: this project's scope only (no other project, and not
    the notes that belong to no project)."""
    row = _row(conn, project_id)
    memories: list[dict[str, Any]] = []
    for item in conn.execute(
        f"SELECT * FROM memories WHERE project_id = ? AND {profile.USABLE}"
        " ORDER BY seq DESC LIMIT ?",
        (project_id, STATUS_ITEMS * 3),
    ):
        if scan.injection_reason(item["content"]) is None and len(memories) < STATUS_ITEMS:
            memories.append(
                {"text": item["content"], "by": profile._by(item), "date": item["created_at"][:10]}
            )
    skill_rows = conn.execute(
        "SELECT name, current_version, enabled FROM skills WHERE project_id = ?"
        " ORDER BY seq DESC LIMIT ?",
        (project_id, STATUS_ITEMS),
    ).fetchall()
    run_rows = conn.execute(
        "SELECT goal, status, finished_at FROM runs WHERE project_id = ? ORDER BY seq DESC LIMIT ?",
        (project_id, STATUS_ITEMS),
    ).fetchall()
    return {
        "id": row["id"],
        "name": row["name"],
        "description": row["description"],
        "counts": counts_of(conn, project_id),
        "folders": _folders(conn, project_id),
        "memories": memories,
        "skills": [
            {"name": s["name"], "version": s["current_version"], "enabled": bool(s["enabled"])}
            for s in skill_rows
        ],
        "runs": [
            {"goal": privacy.clip(r["goal"], 120), "status": r["status"], "when": r["finished_at"]}
            for r in run_rows
        ],
    }


def integrity(conn: sqlite3.Connection) -> dict[str, Any]:
    """Rows that name a project which does not exist. They match no scope, and are reported."""
    orphans = {
        table: int(
            conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id IS NOT NULL"  # noqa: S608
                " AND project_id NOT IN (SELECT id FROM projects)"
            ).fetchone()[0]
        )
        for table in ("memories", "skills", "runs")
    }
    check = conn.execute("PRAGMA quick_check").fetchall()[0][0]
    return {"ok": check == "ok" and not any(orphans.values()), "orphans": orphans, "check": check}


def export_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    current = active(conn)
    out = []
    for row in conn.execute("SELECT * FROM projects ORDER BY seq").fetchall():
        item = _view(conn, row, current)
        item["folders"] = _folders(conn, row["id"])
        out.append(item)
    return out
