"""Exact small commands that need no model (D176).

`understand` matches a whole command against fixed forms and returns what to do, or None. None is
always safe: the command goes to the model as before. So a form is only here when its words can
mean one thing. It reads the person's own command and nothing else.

Two kinds follow from a match. Apps, sites, files and windows run as one ordinary tool call, with
the same policy and approval card as a model's call. Timers, sound, media keys and the clock are
Zoro's own small functions: no model can call them, and they touch no file, account or page."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

LONGEST = 200
MAX_TIMER_S = 24 * 3600
LOCAL = frozenset(
    {
        "timer",
        "timers",
        "timer_cancel",
        "download",
        "volume",
        "media",
        "clock",
        "battery",
        "status",
    }
)

SITES = {
    "youtube": "https://www.youtube.com/",
    "wikipedia": "https://www.wikipedia.org/",
    "github": "https://github.com/",
    "google": "https://www.google.com/",
    "google maps": "https://www.google.com/maps",
    "gmail": "https://mail.google.com/",
    "reddit": "https://www.reddit.com/",
    "bbc news": "https://www.bbc.co.uk/news",
    "hacker news": "https://news.ycombinator.com/",
    "openstreetmap": "https://www.openstreetmap.org/",
}
# Endings of an address that is typed without http. Not here: endings that are file types too
# (.md, .py, .sh, .zip, .rs, .pl), because "open report.md" means a file. Some are both: they are
# a site only with "www." or after "go to" and "visit".
_ENDINGS = "com|org|net|edu|gov|io|dev|co|uk|de|fr|es|it|nl|eu|ie|ca|au|nz|us"
_BOTH = "in|info|app|ai"
_LABELS = r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
_BARE = rf"(?:(?:www\.)?{_LABELS}(?:{_ENDINGS})|www\.{_LABELS}(?:{_BOTH}))(?:/[^\s\"<>]*)?"
_GO_TO = rf"(?:www\.)?{_LABELS}(?:{_ENDINGS}|{_BOTH})(?:/[^\s\"<>]*)?"
_NUMBERS = {
    w: n
    for n, w in enumerate(
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
        "sixteen seventeen eighteen nineteen twenty".split(),
        1,
    )
} | {"a": 1, "an": 1, "thirty": 30, "forty": 40, "forty-five": 45, "fifty": 50, "sixty": 60}
_UNIT = {"s": 1, "m": 60, "h": 3600}
_AMOUNT = rf"(?:\d{{1,4}}|{'|'.join(sorted(_NUMBERS, key=len, reverse=True))})"
_PIECE = rf"{_AMOUNT}[ -]?(?:seconds?|secs?|minutes?|mins?|hours?|hrs?|s|m|h)"
_TIME = rf"(?P<time>{_PIECE}(?:(?: and |, | ){_PIECE}){{0,2}})"
_SOUND = r"(?:the )?(?:volume|sound)"
_MUSIC = r"(?: (?:the )?(?:music|song|track|video|playback|media))"

_POLITE = re.compile(
    r"^(?:(?:hey|ok|okay|hi)[ ,]+)?(?:zoro[ ,:]+)?(?:(?:please|can you|could you)[ ,]+)?"
)


@dataclass(frozen=True)
class Quick:
    kind: str
    value: Any = None
    note: str | None = None  # A reminder's words.

    @property
    def local(self) -> bool:
        return self.kind in LOCAL


def _seconds(text: str) -> int | None:
    total = 0
    for amount, unit in re.findall(rf"({_AMOUNT})[ -]?([smh])[a-z]*", text):
        total += (int(amount) if amount.isdigit() else _NUMBERS[amount]) * _UNIT[unit]
    return total if 0 < total <= MAX_TIMER_S else None


def _plain(name: str) -> str:
    return " ".join(re.sub(r"[-_.]+", " ", name.casefold()).split())


def _unquoted(text: str) -> str:
    return text[1:-1] if len(text) > 2 and text[0] == text[-1] == '"' else text


def understand(command: str, apps: Mapping[str, str] | None = None) -> Quick | None:
    """What an exact command asks for. `apps`: spoken name -> the name on the allow list."""
    text = " ".join(command.split())
    if not text or len(text) > LONGEST or any(ord(c) < 32 for c in command.strip()):
        return None
    text = text.rstrip("!").rstrip()
    asked = text.endswith("?")
    text = text.rstrip("?.").rstrip()
    start = _POLITE.match(text.casefold())
    text = text[start.end() if start else 0 :]
    if text.casefold().endswith(" please"):
        text = text[:-7].rstrip(" ,")
    low = text.casefold()
    known = {_plain(spoken): name for spoken, name in (apps or {}).items()}
    # Only questions may end like one: "open firefox?" is not clearly an order.
    return _question(low) or (None if asked else _order(text, low, known))


def _question(low: str) -> Quick | None:
    if re.fullmatch(r"(?:what(?:'s| is) the time|what time is it|time)(?: now)?", low):
        return Quick("clock", "time")
    if re.fullmatch(r"what(?:'s| is) (?:the|today's) date(?: today)?|what day is it", low):
        return Quick("clock", "date")
    if re.fullmatch(r"(?:how much time is left|(?:list|show)(?: my| the)? timers?)", low):
        return Quick("timers")
    if re.fullmatch(r"(?:list|show)(?: the| my)?(?: open)? windows|which windows are open", low):
        return Quick("windows")
    if re.fullmatch(r"battery(?: level| status)?|how much battery is left", low):
        return Quick("battery")
    if re.fullmatch(r"status|what are you doing", low):
        return Quick("status")
    return None


def _order(text: str, low: str, apps: dict[str, str]) -> Quick | None:
    return (
        _open(text, low, apps)
        or _files(text, low)
        or _timer(text, low)
        or _download(low)
        or _sound(low)
        or _media(low)
        or _focus(low, apps)
    )


def _open(text: str, low: str, apps: dict[str, str]) -> Quick | None:
    found = re.fullmatch(r"(open|launch|start|go to|visit)(?: up)? (.+)", low)
    if found is None:
        return None
    verb, what = found.group(1), found.group(2)
    if verb in ("open", "launch", "start"):
        name = _plain(re.sub(r"^(?:the |app )+|(?: app)$", "", what))
        if name in apps:
            return Quick("open_app", apps[name])
    if verb in ("open", "go to", "visit"):
        if what in SITES:
            return Quick("open_site", SITES[what])
        address = text[len(text) - len(what) :]
        if re.fullmatch(r"https?://[^\s\"<>@]{1,2000}", address, re.IGNORECASE):
            return Quick("open_site", address)
        if re.fullmatch(_BARE if verb == "open" else _GO_TO, address, re.IGNORECASE):
            host, slash, rest = address.partition("/")
            return Quick("open_site", f"https://{host.lower()}/{rest if slash else ''}")
    return None


def _files(text: str, low: str) -> Quick | None:
    if re.fullmatch(r"undo(?: (?:that|it|the last (?:file )?change))?", low):
        return Quick("undo")
    where = r'(?: in (?:the )?(?P<where>"[^"]{1,128}"|[^\s"]{1,128}))?'
    listed = re.fullmatch(
        rf"(?:list|show)(?: me)?(?: my| the| all)*(?: files){where}", text, re.IGNORECASE
    )
    if listed:
        return Quick("list", _unquoted(listed.group("where") or "."))
    named = re.fullmatch(
        r'find (?:(?:the |my )?file )?("[^"]{2,80}"|[^\s"]{2,80})', text, re.IGNORECASE
    )
    if named and not re.fullmatch(r"it|me|us|them|this|that|him|her|out|one|some", named[1], re.I):
        return Quick("find", _unquoted(named.group(1)))
    return None


_LOADED = (
    r"(?:when|once|as soon as|after) (?:the|my|this) downloads? (?:is|are|has|have) "
    r"(?:finished|done|complete|completed|ready|over)"
)
_TELL = r"(?:tell|notify|ping|alert) me|let me know|give me a (?:shout|ping)"


def _download(low: str) -> Quick | None:
    if re.fullmatch(rf"{_LOADED},? (?:{_TELL})|(?:{_TELL}) {_LOADED}", low):
        return Quick("download")
    return None


def _timer(text: str, low: str) -> Quick | None:
    if re.fullmatch(r"(?:cancel|stop|clear)(?: the| my| all| all the)? timers?", low):
        return Quick("timer_cancel")
    found = (
        re.fullmatch(rf"(?:(?:set|start) )?(?:a |the )?timer(?: for| of)? {_TIME}", low)
        or re.fullmatch(rf"(?:set|start) (?:a |an )?{_TIME} timer", low)
        or re.fullmatch(rf"remind me in {_TIME}(?: (?:to|about|that) (?P<note>.+))?", low)
    )
    if found is None or (seconds := _seconds(found.group("time"))) is None:
        return None
    note = found.groupdict().get("note")
    return Quick("timer", seconds, text[len(text) - len(note) :] if note else None)


def _sound(low: str) -> Quick | None:
    if re.fullmatch(rf"(?:turn )?{_SOUND} up|turn up {_SOUND}|louder", low):
        return Quick("volume", "up")
    if re.fullmatch(rf"(?:turn )?{_SOUND} down|turn down {_SOUND}|quieter", low):
        return Quick("volume", "down")
    if re.fullmatch(rf"mute(?: {_SOUND})?", low):
        return Quick("volume", "mute")
    if re.fullmatch(rf"unmute(?: {_SOUND})?", low):
        return Quick("volume", "unmute")
    level = re.fullmatch(rf"(?:set )?{_SOUND}(?: to| at)? (\d{{1,3}}) ?(?:%|percent)?", low)
    if level and int(level.group(1)) <= 100:
        return Quick("volume", int(level.group(1)))
    return None


def _media(low: str) -> Quick | None:
    if re.fullmatch(rf"(?:pause|stop){_MUSIC}|pause", low):
        return Quick("media", "pause")
    if re.fullmatch(rf"(?:play|resume|continue){_MUSIC}|play", low):
        return Quick("media", "play")
    if re.fullmatch(r"(?:(?:play )?(?:the )?next|skip(?: this| the)?) (?:song|track)", low):
        return Quick("media", "next")
    if re.fullmatch(r"(?:play )?(?:the )?(?:previous|last) (?:song|track)", low):
        return Quick("media", "previous")
    return None


def _focus(low: str, apps: dict[str, str]) -> Quick | None:
    found = re.fullmatch(r"(?:switch to|focus|bring up) (?:the )?(.+?)(?: window)?", low)
    if found and _plain(found.group(1)) in apps:
        return Quick("focus", apps[_plain(found.group(1))])
    return None


_OTHER_WAY = {
    ("volume", "up"): "down",
    ("volume", "down"): "up",
    ("volume", "mute"): "unmute",
    ("volume", "unmute"): "mute",
    ("media", "next"): "previous",
    ("media", "previous"): "next",
    ("media", "pause"): "play",
    ("media", "play"): "pause",
}


def follow(command: str, last: Quick | None) -> Quick | None:
    """ "again", "a bit more", "a bit less", "undo that": about the last exact action only.
    What they lead to is an ordinary command, so what asked before asks again."""
    low = " ".join(command.casefold().split()).rstrip(".!")
    start = _POLITE.match(low)
    low = low[start.end() if start else 0 :]
    if last is None:
        return None  # "undo that" is then the ordinary undo of a file change.
    if re.fullmatch(r"(?:do (?:that|it) )?again|once more|same again", low):
        return last
    louder = last.kind == "volume" and last.value not in ("mute", "unmute")
    if louder and re.fullmatch(r"(?:a )?(?:bit|little)(?: bit)? (more|less)", low):
        if low.endswith("more"):
            return Quick("volume", "down" if last.value == "down" else "up")
        return Quick("volume", "up" if last.value == "down" else "down")
    if re.fullmatch(r"undo (?:that|it)", low):
        if last.kind == "timer":
            return Quick("timer_cancel", "last")
        back = _OTHER_WAY.get((last.kind, last.value)) if last.kind in ("volume", "media") else None
        return Quick(last.kind, back) if back else NOT_CLEAR
    return None


NOT_CLEAR = Quick("not_clear")  # "undo that" after something that has no undo: the model asks.
