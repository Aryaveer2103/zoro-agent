"""What Zoro never stores (rule 21) and how a run becomes a safe, bounded summary (D90).

Passwords, one-time codes, card numbers, keys and tokens are redacted from history and refused
in memory. Typed text, file content, replacements and page text are never copied: a step keeps
its tool, a short description of the target and sizes, nothing the model or a page wrote.
"""

import json
import re
from urllib.parse import unquote, urlsplit

from pydantic import JsonValue

from zoro.memory.errors import MemoryRefused
from zoro.memory.schema import MAX_SUMMARY_CHARS

REDACTED = "[redacted]"

_KEY = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{16,}"
    r"|(?:gsk_|ghp_|gho_|ghu_|ghs_|github_pat_|glpat-|xox[abprs]-|hf_)[A-Za-z0-9_\-]{12,}"
    r"|AIza[A-Za-z0-9_\-]{20,}|(?:AKIA|ASIA)[A-Z0-9]{12,})"
)
_JWT = re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}(?:\.[A-Za-z0-9_\-]{4,})?")
_BEARER = re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=\-]{16,})")
_PRIVATE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"
)
_LABELLED = re.compile(
    r"(?i)\b(?:pass(?:word|phrase|code)|passwd|pwd|pin|secret|api[ _-]?key|"
    r"(?:access|auth|refresh)[ _-]?token|token)\b\s*(?:is|are|hai|=|:|-)\s*[\"']?([^\s\"']{3,})"
)
_OTP = re.compile(
    r"(?i)\b(?:otp|one[- ]time (?:code|password|pin)|verification code|security code|"
    r"auth(?:entication)? code|2fa code|sms code)\b[^0-9]{0,24}(\d{4,8})\b"
)
_CVV = re.compile(r"(?i)\b(?:cvv2?|cvc2?|csc)\b[^0-9]{0,10}(\d{3,4})\b")
_CARD = re.compile(r"(?<![\d])(?:\d[ -]?){13,19}(?![\d])")


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _is_card(match: re.Match[str]) -> bool:
    digits = re.sub(r"\D", "", match.group())
    return 13 <= len(digits) <= 19 and _luhn(digits)


def _scan(text: str) -> list[tuple[str, int, int]]:
    """(kind, start, end) of every secret in `text`, in order."""
    found: list[tuple[str, int, int]] = []
    for kind, pattern, group in (
        ("key", _KEY, 0),
        ("key", _JWT, 0),
        ("key", _BEARER, 1),
        ("key", _PRIVATE, 0),
        ("password", _LABELLED, 1),
        ("one-time code", _OTP, 1),
        ("card number", _CVV, 1),
    ):
        for match in pattern.finditer(text):
            found.append((kind, match.start(group), match.end(group)))
    for match in _CARD.finditer(text):
        if _is_card(match):
            found.append(("card number", match.start(), match.end()))
    return sorted(found, key=lambda item: item[1])


def redact(text: str) -> tuple[str, int]:
    """`text` with every secret replaced by [redacted], and how many were replaced."""
    spans = _scan(text)
    if not spans:
        return text, 0
    out: list[str] = []
    cursor = count = 0
    for _, start, end in spans:
        if start < cursor:  # Overlaps a span already replaced.
            cursor = max(cursor, end)
            continue
        out.append(text[cursor:start])
        out.append(REDACTED)
        cursor, count = end, count + 1
    out.append(text[cursor:])
    return "".join(out), count


def forbidden_reason(text: str) -> str | None:
    """Why `text` may not become a memory, or None. Memory is refused, never silently cleaned."""
    spans = _scan(text)
    if not spans:
        return None
    kinds = sorted({kind for kind, _, _ in spans})
    return "It looks like it holds a " + " or ".join(kinds) + "; I don't keep those."


def require_storable(text: str) -> None:
    reason = forbidden_reason(text)
    if reason is not None:
        raise MemoryRefused(reason)


def clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def one_line(text: str) -> str:
    return " ".join("".join(c if c.isprintable() or c.isspace() else " " for c in text).split())


