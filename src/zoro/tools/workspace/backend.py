"""D127 L1b: the workspace filesystem backend for the running platform (an extracted interface).

Windows keeps its modules exactly as they were (windows, windows_create, mutation_io, Journal).
Linux uses posix, posix_create, posix_io and PosixJournal, which have the same signatures and
contract. Any other platform never gets here: WorkspaceCapability.open refuses first (D127).
"""

from types import ModuleType
from typing import TYPE_CHECKING, Any

from zoro.platform import System, current

if TYPE_CHECKING:
    from zoro.tools.workspace import posix, windows


def _linux() -> bool:
    return current() is System.LINUX


def fs() -> ModuleType:
    if _linux():
        from zoro.tools.workspace import posix

        return posix
    from zoro.tools.workspace import windows

    return windows


def creator() -> ModuleType:
    if _linux():
        from zoro.tools.workspace import posix_create

        return posix_create
    from zoro.tools.workspace import windows_create

    return windows_create


def io() -> ModuleType:
    if _linux():
        from zoro.tools.workspace import posix_io

        return posix_io
    from zoro.tools.workspace import mutation_io

    return mutation_io


def journal_class() -> Any:
    if _linux():
        from zoro.tools.workspace.posix_journal import PosixJournal

        return PosixJournal
    from zoro.tools.workspace.journal import Journal

    return Journal


def check_write_api() -> None:
    """Write primitives exist before a write grant registers (Windows: the original call)."""
    if _linux():
        from zoro.tools.workspace import posix_create

        posix_create.check_api()
        return
    from zoro.tools.workspace import windows_create

    windows_create._api()


def case_insensitive() -> bool:
    """NTFS grants fold case (windows._same); Linux names are exact."""
    return not _linux()


type Root = windows.Root | posix.Root  # Either backend's held root (same attributes).
