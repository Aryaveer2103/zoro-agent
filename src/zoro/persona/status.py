"""Live status lines (D74) built only from real runtime events and typed call data.

A status line says what Zoro is doing now ("Reading the page..."), never what the model claims
to have done. Names from the page are cleaned, capped and quoted, as on cards.
"""

import math
from typing import Any
from urllib.parse import urlsplit

from zoro.persona.settings import Companion
from zoro.persona.templates import _clean

_TOOLS = {
    "browser.navigate": ("Opening {host}…", "{host} khul raha hai…"),
    "browser.get_page_state": ("Looking at the page…", "Page dekha ja raha hai…"),
    "browser.click": ("Clicking {name}…", "{name} par click ho raha hai…"),
    "browser.type": ("Typing into {name}…", "{name} mein type ho raha hai…"),
    "browser.select": ("Choosing an option in {name}…", "{name} mein option chuna ja raha hai…"),
    "browser.wait_for": ("Waiting for the page…", "Page ka intezaar…"),
    "browser.extract_text": ("Reading the page…", "Page padha ja raha hai…"),
    "browser.screenshot": ("Taking a screenshot…", "Screenshot liya ja raha hai…"),
    "workspace.read": ("Reading a file…", "File padhi ja rahi hai…"),
    "workspace.list": ("Looking through a folder…", "Folder dekha ja raha hai…"),
    "workspace.create": ("Creating a file…", "File ban rahi hai…"),
    "workspace.edit": ("Editing a file…", "File edit ho rahi hai…"),
    "workspace.organise": ("Organising files…", "Files organise ho rahi hain…"),
    "workspace.undo": ("Undoing the last change…", "Last change undo ho raha hai…"),
    "desktop.list_windows": ("Checking open windows…", "Khuli windows dekhi ja rahi hain…"),
    "desktop.observe": ("Looking at the window…", "Window dekhi ja rahi hai…"),
    "desktop.selected_text": ("Reading the selected text…", "Selected text padha ja raha hai…"),
    "desktop.launch_app": ("Opening an app…", "App khul rahi hai…"),
    "desktop.steps": ("Working in the window…", "Window mein kaam ho raha hai…"),
    "desktop.look": ("Looking at the window…", "Window dekhi ja rahi hai…"),
    "desktop.show": ("Your turn: use the marked spot…", "Aapki baari: marked jagah use karein…"),
    "desktop.zoom": ("Looking closer…", "Paas se dekha ja raha hai…"),
    "desktop.focus_window": ("Switching windows…", "Window badli ja rahi hai…"),
}
_FIXED = {
    "thinking": ("Thinking…", "Soch-vichaar chal raha hai…"),
    "working": ("Working in an app…", "App mein kaam ho raha hai…"),
    "approval": ("Need your OK →", "Aapka OK chahiye →"),
    "take_over": ("You're in control", "Control aapke paas hai"),
    "resumed": ("Back on it", "Phir se shuru"),
    "done": ("Done", "Ho gaya"),
    "failed": ("Didn't finish", "Poora nahi hua"),
    "cancelled": ("Stopped", "Ruk gaya"),
}


def _pick(pair: tuple[str, str], companion: Companion) -> str:
    return pair[1] if companion.language == "hi-en" else pair[0]


def fixed(kind: str, companion: Companion) -> str:
    return _pick(_FIXED[kind], companion)


def waiting(seconds: float, companion: Companion) -> str:
    if companion.language == "hi-en":
        return f"Model service ke rate limit ke liye {math.ceil(seconds)} s ka intezaar…"
    return f"Waiting {math.ceil(seconds)} s for the model service's rate limit…"


def tool_line(tool: str, arguments: dict[str, Any], name: str | None, companion: Companion) -> str:
    """One line for a tool the runtime is about to prepare (event tool_requested)."""
    pair = _TOOLS.get(tool)
    if pair is None:
        return fixed("working", companion)
    host = ""
    if "{host}" in pair[0]:
        url = arguments.get("url")
        try:
            host = urlsplit(url).hostname or "" if isinstance(url, str) else ""
        except ValueError:
            host = ""
    quoted = "“" + _clean(name) + "”" if name else "this"
    return _pick(pair, companion).format(host=_clean(host) if host else "the page", name=quoted)
