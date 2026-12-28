import re
import unicodedata
from collections.abc import Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from zoro.contracts import Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, ToolCall

if TYPE_CHECKING:
    from zoro.agent.state import Observation

_TARGET_LIMIT = 80
_ORIGIN_LIMIT = 300  # Longer than any DNS name plus scheme and port; never clipped, refused.
# Direction controls can reorder what the owner reads. U+200C/U+200D stay: Indic scripts need them.
_DIRECTION = frozenset("\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_ROLE = re.compile(r"[a-z][a-z-]{0,31}")


class Outcome(StrEnum):
    ALLOW = "allow"
    ASK_USER = "ask_user"
    BLOCK = "block"


class ApprovalTarget(Model):
    """What a call acts on, for display only. Role and name come from the page; the origin is
    the scheme, host and port of the URL the browser reported for the page that listed it."""

    role: str
    name: str
    origin: str | None = None  # None: unknown; shown as unknown, never guessed.


class PendingApproval(Model):
    call: ToolCall
    risk: ActionRisk
    target: ApprovalTarget | None = None  # Display only: never policy, never the approval match.
    display: ApprovalDisplay | None = None


Refuser = Literal["person", "write_gate", "rule", "system", "expired"]


class ApprovalDecision(Model):
    call_id: str
    approved: bool
    # Who refused, when `approved` is False (D104). Metadata only: it chooses the words recorded
    # for the refusal and never changes whether or how the call runs.
    refused_by: Refuser = "person"


class PolicyEngine:
    """Conservative policy; local and external writes require a live decision."""

    def evaluate(self, risk: ActionRisk) -> Outcome:
        if risk == ActionRisk.READ:
            return Outcome.ALLOW
        if risk in {ActionRisk.LOCAL_WRITE, ActionRisk.EXTERNAL_WRITE}:
            return Outcome.ASK_USER
        return Outcome.BLOCK


def _display(text: str) -> str:
    """One line, no control characters, at most 80 characters."""
    kept = "".join(
        c for c in text if c not in _DIRECTION and (c.isspace() or unicodedata.category(c) != "Cc")
    )
    return " ".join(kept.split())[:_TARGET_LIMIT].rstrip()


def _role(text: str) -> str:
    """A page-controlled role is shown only if it is a plain lowercase word."""
    role = _display(text)
    return role if _ROLE.fullmatch(role) else "element"


def page_origin(url: object) -> str | None:
    """scheme://host[:port] of an HTTP(S) page URL, or None. Never clipped: a host too long or
    not plain printable ASCII (browsers report hosts in punycode) is unknown rather than cut."""
    if not isinstance(url, str) or not url.isascii() or any(c <= " " or c == "\x7f" for c in url):
        return None  # urlsplit silently drops tabs and newlines; such a URL is not shown.
    try:
        parts = urlsplit(url)
        _ = parts.port  # Raises ValueError for a malformed port.
    except ValueError:
        return None
    host = parts.netloc.rpartition("@")[2]
    if parts.scheme not in {"http", "https"} or not parts.hostname or not host:
        return None
    origin = f"{parts.scheme}://{host.lower()}"
    return origin if len(origin) <= _ORIGIN_LIMIT else None


def resolve_target(call: ToolCall, observations: "Sequence[Observation]") -> ApprovalTarget | None:
    """Role and name of the element the call names, from the newest observation listing it,
    and the origin of the page that observation came from."""
    element_id = call.arguments.get("element_id")
    if not isinstance(element_id, str):
        return None
    for observation in reversed(observations):
        listed = (observation.data or {}).get("elements")
        for element in listed if isinstance(listed, list) else ():
            if isinstance(element, dict) and element.get("id") == element_id:
                role, name = element.get("role"), element.get("name")
                if isinstance(role, str) and isinstance(name, str):
                    origin = page_origin((observation.data or {}).get("url"))
                    attributes = element.get("attributes")
                    frame = attributes.get("frame") if isinstance(attributes, dict) else None
                    if frame is not None:  # D138: an element of a frame belongs to its site.
                        inner = page_origin(frame)
                        if inner != origin:
                            origin = f"{inner or 'unknown site'} (inside {origin or 'unknown'})"
                    return ApprovalTarget(role=_role(role), name=_display(name), origin=origin)
                return None
    return None
