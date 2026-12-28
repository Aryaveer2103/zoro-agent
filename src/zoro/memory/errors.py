"""Typed failures of the Phase 6 store. Messages are fixed text: no path, row or SQL text, because
an exception message can end up in a log or on screen (rule 21)."""


class MemoryStoreError(Exception):
    """The store could not do what was asked. `code` is one of the class codes below."""

    code = "store_error"

    def __init__(self, message: str | None = None):
        super().__init__(message or self.default)

    default = "The memory store failed"


class StoreCorrupt(MemoryStoreError):
    code = "corrupt"
    default = "The memory file is damaged; it was left untouched"


class StoreNewer(MemoryStoreError):
    code = "newer_schema"
    default = "The memory file was written by a newer Zoro; this version will not open or change it"


class StoreForeign(MemoryStoreError):
    code = "foreign_file"
    default = "That file is not a Zoro memory file; it was left untouched"


class StoreBusy(MemoryStoreError):
    code = "busy"
    default = "The memory store has too much queued work; try again"


class StoreClosed(MemoryStoreError):
    code = "closed"
    default = "The memory store is closed"


class StoreUnavailable(MemoryStoreError):
    code = "unavailable"
    default = "The memory store could not be opened"


class StoreScrubIncomplete(MemoryStoreError):
    code = "scrub_incomplete"
    default = (
        "That was deleted, but a copy may stay in the memory file's recovery log until another "
        "program stops reading the file; close other programs that may have it open"
    )


class MemoryRefused(ValueError):
    """A request the store will not honour (bad size, scope, state or content). The message is
    plain text for the person and never contains a stored value."""
