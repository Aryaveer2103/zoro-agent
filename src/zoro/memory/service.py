"""The async face of the store: what the shell holds (D89). Every method validates its input on the
loop, then does its database work as one job on the worker thread. Nothing here is authority."""

import asyncio
import os
import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zoro.agent.state import AgentState, Status
from zoro.memory import (
    adapt,
    artifacts,
    data,
    metrics,
    profile,
    projects,
    runs,
    schema,
    shortcuts,
    skills,
)
from zoro.memory.db import Database
from zoro.memory.errors import MemoryRefused, StoreScrubIncomplete
from zoro.memory.ids import check_id, check_scope, stamp
from zoro.platform import local_data
from zoro.product import DATA_FOLDER


def default_path() -> Path | None:
    """Where the shell keeps memory: %LOCALAPPDATA%/Zoro/memory/zoro-memory.db.

    Two switches for measurement (Phase T): ZORO_MEMORY=off runs with no memory at all, and
    ZORO_MEMORY_DB=<absolute .db path> uses another file (for example a seeded fixture store).
    A bad ZORO_MEMORY_DB raises ValueError; the shell then reports it and runs without memory."""
    if os.environ.get("ZORO_MEMORY", "").strip().casefold() == "off":
        return None
    override = os.environ.get("ZORO_MEMORY_DB")
    if override:
        path = Path(override)
        if not path.is_absolute() or path.suffix.lower() != ".db" or path.is_dir():
            raise ValueError("ZORO_MEMORY_DB must be the absolute path of a .db file")
        return path
    local = local_data()  # D127: LOCALAPPDATA on Windows; XDG data dir on Linux
    return Path(local) / DATA_FOLDER / "memory" / "zoro-memory.db" if local else None


