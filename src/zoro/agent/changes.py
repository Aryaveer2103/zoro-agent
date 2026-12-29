"""A page seen again, told as what changed (D175).

For a model that still has the earlier view in its conversation. Zoro's own record always keeps the
whole view; this is only how it is told. Element IDs stay the same while an element stays, so an ID
from the earlier view that is not listed as gone still works."""

import json
import re
from difflib import SequenceMatcher
from typing import Any

from pydantic import JsonValue

from zoro.contracts import JsonObject


def only_changes(before: JsonObject | None, now: JsonObject) -> JsonObject:
    """`now`, or a shorter form of it that has everything that `before` did not have."""
    if before is None or before.get("url") != now.get("url"):
        return now
    old, new = _elements(before), _elements(now)
    if old is None or new is None:
        return now
    told: JsonObject = {
        "same_page": "Only what changed since the last view of this page is listed.",
        **{k: v for k, v in now.items() if k not in _BIG and before.get(k) != v},
        "url": now.get("url"),
    }
    told["elements_new_or_changed"] = [e for i, e in new.items() if old.get(i) != e]
    gone = [i for i in old if i not in new]
    if gone:
        told["elements_gone"] = list(gone)
    was, text = before.get("text"), now.get("text")
    if text != was:
        if not isinstance(text, str) or not isinstance(was, str):
            return now
        told_text = _text_changes(was.splitlines(), text.splitlines())
        if told_text is None:
            return now
        told |= told_text
    return told if len(str(told)) < len(str(now)) else now


_BIG = {"elements", "text"}
_MAX_LINES = 1500  # Comparing more costs more than it saves.


def _text_changes(old: list[str], new: list[str]) -> JsonObject | None:
    """The new and the gone lines when each only took another's place; otherwise the changes in
    order, each with the line before and after it, so that a moved or repeated line is seen."""
    if max(len(old), len(new)) > _MAX_LINES:
        return None
    steps = [s for s in SequenceMatcher(None, old, new).get_opcodes() if s[0] != "equal"]
    gone = [line for _, a, b, _, _ in steps for line in old[a:b]]
    fresh = [line for _, _, _, a, b in steps for line in new[a:b]]
    if all(b - a == d - c for _, a, b, c, d in steps) and all(
        old.count(line) == 1 and line not in new for line in gone
    ):
        return {"text_new": "\n".join(fresh), "text_gone": "\n".join(gone)}
    parts = []
    for _, a, b, c, d in steps:
        lines = [f"  {line}" for line in new[max(0, c - 1) : c]]
        lines += [f"- {line}" for line in old[a:b]] + [f"+ {line}" for line in new[c:d]]
        lines += [f"  {line}" for line in new[d : d + 1]]
        parts.append("\n".join(lines))
    return {"text_changes": "\n…\n".join(parts)}


def _elements(view: JsonObject) -> dict[str, Any] | None:
    listed = view.get("elements")
    if not isinstance(listed, list):
        return None
    found = {str(e["id"]): e for e in listed if isinstance(e, dict) and "id" in e}
    return found if len(found) == len(listed) else None


def as_lines(view: JsonObject) -> JsonObject:
    """The same view with one short line per element: `s1e3 link "Prices" href=/prices`. Names and
    values are quoted as JSON, so text on a page cannot look like another element."""
    out = {k: _short(v) for k, v in view.items() if k not in _UNUSED}
    for key in ("elements", "elements_new_or_changed"):
        listed = view.get(key)
        if isinstance(listed, list) and all(_plain(e) for e in listed):
            out[key] = [_line(e) for e in listed if isinstance(e, dict)]
    return out


# Zoro's own bookkeeping. `version` stays: an edit names it.
_UNUSED = {"content_sha256", "encoding"}
_EMPTY = {"block_code", "line", "starts", "size_bytes"}


def _short(value: JsonValue) -> JsonValue:
    if not isinstance(value, list):
        return value
    return [
        {k: v for k, v in item.items() if v is not None or k not in _EMPTY}
        if isinstance(item, dict)
        else item
        for item in value
    ]


_FIELDS = {"id", "role", "name", "attributes"}
_BARE = re.compile(r"[A-Za-z0-9_./:?=&%#+~-]{1,300}")


def _plain(element: object) -> bool:
    return (
        isinstance(element, dict)
        and set(element) <= _FIELDS
        and isinstance(element.get("id"), str)
        and isinstance(element.get("role"), str)
        and isinstance(element.get("attributes", {}), dict)
    )


def _line(element: JsonObject) -> str:
    parts = [str(element["id"]), str(element["role"])]
    if element.get("name"):
        parts.append(json.dumps(element["name"], ensure_ascii=False))
    attributes = element.get("attributes") or {}
    assert isinstance(attributes, dict)
    for key, value in attributes.items():
        text = str(value)
        shown = text if _BARE.fullmatch(text) else json.dumps(text, ensure_ascii=False)
        parts.append(f"{key}={shown}")
    return " ".join(parts)
