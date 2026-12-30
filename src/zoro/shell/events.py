"""The bounded activity log (D22): written on the loop thread, read by bridge threads."""

import json
import logging
import re
import threading
import time
import unicodedata
from collections import deque
from collections.abc import Callable
from typing import Any

from zoro.policy.approvals import _DIRECTION

EVENT_LIMIT = 500
LINE_LIMIT = 500  # "HH:MM:SS kind: text"
_KIND_LIMIT = 40

Describe = Callable[[str, dict[str, Any]], tuple[str, str] | None]


def clean(text: str) -> str:
    """One line without control or direction characters (the approval display rules)."""
    kept = "".join(
        c for c in text if c not in _DIRECTION and (c.isspace() or unicodedata.category(c) != "Cc")
    )
    return " ".join(kept.split())


_LINK = re.compile(r"!?\[([^\]\n]*)\]\([^)\s]*\)")
_SLANTED = re.compile(r"(?<![\w*])\*(\S(?:[^*\n]*\S)?)\*(?![\w*])")
_BULLET = re.compile(r"(?m)^\s*[-*+]\s+|(?<=[:.;!?])\s+[-*+]\s+(?=\S)")


def plain(text: str) -> str:
    """An answer without its Markdown, on one line: for the voice and for the desktop pet."""
    text = _BULLET.sub(" ", _LINK.sub(r"\1", text))
    text = re.sub(r"(?m)(?:^|(?<=[.:!?] ))\s*(?:#{1,6}|>)\s+", " ", text)
    text = _SLANTED.sub(r"\1", re.sub(r"\*\*|`+", "", text))
    return clean(text)


def strip_direction(text: str) -> str:
    """For approval card values: JSON already escaped control characters; keep the layout."""
    return "".join(c for c in text if c not in _DIRECTION)


class EventLog:
    """Newest 500 events with a monotonic seq, plus the latest view for the window."""

    def __init__(self, on_append: Callable[[], None] | None = None, limit: int = EVENT_LIMIT):
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=limit)
        self._seq = 0
        self._view: dict[str, Any] = {}
        self._on_append = on_append

    def add(self, kind: str, text: str = "") -> int:
        stamp = time.strftime("%H:%M:%S")
        kind = clean(kind)[:_KIND_LIMIT]
        text = clean(text)[: max(0, LINE_LIMIT - len(stamp) - len(kind) - 3)]
        with self._lock:
            self._seq += 1
            seq = self._seq
            self._events.append({"seq": seq, "time": stamp, "kind": kind, "text": text})
        self._notify()
        return seq

    def publish(self, view: dict[str, Any]) -> None:
        """Replace the view; the caller never mutates a published dict."""
        with self._lock:
            self._view = view
        self._notify()

    def read(self, after: int) -> dict[str, Any]:
        with self._lock:
            events = [event for event in self._events if event["seq"] > after]
            return {"seq": self._seq, "events": events, "view": self._view}

    def _notify(self) -> None:
        if self._on_append is not None:
            self._on_append()


class LogHandler(logging.Handler):
    """Feeds the "zoro" logger's metadata-only events into the activity log.

    `describe` may replace an event's line, for example with the tool and its target."""

    def __init__(self, log: EventLog, describe: Describe):
        super().__init__(logging.INFO)
        self._log = log
        self._describe = describe

    def emit(self, record: logging.LogRecord) -> None:
        try:
            fields = json.loads(record.getMessage())
            name = str(fields.pop("event"))
        except (ValueError, TypeError, KeyError, AttributeError):
            return  # Not a telemetry event.
        fields.pop("time", None)
        fields.pop("task_id", None)
        line = self._describe(name, fields)
        if line is None:
            text = " ".join(
                f"{key}={round(value) if isinstance(value, float) else value}"
                for key, value in fields.items()
            )
            line = (name, text)
        self._log.add(*line)
