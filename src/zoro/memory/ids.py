"""Identifiers, scopes and timestamps. A scope is a project ID or None (no project). It is compared
for equality only, so malformed or hostile project text can never widen what a query returns."""

import re
from datetime import UTC, datetime
from uuid import uuid4

from zoro.memory.errors import MemoryRefused

_ID = re.compile(r"[0-9a-f]{32}")


def new_id() -> str:
    return uuid4().hex


def check_id(value: object, what: str = "record") -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise MemoryRefused(f"That {what} ID is not valid")
    return value


def check_scope(project_id: object) -> str | None:
    if project_id is None:
        return None
    return check_id(project_id, "project")


def stamp(moment: datetime | None = None) -> str:
    return (moment or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
