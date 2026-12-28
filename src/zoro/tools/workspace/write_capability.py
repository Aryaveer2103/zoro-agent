"""Separate create-only grant; reuses the read grant's awaited worker lifecycle."""

import asyncio
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from zoro import platform
from zoro.platform import Feature
from zoro.tools.base import ToolError
from zoro.tools.workspace import backend
from zoro.tools.workspace.capability import (
    WorkspaceCapability,
    WorkspaceConfigurationError,
    WorkspaceUnavailable,
)
from zoro.tools.workspace.contracts import (
    MAX_OBSERVATION_BYTES,
    WorkspaceCreateResult,
    observation_bytes,
)


@dataclass(frozen=True)
class WorkspaceWriteCapability:
    _read: WorkspaceCapability  # Private lifecycle owner, never registered as read authority.

    @classmethod
    async def open(cls, root: Path) -> Self:
        if not platform.available(Feature.WORKSPACE):
            raise WorkspaceUnavailable(Feature.WORKSPACE)
        text = str(root)
        if len(text.encode("utf-16-le", errors="surrogatepass")) > 4096 or len(root.parts) > 33:
            raise WorkspaceConfigurationError("Workspace write root exceeds configuration bounds")
        try:
            backend.check_write_api()  # Required write primitives must exist before registration.
        except (ToolError, AttributeError) as exc:
            raise WorkspaceConfigurationError(
                "--workspace-write-root requires Windows local NTFS and write APIs"
                if backend.case_insensitive()
                else "--workspace-write-root requires a local filesystem and renameat2"
            ) from exc
        return cls(await WorkspaceCapability.open(root))

    @property
    def folder(self) -> Path:
        return Path(self._read._owner.root.final)

    async def __aenter__(self) -> Self:
        await self._read.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._read.aclose()

    def require_same_root(self, read: WorkspaceCapability) -> None:
        left, right = self._read._owner.root, read._owner.root
        fs = backend.fs()
        fs._root_live(left)
        fs._root_live(right)
        if left.identity != right.identity or not fs._same(left.final, right.final):
            raise WorkspaceConfigurationError(
                "Read and write workspace flags must name the same root"
            )

    async def create(
        self,
        path: str,
        payload: bytes,
        digest: str,
        call_id: str,
    ) -> WorkspaceCreateResult:
        receipt = WorkspaceCreateResult(path=path, size_bytes=len(payload), content_sha256=digest)
        if observation_bytes(call_id, "workspace.create", receipt) > MAX_OBSERVATION_BYTES:
            raise ToolError("workspace_limit", "Workspace receipt exceeds observation budget")
        cleanup: list[ToolError] = []  # At most one error from this one worker.

        def work(flag: threading.Event) -> WorkspaceCreateResult:
            try:
                created: WorkspaceCreateResult = backend.creator().create(
                    self._read._owner.root, path, payload, receipt, flag
                )
                return created
            except ToolError as exc:
                if exc.code in {"workspace_cleanup_failed", "workspace_path_blocked"}:
                    self._read._owner.closed = True
                if exc.code == "workspace_cleanup_failed":
                    cleanup.append(exc)
                raise

        try:
            return await self._read._work(work)
        except asyncio.CancelledError:
            if cleanup:
                raise cleanup[0] from None
            raise
