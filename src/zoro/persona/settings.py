"""Companion settings (D72): name, look, accent, style, language and shell preferences.

Stored as one bounded JSON file in %LOCALAPPDATA%/Zoro. Settings hold no permission of any
kind (rule 28): no folder, desktop app or write grant can be stored here.
"""

import dataclasses
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoro.platform import local_data
from zoro.policy.approvals import _DIRECTION
from zoro.product import DATA_FOLDER, NAME
from zoro.storage import FormatRefused, read_document, write_document

LOOKS = ("pebble", "sprout", "cloud", "comet")
ACCENTS = ("amber", "coral", "teal", "violet", "sky")
STYLES = ("friendly", "calm", "professional")
LANGUAGES = ("en", "hi-en")
THEMES = ("system", "light", "dark")
NAME_LIMIT = 24
FILE_LIMIT = 64 * 1024


@dataclass(frozen=True)
class Companion:
    name: str = NAME
    look: str = "pebble"
    accent: str = "amber"
    style: str = "friendly"
    language: str = "en"
    theme: str = "system"
    onboarded: bool = False
    undo_history: int = 64
    sounds: bool = False
    model: str = ""  # The person's last chosen model (U.2); empty until they choose one.
    hotkey: str = ""  # Empty: the command-line default.
    talk_hotkey: str = ""

    def __post_init__(self) -> None:
        _check_name(self.name)
        for field, allowed in (
            ("look", LOOKS),
            ("accent", ACCENTS),
            ("style", STYLES),
            ("language", LANGUAGES),
            ("theme", THEMES),
        ):
            if getattr(self, field) not in allowed:
                raise ValueError(f"{field} must be one of {', '.join(allowed)}")
        for field in ("onboarded", "sounds"):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be true or false")
        if type(self.undo_history) is not int or not 1 <= self.undo_history <= 1000:
            raise ValueError("undo_history must be 1-1000")
        if not isinstance(self.model, str) or (
            self.model and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,239}", self.model)
        ):
            raise ValueError("model must be a model choice such as groq:openai/gpt-oss-120b")
        for field in ("hotkey", "talk_hotkey"):
            value = getattr(self, field)
            if not isinstance(value, str) or len(value) > 40:
                raise ValueError(f"{field} must be a short hotkey text")
            if value:
                from zoro.shell.hotkey import parse  # Same grammar as --hotkey.

                parse(value)

    def replace(self, **changes: Any) -> "Companion":
        return dataclasses.replace(self, **changes)

    def view(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _check_name(name: object) -> None:
    if not isinstance(name, str) or not 1 <= len(name) <= NAME_LIMIT:
        raise ValueError(f"name must be 1-{NAME_LIMIT} characters")
    if name != name.strip() or "  " in name:
        raise ValueError("name has stray spaces")
    for char in name:
        if char in _DIRECTION or unicodedata.category(char)[0] in "CZ" and char != " ":
            raise ValueError("name has a control or layout character")
        if not (char.isalnum() or char in " .'-"):
            raise ValueError("name may use letters, digits, spaces and . ' -")


def patch(current: Companion, changes: dict[str, Any]) -> Companion:
    """Apply a validated partial update from the window; unknown keys refuse."""
    if not isinstance(changes, dict) or not changes or len(changes) > 12:
        raise ValueError("settings: one to twelve changes expected")
    known = {field.name for field in dataclasses.fields(Companion)}
    for key in changes:
        if key not in known:
            raise ValueError(f"settings: unknown setting {str(key)[:40]!r}")
    try:
        return current.replace(**changes)
    except TypeError as exc:
        raise ValueError("settings: invalid value") from exc


def settings_path() -> Path:
    local = local_data()  # D127: LOCALAPPDATA on Windows; XDG data dir on Linux
    if not local:
        raise ValueError("LOCALAPPDATA is not set")
    return Path(local) / DATA_FOLDER / "settings.json"


def load(path: Path) -> Companion:
    """Legacy cosmetic damage may use defaults; unknown versions always refuse."""
    try:
        if path.stat().st_size > FILE_LIMIT:
            return Companion()
        data = read_document(path, FILE_LIMIT)
        if not isinstance(data, dict):
            return Companion()
        return patch(Companion(), data) if data else Companion()
    except FormatRefused:
        raise
    except (OSError, ValueError):
        return Companion()


def save(path: Path, companion: Companion) -> None:
    """Atomic replace; the caller runs this off the event loop."""
    write_document(path, companion.view())
