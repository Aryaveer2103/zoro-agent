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
        elif isinstance(listed, list) and listed and all(_control(e) for e in listed):
            out[key] = [_control_line(e) for e in listed if isinstance(e, dict)]
            for name in ("monitors", "nodes_seen", "snapshot"):
                out.pop(name, None)
    if view.get("elements") == [] and "nodes_seen" in view:
        for name in ("monitors", "nodes_seen", "snapshot"):
            out.pop(name, None)
    now = view.get("now")  # What a desktop action changed (D193).
    if isinstance(now, dict):
        changed = now.get("changed")
        told: JsonObject = {k: v for k, v in now.items() if v}
        if isinstance(changed, list) and changed and all(_control(e) for e in changed):
            told["changed"] = [_control_line(e) for e in changed if isinstance(e, dict)]
        if isinstance(opened := now.get("opened"), dict):
            told["opened"] = as_lines(opened)
            told.pop("new_windows", None)
        if isinstance(opened := now.get("opened"), dict):
            told["opened"] = as_lines(opened)
        out["now"] = told if told else "It was sent. Nothing looks different"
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


_CONTROL = {
    "id", "role", "name", "automation_id", "state", "rect", "monitor", "depth", "actions", "text",
}  # fmt: skip
# What everybody expects of such a control is not said again on each line.
_EXPECTED = {
    "button": "invoke", "menu": "invoke", "menuitem": "invoke", "hyperlink": "invoke",
    "edit": "value", "checkbox": "toggle", "tabitem": "select", "radiobutton": "toggle",
}  # fmt: skip


def _control(element: object) -> bool:
    return (
        isinstance(element, dict)
        and set(element) == _CONTROL
        and all(
            isinstance(element[k], str) for k in ("id", "role", "name", "automation_id", "text")
        )
        and all(isinstance(element[k], list) for k in ("state", "actions"))
    )


def _control_line(element: JsonObject) -> str:
    """`d1e4 checkbox "Terms" off [toggle]`. Where it lies says nothing that a model can use."""
    parts = [str(element["id"]), str(element["role"])]
    if element["name"]:
        parts.append(json.dumps(element["name"], ensure_ascii=False))
    if element["automation_id"]:
        parts.append(f"id={json.dumps(element['automation_id'], ensure_ascii=False)}")
    state, actions = element["state"], element["actions"]
    assert isinstance(state, list) and isinstance(actions, list)
    parts += [str(s) for s in state if s != "enabled"]
    expected = _EXPECTED.get(str(element["role"]))
    if useful := [str(a) for a in actions if a not in ("text", expected)]:
        parts.append(f"[{' '.join(useful)}]")
    elif expected == "value" and expected not in actions:
        parts.append("[read only]")
    elif element["role"] == "edit" and "value" not in actions:
        parts.append("[read only]")
    if element["text"] and element["text"] != element["name"]:
        parts.append(f"= {json.dumps(element['text'], ensure_ascii=False)}")
    return " ".join(parts)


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
