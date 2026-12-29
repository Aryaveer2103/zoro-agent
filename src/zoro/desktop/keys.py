"""The send_keys grammar: literal text, named keys and shortcuts of the app such as {CTRL+S} (D203).

Alt and the Super key belong to the desktop and do not exist here. Neither do shortcuts that read or
overwrite the person's clipboard, quit a program or make a password manager fill in a password."""

import re

MAX_KEYS = 200
NAMED = {
    "ENTER": 0x0D,
    "TAB": 0x09,
    "ESC": 0x1B,
    "BACKSPACE": 0x08,
    "DELETE": 0x2E,
    "SPACE": 0x20,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    **{f"F{n}": 0x6F + n for n in range(1, 13)},
}
_TOKEN = re.compile(
    r"\{\{|\}\}|\{([A-Z0-9]+)\}|\{((?:CTRL|SHIFT)(?:\+[^{}+\s]{1,9})+)\}|[^{}]", re.DOTALL
)
_REFUSED = {"C", "X", "V", "Q", "INSERT"}  # Clipboard, and quitting.

type Stroke = tuple[str, str] | tuple[str, int]


class KeyError_(ValueError):
    """Invalid key text (named with a trailing underscore: KeyError is a builtin)."""


def parse_keys(text: str) -> tuple[Stroke, ...]:
    if not text or len(text) > MAX_KEYS:
        raise KeyError_(f"Keys must be 1 to {MAX_KEYS} characters")
    strokes: list[Stroke] = []
    position = 0
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None:
            raise KeyError_("Use {{ and }} for literal braces; named keys look like {ENTER}")
        token = match.group()
        if token in ("{{", "}}"):
            strokes.append(("char", token[0]))
        elif match.group(1) is not None:
            if match.group(1) not in NAMED:
                raise KeyError_("Allowed named keys: " + ", ".join(NAMED))
            strokes.append(("vk", NAMED[match.group(1)]))
        elif match.group(2) is not None:
            strokes.append(("chord", _chord(match.group(2))))
        else:
            strokes.append(("char", token))
        position = match.end()
    return tuple(strokes)


def _chord(text: str) -> str:
    """ "CTRL+SHIFT+Z": each modifier once, then one key."""
    *mods, key = text.upper().split("+")
    if not mods or len(set(mods)) != len(mods) or not set(mods) <= {"CTRL", "SHIFT"}:
        raise KeyError_("Shortcuts look like {CTRL+S}, {CTRL+SHIFT+Z} or {SHIFT+F10}")
    single = len(key) == 1 and key.isascii() and key.isalnum()
    if not single and key not in NAMED:
        raise KeyError_("A shortcut ends with a letter, a digit or a named key")
    if "CTRL" not in mods and single:
        raise KeyError_("Type capital letters as they are")
    if "CTRL" in mods and (key in _REFUSED or (key == "L" and "SHIFT" in mods)):
        raise KeyError_("Zoro does not use the clipboard, quit programs or fill in passwords")
    if key in ("DELETE", "F4") and mods != ["CTRL"]:
        raise KeyError_("That shortcut is not allowed")
    return "+".join([m for m in ("CTRL", "SHIFT") if m in mods] + [key])


# Shortcuts that work inside the control that has the focus. Any other one may move it (D213).
_STAYS = frozenset(
    {f"CTRL+{key}" for key in ("A", "B", "I", "U", "S", "Y", "Z", "BACKSPACE", "DELETE")}
    | {
        f"{mods}+{key}"
        for mods in ("CTRL", "SHIFT", "CTRL+SHIFT")
        for key in ("LEFT", "RIGHT", "UP", "DOWN", "HOME", "END")
    }
    | {"CTRL+SHIFT+Z", "SHIFT+ENTER", "SHIFT+PAGEUP", "SHIFT+PAGEDOWN"}
)


def _mover(stroke: Stroke) -> bool:
    kind, value = stroke
    if kind == "chord":
        return value not in _STAYS
    return kind == "vk" and (value == NAMED["TAB"] or int(value) >= NAMED["F1"])


def moves_on(strokes: tuple[Stroke, ...]) -> bool:
    """Whether something is typed or pressed after a key that may have moved the focus."""
    first = next((n for n, stroke in enumerate(strokes) if _mover(stroke)), len(strokes))
    tabs = (("vk", NAMED["TAB"]), ("chord", "SHIFT+TAB"), ("chord", "CTRL+TAB"))
    still = (*tabs, ("vk", NAMED["ESC"]))
    return any(stroke not in still for stroke in strokes[first + 1 :])


def presses(strokes: tuple[Stroke, ...]) -> bool:
    """Whether one of the keys can press a button."""
    keys = {("vk", NAMED["ENTER"]), ("vk", NAMED["SPACE"]), ("char", " "), ("char", "\n")}
    return any(
        stroke in keys or (stroke[0] == "chord" and str(stroke[1]).endswith(("+ENTER", "+SPACE")))
        for stroke in strokes
    )
