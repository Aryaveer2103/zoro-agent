"""Parse and sanitize Playwright's AI-mode ARIA snapshot (`page.aria_snapshot(mode="ai")`).

Playwright 1.63 renders one node per line: `- role "name" [attr] [ref=e5]: value`. A key that
needs YAML quoting is wrapped in single quotes; names are JSON-escaped; values never contain a
newline. Page text can contain anything, including fake `[ref=...]` text, so a ref counts only
when this parser finds it in a node's attribute list, never inside a name or a value.

`sanitize` makes Playwright's output safe to send: it drops typed input values (Playwright
includes them, even for password fields), prefixes each ref with the Zoro snapshot number so
older IDs are rejected, bounds the size at a line boundary, and drops lines it cannot parse,
because an unparsed line could hide a value. Pure functions, no Playwright import.
"""

import json
import re
from dataclasses import dataclass

# A Playwright ref: `e12`, or `f3e12` for a node in another document or an iframe.
PLAYWRIGHT_REF = re.compile(r"(?:f\d+)?e\d+")
ZORO_ID = re.compile(r"s\d+(?:f\d+)?e\d+")  # A ref after `sanitize` prefixed the snapshot.
_LINE = re.compile(r"(?P<indent> *)- (?P<body>.*)")
_KEY = re.compile(
    r'(?P<role>/?[a-z][a-z-]*)(?P<name> "(?:[^"\\]|\\.)*")?(?P<attrs>(?: \[[^\]\n]*\])*)'
)
_REF_ATTR = re.compile(r" \[ref=([^\]]*)\]")
_QUOTED_KEY = re.compile(r"'((?:[^']|'')*)'")
# Roles whose line value is what the user typed. Zoro never sends input values.
_TYPED_VALUE = frozenset({"textbox", "searchbox", "spinbutton", "combobox"})


@dataclass(frozen=True)
class AriaNode:
    indent: int
    role: str
    name: str | None
    ref: str | None  # Exactly as written in the line.
    value: str | None


@dataclass(frozen=True)
class Sanitized:
    snapshot: str
    refs: dict[str, str]  # Zoro element ID -> Playwright ref.
    truncated: bool
    dropped_lines: int  # Lines that did not parse and were withheld.


def _split(body: str) -> tuple[str, bool, str, str] | None:
    """(key text, key was quoted, separator ':' or '', value) for one line body."""
    quoted = body.startswith("'")
    if quoted:
        found = _QUOTED_KEY.match(body)
        if not found:
            return None
        key, rest = found.group(1).replace("''", "'"), body[found.end() :]
    else:
        found = _KEY.match(body)
        if not found:
            return None
        key, rest = found.group(), body[found.end() :]
    if rest in ("", ":"):
        return key, quoted, rest, ""
    if rest.startswith(": "):
        return key, quoted, ":", rest[2:]
    return None


@dataclass(frozen=True)
class _Line:
    indent: str
    key: re.Match[str]  # _KEY over the unquoted key text.
    quoted: bool
    separator: str
    value: str


def _read(line: str, ref: re.Pattern[str]) -> _Line | None:
    found = _LINE.fullmatch(line)
    parts = _split(found.group("body")) if found else None
    key = _KEY.fullmatch(parts[0]) if parts else None
    if found is None or parts is None or key is None:
        return None
    refs = _REF_ATTR.findall(key.group("attrs"))
    if len(refs) > 1 or not all(ref.fullmatch(value) for value in refs):
        return None
    return _Line(found.group("indent"), key, parts[1], parts[2], parts[3])


def parse_line(line: str) -> AriaNode | None:
    """One line of a sanitized snapshot (refs are Zoro IDs), or None if it does not parse."""
    read = _read(line, ZORO_ID)
    if read is None:
        return None
    name = read.key.group("name")
    try:
        decoded = json.loads(name[1:]) if name else None
    except ValueError:
        return None
    refs = _REF_ATTR.findall(read.key.group("attrs"))
    return AriaNode(
        indent=len(read.indent),
        role=read.key.group("role"),
        name=decoded if isinstance(decoded, str) else None,
        ref=refs[0] if refs else None,
        value=read.value or None,
    )


def sanitize(raw: str, snapshot: int, limit: int) -> Sanitized:
    lines: list[str] = []
    refs: dict[str, str] = {}
    size = 0
    dropped = 0
    truncated = False
    for line in raw.splitlines():
        read = _read(line, PLAYWRIGHT_REF)
        if read is None:
            dropped += 1
            continue
        key, separator, value = read.key, read.separator, read.value
        (ref,) = _REF_ATTR.findall(key.group("attrs")) or (None,)
        text = key.group()
        if ref is not None:  # Rewrite the attribute list only, never the page-provided name.
            attrs = key.group("attrs").replace(f" [ref={ref}]", f" [ref=s{snapshot}{ref}]")
            text = text[: key.start("attrs")] + attrs
        if key.group("role") in _TYPED_VALUE and value:
            separator = value = ""
        if read.quoted:
            text = "'" + text.replace("'", "''") + "'"
        rendered = f"{read.indent}- {text}{separator}{' ' + value if value else ''}"
        if size + len(rendered) + 1 > limit:
            truncated = True
            break
        lines.append(rendered)
        if ref is not None:
            refs[f"s{snapshot}{ref}"] = ref
        size += len(rendered) + 1
    return Sanitized("\n".join(lines), refs, truncated, dropped)


def nodes(snapshot: str) -> list[AriaNode]:
    """Every parseable node of a sanitized snapshot, in document order."""
    return [node for line in snapshot.splitlines() if (node := parse_line(line))]
