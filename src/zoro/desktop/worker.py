"""The one thread that owns UI Automation (D54). The asyncio loop never touches COM.

Jobs go through a bounded queue: a full queue refuses at once (desktop_busy), never waits.
A job that has not started when its caller gives up is skipped. A job already inside a COM
call cannot be interrupted; its result is discarded.
"""

import asyncio
import concurrent.futures
import queue
import threading
from collections.abc import Callable
from typing import Any

from zoro.desktop.backend import DesktopBackend, DesktopError

type Job = tuple[concurrent.futures.Future[Any], Callable[[DesktopBackend], Any]]


class UiaWorker:
    def __init__(
        self, factory: Callable[[], DesktopBackend], *, queue_size: int = 4, name: str = "zoro-uia"
    ):
        self._factory = factory
        self._jobs: queue.Queue[Job | None] = queue.Queue(maxsize=queue_size)
        self._ready: concurrent.futures.Future[None] = concurrent.futures.Future()
        self._thread = threading.Thread(target=self._main, name=name, daemon=True)
        self._closed = False

    async def start(self, timeout_s: float = 30.0) -> None:
        self._thread.start()
        try:
            async with asyncio.timeout(timeout_s):
                await asyncio.wrap_future(self._ready)
        except TimeoutError:
            raise DesktopError("desktop_unavailable", "UI Automation did not start") from None

    async def call[T](self, job: Callable[[DesktopBackend], T], timeout_s: float) -> T:
        if self._closed:
            raise DesktopError("desktop_unavailable", "Desktop control is closed")
        future: concurrent.futures.Future[T] = concurrent.futures.Future()
        try:
            self._jobs.put_nowait((future, job))
        except queue.Full:
            raise DesktopError("desktop_busy", "Desktop control is busy; try again") from None
        try:
            async with asyncio.timeout(timeout_s):
                return await asyncio.wrap_future(future)
        except TimeoutError:
            future.cancel()  # Skipped if it has not started; discarded if it has.
            raise DesktopError(
                "desktop_timeout",
                f"Desktop call exceeded {timeout_s:g} s; a started action may still complete",
            ) from None

    async def close(self, timeout_s: float = 5.0) -> None:
        """Skip queued jobs, stop after the running one, release the backend."""
        self._closed = True
        while True:
            try:
                item = self._jobs.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                item[0].cancel()
        self._jobs.put_nowait(None)
        if self._thread.ident is not None:
            await asyncio.to_thread(self._thread.join, timeout_s)

    def _main(self) -> None:
        try:
            backend = self._factory()
        except DesktopError as exc:
            self._ready.set_exception(exc)
            return
        except Exception:
            self._ready.set_exception(
                DesktopError("desktop_unavailable", "UI Automation could not start")
            )
            return
        self._ready.set_result(None)
        try:
            while (item := self._jobs.get()) is not None:
                future, job = item
                if not future.set_running_or_notify_cancel():
                    continue
                try:
                    future.set_result(job(backend))
                except BaseException as exc:  # Delivered to the awaiting caller.
                    future.set_exception(exc)
        finally:
            try:
                backend.close()
            except Exception:
                pass
