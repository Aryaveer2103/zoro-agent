"""One worker thread for a folder of Zoro's own small files (D98).

All disk work for the journal, the queue, the schedules and the ledger runs here, never on the
asyncio loop. The queue is bounded (`Busy` beyond it), jobs run in the order accepted, `close()`
drains what was accepted and joins the thread, and `abandon()` (crash tests only) drops the queue
as a killed process would.

With a `lock` file (D182) every job also holds that file's lock, so the window and a routine that
the background service started can use the same folder at the same time, one job after the other.
"""

import asyncio
import contextlib
import json
import os
import queue
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from pathlib import Path
from typing import Any

QUEUE = 256
JOIN_S = 10.0


class Closed(Exception):
    """The worker was closed."""


class Busy(Exception):
    """The worker's queue is full."""


class Worker:
    def __init__(self, name: str, lock: Path | None = None):
        self._file_lock = lock
        self._queue: queue.Queue[tuple[Callable[[], Any], Future[Any] | None] | None] = queue.Queue(
            maxsize=QUEUE
        )
        self._thread = threading.Thread(target=self._serve, name=name, daemon=True)
        self._started = False
        self._closed = False
        self._lock = threading.Lock()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def alive(self) -> bool:
        return self._thread.is_alive()

    def _serve(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            job, future = item
            if future is not None and not future.set_running_or_notify_cancel():
                continue  # Cancelled while queued: it never runs. A running job finishes.
            try:
                with one_at_a_time(self._file_lock):
                    result = job()
            except BaseException as exc:
                if future is not None:
                    future.set_exception(exc)
                continue
            if future is not None:
                future.set_result(result)

    def _start(self) -> None:
        with self._lock:
            if self._closed:
                raise Closed
            if not self._started:
                self._started = True
                self._thread.start()

    async def call[T](self, job: Callable[[], T]) -> T:
        self._start()
        future: Future[T] = Future()
        try:
            self._queue.put_nowait((job, future))
        except queue.Full:
            raise Busy from None
        return await asyncio.wrap_future(future)

    def enqueue(self, job: Callable[[], Any], on_error: Callable[[BaseException], None]) -> None:
        """Fire and forget, in order with every `call`. A job that fails reports to on_error."""
        try:
            self._start()
        except Closed as exc:
            on_error(exc)
            return

        def guarded() -> None:
            try:
                job()
            except BaseException as exc:
                on_error(exc)

        try:
            self._queue.put_nowait((guarded, None))
        except queue.Full:
            on_error(Busy())

    def abandon(self) -> None:
        with self._lock:
            self._closed = True
            started = self._started
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        if started:
            self._queue.put(None)
            self._thread.join(JOIN_S)

    async def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            started = self._started
        if started:
            self._queue.put((lambda: None, None))
            self._queue.put(None)
            await asyncio.to_thread(self._thread.join, JOIN_S)


@contextlib.contextmanager
def one_at_a_time(lock: Path | None) -> Iterator[None]:
    """Between programs, for one short file job. The kernel frees it when a program dies."""
    if lock is None or sys.platform == "win32":  # There is no background service on Windows.
        yield
        return
    import fcntl

    lock.parent.mkdir(parents=True, exist_ok=True)
    handle = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def write_atomic(path: Path, data: bytes) -> None:
    """Whole file to a temporary name in the same folder, flushed, then replaced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def append_line(path: Path, record: dict[str, Any], max_bytes: int) -> None:
    """One JSON line, flushed and fsynced. Refuses a record that would pass `max_bytes`."""
    from zoro.storage import before_write
    from zoro.storage import record as stamped

    before_write(path, lines=True, limit=max_bytes)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(stamped(record), ensure_ascii=True, separators=(",", ":")) + "\n").encode()
    size = path.stat().st_size if path.exists() else 0
    if size + len(data) > max_bytes:
        raise OSError("file is full")
    if size:
        with path.open("rb+") as stream:
            raw = stream.read()
            if not raw.endswith(b"\n"):  # A torn last line from a crash: cut it off first.
                stream.truncate(raw.rfind(b"\n") + 1)
    with path.open("ab") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def read_lines(path: Path, max_bytes: int) -> tuple[list[dict[str, Any]], bool]:
    """(records, a torn last line was ignored). Damage elsewhere raises ValueError."""
    if not path.exists():
        return [], False
    if path.stat().st_size > max_bytes:
        raise ValueError("file is too large")
    lines = path.read_bytes().split(b"\n")
    torn = lines[-1] != b""
    records: list[dict[str, Any]] = []
    for number, line in enumerate(lines[:-1], start=1):
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as exc:
            raise ValueError(f"record {number} is not readable") from exc
        if not isinstance(record, dict):
            raise ValueError(f"record {number} is not a record")
        from zoro.storage import check

        check(record)
        records.append({k: v for k, v in record.items() if k != "_format_version"})
    return records, torn
