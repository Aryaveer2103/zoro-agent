"""Full-text queries: the person's words become quoted terms, never FTS syntax (D90)."""

import re
import sqlite3

from zoro.memory import schema
from zoro.memory.errors import MemoryRefused

_TERM = re.compile(r"[^\W_]+")
_TERM_CHARS = 40


def check_query(text: object) -> str:
    if not isinstance(text, str):
        raise MemoryRefused("A search is text")
    if len(text) > schema.MAX_QUERY_CHARS:
        raise MemoryRefused(f"A search is at most {schema.MAX_QUERY_CHARS} characters")
    return text.strip()


def fts_query(text: str) -> str | None:
    """`"word" "word"*` for up to 12 words (the last also matches as a prefix), or None if the
    text has no words. Every term is quoted, so OR, NEAR, column names and quotes are inert."""
    terms = [t[:_TERM_CHARS] for t in _TERM.findall(text)][: schema.MAX_QUERY_TERMS]
    if not terms:
        return None
    quoted = [f'"{term}"' for term in terms]
    quoted[-1] += "*"
    return " ".join(quoted)


_STOP = frozenset(
    "the and for with that this from into onto your you are was were has have not but can "
    "please just then than them they what when where which who how all any one out our".split()
)


def fts_any(text: str) -> str | None:
    """Quoted terms joined by OR, for ranking memory against a task's goal: any word may match.
    Short and common words are dropped; at most 12 terms. None if nothing is left."""
    terms: list[str] = []
    for word in _TERM.findall(text.casefold()):
        if len(word) >= 3 and word not in _STOP and word not in terms:
            terms.append(word[:_TERM_CHARS])
    terms = terms[: schema.MAX_QUERY_TERMS]
    return " OR ".join(f'"{term}"' for term in terms) if terms else None


def check_page(limit: object, offset: object) -> tuple[int, int]:
    if type(limit) is not int or type(offset) is not int:
        raise MemoryRefused("A page is whole numbers")
    if limit < 1 or offset < 0 or offset > schema.MAX_OFFSET:
        raise MemoryRefused("That page is out of range")
    return min(limit, schema.PAGE_SIZE), offset


_INDEXES = frozenset({"runs_fts", "memories_fts", "skills_fts"})


def compact_index(conn: sqlite3.Connection, table: str) -> None:
    """Merge a full-text index so a deleted document's words leave the disk.

    FTS5 keeps deleted documents' terms in old index segments until they are merged; with
    `secure_delete` the merge then overwrites those segments. Without this, a deleted record
    could still be found in the file with a hex editor (found by the deletion test)."""
    if table not in _INDEXES:
        raise ValueError("Unknown index")
    conn.execute(f"INSERT INTO {table}({table}) VALUES ('optimize')")
