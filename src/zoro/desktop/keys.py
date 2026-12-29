"""The send_keys grammar: literal text plus a few named keys. No modifiers, no function keys,
so a model cannot send Alt+F4, Ctrl+A or Win+R (D56)."""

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
}
_TOKEN = re.compile(r"\{\{|\}\}|\{([A-Z]+)\}|[^{}]", re.DOTALL)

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
        else:
            strokes.append(("char", token))
        position = match.end()
    return tuple(strokes)


def moves_on(strokes: tuple[Stroke, ...]) -> bool:
    """Whether something is typed or pressed after a Tab has moved the focus to another control."""
    tab = ("vk", NAMED["TAB"])
    after = strokes[strokes.index(tab) :] if tab in strokes else ()
    return any(stroke not in (tab, ("vk", NAMED["ESC"])) for stroke in after)


def presses(strokes: tuple[Stroke, ...]) -> bool:
    """Whether one of the keys can press a button."""
    keys = {("vk", NAMED["ENTER"]), ("vk", NAMED["SPACE"]), ("char", " "), ("char", "\n")}
    return any(stroke in keys for stroke in strokes)
