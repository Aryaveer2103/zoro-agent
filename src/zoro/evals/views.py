"""Read a page observation the way a model would, whatever the representation.

The scripted baseline and the representation metrics use only the observation data that the
runtime sends to the model. Nothing here asks the browser for more.
"""

import json

from pydantic import JsonValue

from zoro.tools.browser import aria

type View = dict[str, JsonValue]

# Roles a user acts on. ARIA gives every visible node a ref; these are the ones that matter
# for "is the target represented".
INTERACTIVE = frozenset(
    {
        "link",
        "button",
        "textbox",
        "searchbox",
        "checkbox",
        "radio",
        "combobox",
        "switch",
        "slider",
        "spinbutton",
        "menuitem",
        "tab",
        "option",
    }
)


def is_view(data: JsonValue) -> bool:
    """A page view from navigate, get_page_state, click or type (any representation)."""
    return isinstance(data, dict) and (
        isinstance(data.get("elements"), list) or isinstance(data.get("snapshot"), str)
    )


def elements(view: View) -> list[View]:
    """Interactive elements as `{id, role, name, attributes}`, in page order."""
    listed = view.get("elements")
    if isinstance(listed, list):
        return [element for element in listed if isinstance(element, dict)]
    snapshot = view.get("snapshot")
    nodes = aria.nodes(snapshot if isinstance(snapshot, str) else "")
    found: list[View] = []
    for node, after in zip(nodes, [*nodes[1:], None], strict=True):
        if node.ref is None or node.role not in INTERACTIVE:
            continue
        attributes: dict[str, JsonValue] = {}
        # A link's URL is its first child line: `- /url: /catalog`.
        if after and after.role == "/url" and after.indent > node.indent and after.value:
            attributes["href"] = _unquote(after.value)
        found.append({"id": node.ref, "role": node.role, "name": node.name or "",
                      "attributes": attributes})  # fmt: skip
    return found


def text(view: View) -> str:
    """Title and readable text. For ARIA: node names and text values, one node per line."""
    parts = [view.get("title"), view.get("text")]
    snapshot = view.get("snapshot")
    if isinstance(snapshot, str):
        row: tuple[int, list[str]] | None = None  # A table row's indent and cell texts.
        for node in aria.nodes(snapshot):
            if row and node.indent <= row[0]:
                parts.append("\t".join(row[1]))  # Like innerText: one row, one line.
                row = None
            if node.role == "row":
                row = (node.indent, [])
            elif not node.role.startswith("/"):
                values = [v for v in (node.name, _unquote(node.value)) if v]
                (row[1] if row else parts).extend(values)
        if row:
            parts.append("\t".join(row[1]))
    return "\n".join(part for part in parts if isinstance(part, str))


def _unquote(value: str | None) -> str | None:
    """Playwright double-quotes a YAML value that needs escaping (JSON-compatible)."""
    if value and value.startswith('"'):
        try:
            decoded = json.loads(value)
        except ValueError:
            return value
        return decoded if isinstance(decoded, str) else value
    return value


def target_count(view: View) -> int:
    """Element IDs the model can use in this view."""
    listed = view.get("elements")
    if isinstance(listed, list):
        return len(listed)
    snapshot = view.get("snapshot")
    return sum(1 for node in aria.nodes(snapshot if isinstance(snapshot, str) else "") if node.ref)


def size(view: View) -> int:
    """Exact characters this view adds to a prompt (the provider serializes with json.dumps)."""
    return len(json.dumps(view))
