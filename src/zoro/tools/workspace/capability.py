"""Explicit grant ownership and cooperative, awaited worker cancellation."""

import asyncio
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Self, cast

from zoro import platform
from zoro.contracts import Model
from zoro.platform import Feature, PlatformUnavailable
from zoro.tools.base import ToolError
from zoro.tools.workspace import backend
from zoro.tools.workspace.contracts import (
    WorkspaceFindArgs,
    WorkspaceFindResult,
    WorkspaceListArgs,
    WorkspaceListResult,
    WorkspaceReadArgs,
    WorkspaceReadResult,
)


class WorkspaceConfigurationError(ValueError):
    """Operator configuration cannot establish the requested grant."""


class WorkspaceUnavailable(PlatformUnavailable, WorkspaceConfigurationError):
    """D127: no workspace implementation on this platform; refused before any grant."""


async def _settle[T](task: asyncio.Task[T]) -> T:
    """Join an already-started worker even if cleanup receives repeated cancellation."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


MAX_BINARY_BYTES = 20_000_000


class _Bytes(Model):
    content: bytes


_BUSY_S = 5.0


@dataclass
class _Owner:
    root: backend.Root
    closed: bool = False
    active: asyncio.Task[Model] | None = None
    cancel: threading.Event | None = None
    closing: asyncio.Task[None] | None = None


@dataclass(frozen=True)
class WorkspaceCapability:
    _owner: _Owner

    @classmethod
    async def open(cls, root: Path) -> Self:
        if not platform.available(Feature.WORKSPACE):
            raise WorkspaceUnavailable(Feature.WORKSPACE)
        worker = asyncio.create_task(asyncio.to_thread(backend.fs().admit_root, root))
        try:
            admitted = await asyncio.shield(worker)
        except asyncio.CancelledError:
            try:
                admitted = await _settle(worker)
            except (ToolError, asyncio.CancelledError):
                pass
            else:
                await _settle(asyncio.create_task(asyncio.to_thread(admitted.handle.close)))
            raise
        except ToolError as exc:
            raise WorkspaceConfigurationError(str(exc)) from exc
        return cls(_Owner(admitted))

    @property
    def folder(self) -> Path:
        return Path(self._owner.root.final)

    async def __aenter__(self) -> Self:
        if self._owner.closed:
            raise ToolError("workspace_unavailable", "Workspace grant is closed")
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        owner = self._owner
        if owner.closing is None:
            owner.closed = True
            owner.closing = asyncio.create_task(self._close())
        await _settle(owner.closing)
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise asyncio.CancelledError()

    async def _close(self) -> None:
        owner = self._owner
        try:
            if owner.active is not None:
                if owner.cancel is not None:
                    owner.cancel.set()
                try:
                    await _settle(owner.active)
                except asyncio.CancelledError:
                    pass
        finally:
            await _settle(asyncio.create_task(asyncio.to_thread(owner.root.handle.close)))

    async def _work[T: Model](self, function: Callable[[threading.Event], T]) -> T:
        owner = self._owner
        if owner.closed:
            raise ToolError("workspace_unavailable", "Workspace grant is closed")
        until = asyncio.get_running_loop().time() + _BUSY_S
        while owner.active is not None:
            # The window reads the undo list by itself; an approved action waits for that briefly.
            left = until - asyncio.get_running_loop().time()
            if left <= 0:
                raise ToolError("workspace_limit", "Another workspace operation is active (busy)")
            await asyncio.wait([owner.active], timeout=left)
            await asyncio.sleep(0)  # Its own caller clears `active`.
            if owner.closed:
                raise ToolError("workspace_unavailable", "Workspace grant is closed")
        cancel = threading.Event()
        worker = asyncio.create_task(asyncio.to_thread(function, cancel))
        owner.active, owner.cancel = cast(asyncio.Task[Model], worker), cancel
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancel.set()
            try:
                await _settle(worker)
            except (asyncio.CancelledError, ToolError):
                pass
            raise
        finally:
            owner.active, owner.cancel = None, None

    async def read(self, args: WorkspaceReadArgs, call_id: str) -> WorkspaceReadResult:
        return await self._work(
            lambda flag: backend.fs().read(self._owner.root, args, call_id, flag)
        )

    async def read_bytes(self, path: str, limit: int = MAX_BINARY_BYTES) -> bytes:
        """One whole file of the grant, unchanged (documents, uploads). Same path checks as
        `read`; a file that changes while it is read is refused."""

        def work(flag: threading.Event) -> _Bytes:
            fs = backend.fs()
            handle, _, before = fs._open(self._owner.root, path, False, flag)
            try:
                content = bytearray()
                while chunk := fs.read_chunk(handle):
                    fs.check_cancel(flag)
                    content.extend(chunk)
                    if len(content) > limit:
                        raise ToolError("workspace_limit", f"File exceeds {limit:,} bytes")
                info = fs.file_info(handle)
                if fs._version(info) != fs._version(before):
                    raise ToolError("workspace_file_changed", "File changed while reading")
                fs._root_live(self._owner.root)
                return _Bytes(content=bytes(content))
            finally:
                handle.close()

        return (await self._work(work)).content

    async def find(self, args: WorkspaceFindArgs, call_id: str) -> WorkspaceFindResult:
        return await self._work(lambda flag: backend.fs().find(self._owner.root, args, flag))

    async def list(self, args: WorkspaceListArgs, call_id: str) -> WorkspaceListResult:
        return await self._work(
            lambda flag: backend.fs().list_directory(self._owner.root, args, call_id, flag)
        )