def safe_url(url: str) -> str:
    """Origin and path only: no credentials, query or fragment (they carry tokens). The address is
    filtered like any other stored text: a key-shaped value in the host or the path (also when
    percent-encoded) is redacted, and `;name=value` path parameters (session IDs) are dropped."""
    try:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return ""
        host = parts.hostname + (f":{parts.port}" if parts.port else "")
    except ValueError:
        return ""
    path = "/".join(segment.split(";", 1)[0] for segment in parts.path.split("/"))
    decoded = unquote(path)
    if decoded != path and redact(decoded)[1]:
        path = decoded  # The secret only shows once decoded; keep the decoded, redacted form.
    return clip(redact(f"{parts.scheme}://{host}{path}")[0], 300)


def has_secret_address(url: str) -> bool:
    """True if `safe_url` would have to redact something in this address."""
    return REDACTED in safe_url(url) and REDACTED not in url


def _dump(payload: dict[str, JsonValue]) -> str:
    return clip(json.dumps(payload, ensure_ascii=False, separators=(", ", ": ")), MAX_SUMMARY_CHARS)


def _text(value: JsonValue, limit: int) -> str:
    return clip(redact(one_line(str(value)))[0], limit)


def safe_arguments(tool: str, arguments: dict[str, JsonValue], target: str | None) -> str:
    """A bounded JSON description of a call. Typed text, content and replacements are absent."""
    summary: dict[str, JsonValue] = {}
    if target:
        summary["target"] = _text(target, 120)
    if tool == "browser.navigate":
        summary["url"] = safe_url(str(arguments.get("url", "")))
    elif tool == "browser.type":
        text = arguments.get("text")
        summary["chars"] = len(text) if isinstance(text, str) else 0
    elif tool == "browser.select":
        summary["label"] = _text(arguments.get("label", ""), 80)
    elif tool == "browser.wait_for":
        summary["text"] = _text(arguments.get("text", ""), 80)
        summary["until"] = _text(arguments.get("until", "appears"), 12)
    elif tool in {"workspace.read", "workspace.list"}:
        summary["path"] = _text(arguments.get("path", "."), 128)
    elif tool == "workspace.create":
        content = arguments.get("content")
        summary["path"] = _text(arguments.get("path", ""), 128)
        summary["bytes"] = len(content.encode("utf-8")) if isinstance(content, str) else 0
    elif tool == "workspace.edit":
        replacements = arguments.get("replacements")
        summary["path"] = _text(arguments.get("path", ""), 128)
        summary["replacements"] = len(replacements) if isinstance(replacements, list) else 0
    elif tool == "workspace.organise":
        moves = arguments.get("moves")
        summary["moves"] = len(moves) if isinstance(moves, list) else 0
    elif tool not in _NO_ARGUMENT_TOOLS and not tool.startswith("browser."):
        names = sorted(str(name) for name in arguments)[:8]
        summary["argument_names"] = [_text(name, 24) for name in names]
    return _dump(summary)


_NO_ARGUMENT_TOOLS = frozenset({"workspace.undo"})
_CODE = re.compile(r"[a-z][a-z0-9_]{0,59}")


def safe_result(tool: str, data: dict[str, JsonValue] | None, error_code: str | None) -> str:
    """A bounded JSON description of a result: identity and sizes, never page or file text."""
    if error_code is not None:
        return _dump({"error": error_code if _CODE.fullmatch(error_code) else "error"})
    summary: dict[str, JsonValue] = {}
    for key, value in (data or {}).items():
        if key == "url" and isinstance(value, str):
            summary["url"] = safe_url(value)
        elif key == "title" and isinstance(value, str):
            summary["title"] = _text(value, 100)
        elif key == "path" and isinstance(value, str):
            summary["path"] = _text(value, 128)
        elif key in {"size_bytes", "applied_steps", "total_chars"} and isinstance(value, int):
            summary[key] = value
        elif key == "status" and isinstance(value, str) and _CODE.fullmatch(value):
            summary[key] = value
        elif key == "elements" and isinstance(value, list):
            summary["elements"] = len(value)
        elif key in {"text", "snapshot"} and isinstance(value, str):
            summary[f"{key}_chars"] = len(value)
    return _dump(summary)
