"""The one owner of the SQLite connection (D89).

All database work runs on a single worker thread that opens, uses and closes the connection; the
asyncio loop only awaits a future, so a slow query can never stall it. The queue is bounded
(`StoreBusy` when full), a call cancelled while still queued never runs, a running call finishes
(cancellation is not rollback) and `close()` drains what was accepted, checkpoints the WAL and
joins the thread. Every job is one transaction: it commits whole or rolls back whole.
"""

import asyncio
import os
import queue
import sqlite3
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zoro.memory import schema
from zoro.memory.errors import (
    MemoryStoreError,
    StoreBusy,
    StoreClosed,
    StoreCorrupt,
    StoreForeign,
    StoreNewer,
    StoreScrubIncomplete,
    StoreUnavailable,
)
from zoro.memory.schema import Migration
from zoro.telemetry import event

__all__ = ["Database", "Migration"]

_JOIN_S = 30.0
_BUSY_MS = 2000
_SCRUB_BUSY_MS = 500  # How long a scrub waits for an outside reader before saying so.


class Database:
    def __init__(self, path: Path, max_queue: int, migrations: tuple[Migration, ...]):
        self.path = path
        self.max_queue = max_queue
        self._migrations = migrations
        self._version = 0
        self.upgrade_backup: Path | None = None
        self._queue: queue.Queue[
            tuple[Callable[[sqlite3.Connection], Any], Any, Any, bool] | None
        ] = queue.Queue()
        self._lock = threading.Lock()
        self._scrub_pending = False  # A delete committed but the WAL could not be cleared yet.
        self._waiting = 0  # Accepted jobs the worker has not taken yet; never above max_queue.
        self._closing = False
        self._closer: asyncio.Task[None] | None = None
        self._thread = threading.Thread(target=self._serve, name="zoro-memory-db", daemon=True)
        self._ready: asyncio.Future[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    @classmethod
    async def open(
        cls,
        path: Path | str,
        *,
        max_queue: int = schema.DEFAULT_QUEUE,
        migrations: Sequence[Migration] | None = None,
    ) -> "Database":
        chosen = tuple(migrations if migrations is not None else schema.MIGRATIONS)
        if [m.version for m in chosen] != list(range(1, len(chosen) + 1)):
            raise ValueError("Migrations must be numbered 1..N without gaps")
        if max_queue < 1:
            raise ValueError("max_queue must be at least 1")
        db = cls(Path(path), max_queue, chosen)
        loop = asyncio.get_running_loop()
        db._loop = loop
        db._ready = loop.create_future()
        db._thread.start()
        try:
            await db._ready
        except BaseException:
            # Open failed or was cancelled: the thread ends by itself; never leave it behind.
            db._closing = True
            db._queue.put(None)
            await asyncio.shield(asyncio.to_thread(db._thread.join, _JOIN_S))
            raise
        return db

    @property
    def schema_version(self) -> int:
        return self._version

    async def run[T](self, job: Callable[[sqlite3.Connection], T]) -> T:
        """Run `job(connection)` as one transaction on the worker thread."""
        return await self._submit(job, True)

    async def compact(self) -> None:
        """Rewrite the file and truncate the WAL, outside any transaction, so deleted rows leave
        the disk (VACUUM cannot run inside one). Used after a wipe."""

        def vacuum(conn: sqlite3.Connection) -> None:
            conn.execute("VACUUM")
            self._scrub_now(conn)

        await self._submit(vacuum, False)

    async def scrub(self) -> None:
        """Clear the WAL after a delete, so the deleted text is gone from the open file state too
        (secure_delete zeroes the page, but older WAL frames still hold the words until the log is
        checkpointed and truncated). Raises `StoreScrubIncomplete` if an outside reader keeps the
        log in use; the next job tries again, and `close()` does too."""
        await self._submit(self._scrub_now, False)

    def _scrub_now(self, conn: sqlite3.Connection) -> None:
        conn.execute(f"PRAGMA busy_timeout={_SCRUB_BUSY_MS}")
        try:
            busy = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        finally:
            conn.execute(f"PRAGMA busy_timeout={_BUSY_MS}")
        if busy:
            self._scrub_pending = True
            raise StoreScrubIncomplete()
        self._scrub_pending = False

    async def _submit[T](self, job: Callable[[sqlite3.Connection], T], transaction: bool) -> T:
        if self._closing:
            raise StoreClosed()
        loop = asyncio.get_running_loop()
        future: asyncio.Future[T] = loop.create_future()
        with self._lock:
            if self._waiting >= self.max_queue:
                raise StoreBusy()
            self._waiting += 1
            self._queue.put((job, future, loop, transaction))
        return await future

    async def close(self) -> None:
        """Stop accepting work, finish what was accepted, checkpoint, close, join. Idempotent."""
        self._closing = True
        if self._closer is None:
            self._closer = asyncio.get_running_loop().create_task(self._shutdown())
        await asyncio.shield(self._closer)

    async def _shutdown(self) -> None:
        self._queue.put(None)
        await asyncio.to_thread(self._thread.join, _JOIN_S)
        if self._thread.is_alive():
            raise MemoryStoreError("The memory worker did not stop in time")

    # ---------------------------------------------------------------- worker thread

    def _serve(self) -> None:
        try:
            conn = self._connect()
        except BaseException as exc:
            self._tell(self._ready, exc=exc)
            return
        self._tell(self._ready, value=None)
        try:
            while (item := self._queue.get()) is not None:
                job, future, loop, transaction = item
                with self._lock:
                    self._waiting -= 1
                if future.cancelled():
                    continue  # Cancelled while queued: it never runs.
                if self._scrub_pending:
                    try:
                        self._scrub_now(conn)  # Finish what the last delete could not.
                    except (StoreScrubIncomplete, sqlite3.Error):
                        pass
                try:
                    value = self._execute(conn, job) if transaction else job(conn)
                except BaseException as exc:
                    self._deliver(loop, future, exc=_typed(exc))
                else:
                    self._deliver(loop, future, value=value)
        finally:
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass  # The file stays valid; the next open replays the WAL.
            conn.close()

    @staticmethod
    def _execute[T](conn: sqlite3.Connection, job: Callable[[sqlite3.Connection], T]) -> T:
        conn.execute("BEGIN IMMEDIATE")
        try:
            value = job(conn)
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
        return value

    def _tell(self, future: Any, *, value: Any = None, exc: BaseException | None = None) -> None:
        loop = self._loop
        if loop is not None:
            self._deliver(loop, future, value=value, exc=_typed(exc) if exc else None)

    @staticmethod
    def _deliver(
        loop: asyncio.AbstractEventLoop,
        future: Any,
        *,
        value: Any = None,
        exc: BaseException | None = None,
    ) -> None:
        def settle() -> None:
            if future.done():
                return
            if exc is not None:
                future.set_exception(exc)
            else:
                future.set_result(value)

        try:
            loop.call_soon_threadsafe(settle)
        except RuntimeError:
            pass  # The loop is gone; nobody is waiting.

    def _connect(self) -> sqlite3.Connection:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise StoreUnavailable() from exc
        if self.path.is_dir():
            raise StoreUnavailable()
        if self.path.exists() and not os.access(self.path, os.W_OK):
            # In WAL mode a read-only file would seem to work until its first checkpoint, then
            # keep its data only in the WAL. Refuse it now, untouched.
            raise StoreUnavailable(
                "The memory file can't be written (is it read-only?); it was left untouched"
            )
        try:
            conn = sqlite3.connect(self.path, isolation_level=None, timeout=_BUSY_MS / 1000)
        except sqlite3.Error as exc:
            raise StoreUnavailable() from exc
        try:
            conn.row_factory = sqlite3.Row
            self._prepare(conn)
        except BaseException:
            conn.close()
            raise
        return conn

    def _prepare(self, conn: sqlite3.Connection) -> None:
        try:
            application = conn.execute("PRAGMA application_id").fetchone()[0]
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            fresh = application == 0 and version == 0
            if fresh and conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0]:
                raise StoreForeign()
            if not fresh and application != schema.APPLICATION_ID:
                raise StoreForeign()
            newest = self._migrations[-1].version
            if version > newest:
                raise StoreNewer()
            if not fresh and conn.execute("PRAGMA quick_check").fetchall()[0][0] != "ok":
                raise StoreCorrupt()
            if fresh:
                mode = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
                if str(mode).lower() != "wal":
                    raise StoreUnavailable()
            for pragma in (
                "synchronous=FULL",
                "foreign_keys=ON",
                "secure_delete=ON",
                "trusted_schema=OFF",
                f"busy_timeout={_BUSY_MS}",
                "journal_size_limit=4194304",
                "wal_autocheckpoint=256",
                "cell_size_check=ON",
            ):
                conn.execute(f"PRAGMA {pragma}")
            self._migrate(conn, version)
        except sqlite3.OperationalError as exc:
            raise StoreUnavailable() from exc
        except sqlite3.DatabaseError as exc:
            raise StoreCorrupt() from exc

    def _migrate(self, conn: sqlite3.Connection, version: int) -> None:
        if 0 < version < self._migrations[-1].version:
            from zoro.storage import backup_path

            target = None
            try:
                target = backup_path(self.path)
                saved = sqlite3.connect(target)
                try:
                    conn.backup(saved)  # Includes committed WAL rows, unlike a file copy.
                    saved.execute("PRAGMA journal_mode=DELETE")
                finally:
                    saved.close()
                with target.open("rb+") as stream:
                    os.fsync(stream.fileno())
                self.upgrade_backup = target
            except BaseException:
                if target is not None:
                    target.unlink(missing_ok=True)
                raise MemoryStoreError(
                    "The memory backup failed; no upgrade was attempted"
                ) from None
        for migration in self._migrations:
            if migration.version <= version:
                continue
            conn.execute("BEGIN IMMEDIATE")
            try:
                for statement in migration.statements:
                    conn.execute(statement)
                if migration.version == 1:
                    conn.execute(f"PRAGMA application_id = {schema.APPLICATION_ID}")
                conn.execute(f"PRAGMA user_version = {migration.version}")
                conn.execute(
                    "INSERT INTO schema_history(version, applied_at, description) VALUES (?, ?, ?)",
                    (
                        migration.version,
                        datetime.now(UTC).isoformat(timespec="seconds"),
                        migration.description,
                    ),
                )
                conn.execute("COMMIT")
            except BaseException as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise MemoryStoreError(
                    "A memory file upgrade failed and was rolled back; the file is unchanged"
                ) from exc
            event("memory_migrated", version=migration.version)
        self._version = self._migrations[-1].version


def _typed(exc: BaseException) -> BaseException:
    """A store failure with fixed text. Domain refusals and ordinary errors pass through."""
    if isinstance(exc, MemoryStoreError):
        return exc
    if isinstance(exc, sqlite3.OperationalError):
        typed = MemoryStoreError("The memory store could not complete that")
    elif isinstance(exc, sqlite3.DatabaseError) and "malformed" in str(exc):
        typed = StoreCorrupt()
    elif isinstance(exc, sqlite3.Error):
        typed = MemoryStoreError("The memory store reported an error")
    else:
        return exc
    typed.__cause__ = exc
    return typed