class MemoryService:
    def __init__(
        self,
        db: Database,
        *,
        max_runs: int,
        max_memories: int,
        max_skills: int,
        max_projects: int,
    ):
        self._db = db
        self._max_projects = max_projects
        self._max_runs = max_runs
        self._max_memories = max_memories
        self._max_skills = max_skills
        self.kind: shortcuts.Kind | None = None  # The last task as something to repeat (D179).

    @classmethod
    async def open(
        cls,
        path: Path | str,
        *,
        max_runs: int = schema.MAX_RUNS,
        max_memories: int = schema.MAX_MEMORIES,
        max_skills: int = schema.MAX_SKILLS,
        max_projects: int = schema.MAX_PROJECTS,
        max_queue: int = schema.DEFAULT_QUEUE,
    ) -> "MemoryService":
        db = await Database.open(path, max_queue=max_queue)
        return cls(
            db,
            max_runs=max_runs,
            max_memories=max_memories,
            max_skills=max_skills,
            max_projects=max_projects,
        )

    @property
    def path(self) -> Path:
        return self._db.path

    @property
    def schema_version(self) -> int:
        return self._db.schema_version

    async def close(self) -> None:
        await self._db.close()

    async def _run[T](self, job: Callable[[sqlite3.Connection], T]) -> T:
        return await self._db.run(job)

    # ------------------------------------------------------------------ history (6.1)

    async def record_run(
        self,
        state: AgentState,
        *,
        project_id: str | None = None,
        skill: tuple[str, int] | None = None,
    ) -> None:
        scope, cap = check_scope(project_id), self._max_runs
        # Summarising and redacting the run is CPU work: it happens on the worker, not the loop.
        # The run is over, so nothing mutates `state` while the worker reads it.
        self.kind = None
        _, pruned = await self._run(
            lambda conn: runs.store_run(conn, runs.prepare_run(state, scope, skill), cap)
        )
        if skill is None and state.status == Status.COMPLETED:
            now = stamp()

            def learn(conn: sqlite3.Connection) -> shortcuts.Kind | None:
                shortcuts.keep_notes(conn, scope, state, now)
                return shortcuts.count(conn, scope, state, now)

            self.kind = await self._run(learn)
        if pruned:
            await self._db.scrub()  # A pruned run is a deleted run: its text leaves the WAL too.

    async def list_runs(
        self,
        project_id: str | None = None,
        *,
        limit: int = schema.PAGE_SIZE,
        before: int | None = None,
    ) -> dict[str, Any]:
        scope = check_scope(project_id)
        return await self._run(lambda conn: runs.list_runs(conn, scope, limit, before))

    async def search_runs(
        self,
        query: str,
        project_id: str | None = None,
        *,
        limit: int = schema.PAGE_SIZE,
        offset: int = 0,
    ) -> dict[str, Any]:
        scope = check_scope(project_id)
        return await self._run(lambda conn: runs.search_runs(conn, scope, query, limit, offset))

    async def get_run(self, run_id: str, project_id: str | None = None) -> dict[str, Any] | None:
        scope = check_scope(project_id)
        return await self._run(lambda conn: runs.get_run(conn, scope, run_id))

    async def set_run_note(self, run_id: str, note: str, project_id: str | None = None) -> bool:
        scope = check_scope(project_id)
        return await self._run(lambda conn: runs.set_note(conn, scope, run_id, note))

    async def delete_run(self, run_id: str, project_id: str | None = None) -> bool:
        scope = check_scope(project_id)
        check_id(run_id, "run")
        return await self._deleted(lambda conn: runs.delete_run(conn, scope, run_id))

    async def _deleted[T](self, job: Callable[[sqlite3.Connection], T]) -> T:
        """A deletion is reported as done only once its text has left the open file's WAL too."""
        done = await self._run(job)
        if done:
            await self._db.scrub()
        return done

    async def counts(self) -> dict[str, int]:
        return await self._run(data.counts)

    # ------------------------------------------------------------------ profile memory (6.2)

    async def add_memory(
        self, content: str, kind: str, project_id: str | None = None
    ) -> dict[str, Any]:
        """Something the person typed: stated by them, usable at once."""
        scope, now, limit = check_scope(project_id), stamp(), self._max_memories
        return await self._run(
            lambda conn: profile.add_stated(conn, scope, content, kind, now, limit)
        )

    async def propose_inferred(
        self,
        content: str,
        kind: str,
        *,
        source_ref: str,
        project_id: str | None = None,
        source_run_id: str | None = None,
        source_excerpt: str = "",
        source_kind: str | None = None,
        topic: str | None = None,
    ) -> dict[str, Any]:
        """Something Zoro worked out. It is stored and shown, and is not used until confirmed."""
        scope, now, limit = check_scope(project_id), stamp(), self._max_memories
        return await self._run(
            lambda conn: profile.propose_inferred(
                conn,
                scope,
                content,
                kind,
                source_run_id=source_run_id,
                source_ref=source_ref,
                source_excerpt=source_excerpt,
                source_kind=source_kind,
                topic=topic,
                confirmed_at=None,
                now=now,
                limit=limit,
            )
        )

    async def list_memories(
        self,
        project_id: str | None = None,
        *,
        state: str = "all",
        limit: int = schema.PAGE_SIZE,
        offset: int = 0,
    ) -> dict[str, Any]:
        scope = check_scope(project_id)
        return await self._run(
            lambda conn: profile.list_memories(conn, scope, state, limit, offset)
        )

    async def search_memories(
        self,
        query: str,
        project_id: str | None = None,
        *,
        state: str = "all",
        limit: int = schema.PAGE_SIZE,
        offset: int = 0,
    ) -> dict[str, Any]:
        scope = check_scope(project_id)
        return await self._run(
            lambda conn: profile.search_memories(conn, scope, query, state, limit, offset)
        )

    async def get_memory(
        self, memory_id: str, project_id: str | None = None, *, revisions_offset: int = 0
    ) -> dict[str, Any] | None:
        """One memory and a page (REVISION_PAGE) of its earlier wordings from `revisions_offset`."""
        scope = check_scope(project_id)
        return await self._run(
            lambda conn: profile.get_memory(conn, scope, memory_id, revisions_offset)
        )

    async def edit_memory(
        self, memory_id: str, content: str, project_id: str | None = None
    ) -> dict[str, Any]:
        scope, now = check_scope(project_id), stamp()
        return await self._run(
            lambda conn: profile.edit_memory(conn, scope, memory_id, content, now)
        )

    async def confirm_memory(
        self, memory_id: str, expected_hash: str, project_id: str | None = None
    ) -> dict[str, Any]:
        """The person confirmed this exact version (the hash comes from the card they saw)."""
        scope, now = check_scope(project_id), stamp()
        return await self._run(
            lambda conn: profile.confirm_memory(conn, scope, memory_id, expected_hash, now)
        )

    async def delete_memory(self, memory_id: str, project_id: str | None = None) -> bool:
        scope = check_scope(project_id)
        return await self._deleted(lambda conn: profile.delete_memory(conn, scope, memory_id))

    async def recall(
        self, goal: str, project_id: str | None = None, *, project_name: str | None = None
    ) -> profile.Recall:
        """Bounded, scoped, labelled-as-data memory for one task (D91)."""
        scope = check_scope(project_id)
        label = (
            "personal"
            if scope is None
            else f"project {project_name or ''} and personal".replace("  ", " ")
        )
        return await self._run(lambda conn: profile.recall(conn, scope, goal, scope_label=label))

    async def remembered(
        self, project_id: str | None = None, limit: int = schema.REMEMBERED_ITEMS
    ) -> list[dict[str, Any]]:
        scope = check_scope(project_id)
        return await self._run(lambda conn: profile.remembered(conn, scope, min(limit, 10)))

    # ------------------------------------------------------------------ shortcuts, app notes (D179)

    async def phrases(self, project_id: str | None = None) -> list[shortcuts.Spoken]:
        scope = check_scope(project_id)
        return await self._run(lambda conn: shortcuts.phrases(conn, scope))

    async def app_notes(self) -> dict[str, Any]:
        return {"notes": await self._run(shortcuts.notes)}

    async def add_app_note(self, app: str, note: str) -> dict[str, Any]:
        return await self._run(lambda conn: shortcuts.put_note(conn, app, note, stamp()))

    async def edit_app_note(self, note_id: str, note: str) -> dict[str, Any]:
        return await self._run(lambda conn: shortcuts.edit_note(conn, note_id, note, stamp()))

    async def delete_app_note(self, note_id: str) -> bool:
        return await self._deleted(lambda conn: shortcuts.delete_note(conn, note_id))

    # ------------------------------------------------------------------ learned skills (6.3)

    async def save_skill(
        self,
        draft: skills.SkillDraft,
        name: str,
        description: str,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Store a draft the person approved on a card, as version 1."""
        scope, now, limit = check_scope(project_id), stamp(), self._max_skills
        return await self._run(
            lambda conn: skills.save_skill(conn, scope, draft, name, description, now, limit)
        )

    async def skill_name_taken(self, name: str, project_id: str | None = None) -> bool:
        scope = check_scope(project_id)
        return await self._run(lambda conn: skills.name_taken(conn, scope, name))

    async def list_skills(
        self,
        project_id: str | None = None,
        *,
        limit: int = schema.PAGE_SIZE,
        offset: int = 0,
    ) -> dict[str, Any]:
        scope = check_scope(project_id)
        return await self._run(lambda conn: skills.list_skills(conn, scope, limit, offset))

    async def search_skills(
        self,
        query: str,
        project_id: str | None = None,
        *,
        limit: int = schema.PAGE_SIZE,
        offset: int = 0,
    ) -> dict[str, Any]:
        scope = check_scope(project_id)
        return await self._run(lambda conn: skills.search_skills(conn, scope, query, limit, offset))

    async def get_skill(
        self, skill_id: str, project_id: str | None = None, *, version: int | None = None
    ) -> dict[str, Any] | None:
        scope = check_scope(project_id)
        return await self._run(lambda conn: skills.get_skill(conn, scope, skill_id, version))

    async def edit_skill(
        self,
        skill_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        defaults: dict[str, str | None] | None = None,
        phrases: list[str] | None = None,
        change_note: str = "",
        project_id: str | None = None,
    ) -> dict[str, Any]:
        scope, now = check_scope(project_id), stamp()
        return await self._run(
            lambda conn: skills.edit_skill(
                conn,
                scope,
                skill_id,
                name=name,
                description=description,
                defaults=defaults,
                phrases=phrases,
                change_note=change_note,
                now=now,
            )
        )

    async def set_skill_enabled(
        self, skill_id: str, on: bool, project_id: str | None = None
    ) -> dict[str, Any]:
        scope, now = check_scope(project_id), stamp()
        return await self._run(lambda conn: skills.set_enabled(conn, scope, skill_id, on, now))

    async def delete_skill(self, skill_id: str, project_id: str | None = None) -> bool:
        scope = check_scope(project_id)
        return await self._deleted(lambda conn: skills.delete_skill(conn, scope, skill_id))

    async def skill_for_replay(
        self, skill_id: str, params: dict[str, str], project_id: str | None = None
    ) -> skills.Replay:
        """A skill ready to replay: present, on, intact, clean, with its parameters bound."""
        scope = check_scope(project_id)
        return await self._run(lambda conn: skills.for_replay(conn, scope, skill_id, params))

    # ------------------------------------------------------------------ projects (6.5)

    async def create_project(self, name: str, description: str = "") -> dict[str, Any]:
        now, limit = stamp(), self._max_projects
        return await self._run(lambda conn: projects.create(conn, name, description, now, limit))

    async def list_projects(self) -> list[dict[str, Any]]:
        return await self._run(projects.list_all)

    async def get_project(self, project_id: str) -> dict[str, Any] | None:
        return await self._run(lambda conn: projects.get(conn, project_id))

    async def edit_project(
        self, project_id: str, *, name: str | None = None, description: str | None = None
    ) -> dict[str, Any]:
        now = stamp()
        return await self._run(lambda conn: projects.edit(conn, project_id, name, description, now))

    async def add_project_folder(self, project_id: str, path: str) -> dict[str, Any]:
        """Note a folder with the project. Text only: nothing is opened, checked or granted."""
        now = stamp()
        return await self._run(lambda conn: projects.add_folder(conn, project_id, path, now))

    async def remove_project_folder(self, project_id: str, folder_id: str) -> bool:
        return await self._deleted(lambda conn: projects.remove_folder(conn, project_id, folder_id))

    async def delete_project(self, project_id: str) -> dict[str, int]:
        """Delete the project and everything scoped to it (memories, skills, runs, notes)."""
        return await self._deleted(lambda conn: projects.delete(conn, project_id))

    async def set_active_project(self, project_id: str | None) -> None:
        await self._run(lambda conn: projects.set_active(conn, project_id))

    async def active_project(self) -> str | None:
        return await self._run(projects.active)

    async def project_status(self, project_id: str) -> dict[str, Any]:
        return await self._run(lambda conn: projects.status(conn, project_id))

    async def find_project(self, name: str) -> str | None:
        return await self._run(lambda conn: projects.find(conn, name))

    async def project_names(self) -> dict[str, str]:
        return await self._run(projects.names)

    async def integrity(self) -> dict[str, Any]:
        return await self._run(projects.integrity)

    # ------------------------------------------------------------------ adaptation (6.4)

    async def propose_correction(
        self,
        text: str,
        *,
        run_id: str | None = None,
        skill: tuple[str, int] | None = None,
        project_id: str | None = None,
    ) -> adapt.Correction:
        """Read a correction into one exact proposed change. Stores nothing."""
        scope = check_scope(project_id)
        return await self._run(lambda conn: adapt.propose(conn, scope, text, run_id, skill))

    async def apply_correction(
        self, correction: adapt.Correction, project_id: str | None = None
    ) -> dict[str, Any]:
        """Make the change the person confirmed on a card, or refuse because it went stale."""
        scope, now, limit = check_scope(project_id), stamp(), self._max_memories
        return await self._run(lambda conn: adapt.apply(conn, scope, correction, now, limit))

    async def metric_rows(self, limit: int = metrics.MAX_ROWS) -> list[dict[str, Any]]:
        return await self._run(lambda conn: metrics.rows(conn, limit))

    async def metrics_csv(self) -> str:
        return metrics.to_csv(await self.metric_rows())

    # ------------------------------------------------------------------ your data (6.2)

    async def export_text(self) -> str:
        return await self._run(lambda conn: "".join(data.iter_export(conn)))

    async def export_to(self, path: Path | str) -> None:
        """Stream the export to a .json file, replacing it atomically."""
        target = Path(path)
        if target.suffix.lower() != ".json":
            raise MemoryRefused("Export to a .json file")

        def write(conn: sqlite3.Connection) -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            # Created exclusively with an unpredictable name: a file that was already there is never
            # overwritten, and only this file is ever removed here.
            descriptor, name = tempfile.mkstemp(
                prefix=f".{target.stem}-", suffix=".tmp", dir=target.parent
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
                    for chunk in data.iter_export(conn):
                        stream.write(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(name, target)
            finally:
                Path(name).unlink(missing_ok=True)

        await self._run(write)

    async def wipe(self, artifact_root: Path | str | None = None) -> dict[str, int]:
        """Delete everything Phase 6 keeps: rows, search text, the file's free pages and WAL, and,
        when the trusted artifact root is given, Zoro's own run folders under it (they hold goals
        and page text and outlive their rows), plus upgrade backups beside this database
        and in those run folders. `artifact_items_left` counts what could not be deleted;
        the caller must not call the wipe complete while it is not zero."""
        deleted = await self._run(data.wipe)
        incomplete: StoreScrubIncomplete | None = None
        try:
            await self._db.compact()
        except StoreScrubIncomplete as exc:
            incomplete = exc
        backups_left = await asyncio.to_thread(artifacts.purge_backups, self.path.parent)
        purged = artifacts.Purged(0, 0)
        if artifact_root is not None:
            purged = await asyncio.to_thread(artifacts.purge, artifact_root)
        deleted["artifact_folders"] = purged.folders
        deleted["artifact_items_left"] = backups_left + purged.left
        if incomplete is not None:
            raise incomplete
        return deleted
