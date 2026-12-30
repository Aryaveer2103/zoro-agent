"""What a person meant to say, from what the speech model wrote down (D229).

Only what is surely not meant goes: "um", a word said twice while thinking, a letter group that was
spelled out ("A T P"), a file ending that was spoken ("dot pdf"). Every rule is narrow on purpose;
in doubt the words stay, and the person sees the text before it runs.
"""

import re
from collections.abc import Callable

_FILLER = r"(?:[Uu]m+|[Uu]h+m*|[Ee]rm|er|Er|[Hh]mm+|[Hh]m|[Mm]m+|[Mm]hm|[Aa]hm)"
# The commas around it came with it: "rename this to, um, notes".
_FILLERS = re.compile(rf"(?:,\s+|^|(?<=[\s.;:?!-])){_FILLER}(?![\w'.-]*\w)(?P<after>[,.…]*)")
_AH = re.compile(r"^(?:Ah|Eh|Oh),? (?=\w+ )")
_SO = re.compile(rf"^(?:So|Okay|OK|Well|Like),? (?=(?:{_FILLER})\b)")
# Words nobody repeats on purpose.
_SMALL = (
    "a|an|the|to|i|my|your|in|on|of|for|and|or|is|it|can|could|would|will|you|we|please|with|from|"
    "at|this|these|open|make|i'm|let's|what's|how|what|where|when"
)
_TWICE = re.compile(rf"\b({_SMALL})(?:[,.…]*\s+\1\b)+", re.I)
_PAIR_TWICE = re.compile(rf"\b((?:{_SMALL}) (?:{_SMALL}))(?:,? \1\b)+", re.I)
# "um" between two starts of the same word is sometimes written down as "hum".
_HUM = re.compile(rf"\b({_SMALL}),? hum,? (?=\1\b)", re.I)
_PHRASE_TWICE = re.compile(rf"\b((?:{_SMALL}) [\w']+(?: [\w']+)?)[,.…]+\s+\1\b", re.I)
_ENDINGS = (
    "pdf|docx?|xlsx?|pptx?|csv|txt|md|py|js|ts|json|html|css|png|jpe?g|gif|svg|webp|mp3|mp4|mkv|"
    "wav|zip|tar|exe|sh|toml|yaml|com|org|net|io|dev|ai|app|edu|gov|in|co|uk|de"
)
_DOT = re.compile(rf"(?<=[\w-]),? dot (?={_ENDINGS}\b)", re.I)
_SPELLED_NAME = re.compile(rf"\b[aA] ([a-z]{{2,3}})(?=\.(?:{_ENDINGS})\b)")
_SLASH = re.compile(r"(?<=\.)([a-z]{2,4}(?:/[\w-]+)*),? (?:forward )?slash (?=[\w-])", re.I)
_OPENAI = re.compile(r"(?<=/)open eye\b", re.I)
_LETTERS = re.compile(r"(?<![\w'.])(?:[A-Z](?:\. ?| |-|, )){1,}[A-Z](?![\w'])(?:\.(?=\s|$))?")
_PAIRS = frozenset(("AI IT IP ID UI IO IQ").split())
_CASE = re.compile(r"\b(?![ie])[a-z][A-Z]{2,}\b")
_CLOCK = re.compile(r"\b(\d{1,2}(?::\d\d)?) ?([ap])(?:\.\s?m\.|m\b\.?)(?P<end>$)?", re.I)
_EMPTY = re.compile(
    r"(?:you|oh+|ah+|yeah|bye|okay|so|huh|hey|thank you|thanks|thanks for watching|music|"
    r"i'm sorry|the end|\W|(?:\W*ha)+\b)*|\W*[e-z]\W*",  # A to D can be an answer.
    re.I,
)
# After one of these a sentence is not over, however long the person thinks (see turn.py).
_OPEN = frozenset(
    "a an the to for from of in on at by with and or but that which who if when because so as into "
    "about under over between my your his her its our their this these is are was be called named "
    "saying says new very more than then also i we it's i'm like".split()
)

SPEECH_S, FEW_WORDS = 0.2, 3


def tidy(text: str) -> str:
    text = " ".join(text.split())
    began = text[:1].isupper()
    text = _SO.sub("", text)
    text = _AH.sub("", text)
    text = _FILLERS.sub(_drop_filler, text)
    text = " ".join(text.split())
    text = re.sub(r"\s+([,.;:?!])", r"\1", text)
    text = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", text)
    text = re.sub(r"^[,.;:…\s]+", "", text)
    text = _PHRASE_TWICE.sub(r"\1", text)
    text = _HUM.sub("", text)
    text = _PAIR_TWICE.sub(r"\1", text)
    text = _TWICE.sub(r"\1", text)
    text = _DOT.sub(".", text)
    while (joined := _SLASH.sub(r"\1/", text)) != text:
        text = joined
    text = _OPENAI.sub("openai", text)
    text = _LETTERS.sub(_join, text)
    text = _SPELLED_NAME.sub(lambda m: "A" + m[1].upper(), text)
    text = _CASE.sub(lambda m: m[0].upper(), text)
    text = _CLOCK.sub(_clock, text)
    text = text.strip()
    return text[:1].upper() + text[1:] if began and _plain(text) else text


def nothing_said(text: str) -> bool:
    """Whether only a sound was heard: what a speech model writes for a cough or a door."""
    return _EMPTY.fullmatch(text) is not None


def only_noise(text: str, speech_s: Callable[[], float]) -> bool:
    """Whether what was written down came from a room without a voice (D229). The speech detector
    alone never decides: it has missed a whole clear sentence. Only a few words without any speech
    behind them are noise."""
    return nothing_said(text) or (len(text.split()) <= FEW_WORDS and speech_s() < SPEECH_S)


def goes_on(text: str) -> bool:
    """Whether the last word cannot end a request: "open the file and"."""
    words = re.findall(r"[\w']+", text.lower())
    return not words or words[-1] in _OPEN


def _drop_filler(match: re.Match[str]) -> str:
    whole = match[0].startswith(",") and match["after"].startswith((".", "?", "!"))
    return match["after"][:1] if whole else " "


def _join(match: re.Match[str]) -> str:
    text = match[0]
    letters = re.sub(r"[^A-Z]", "", text)
    if len(letters) == 2 and "I" in letters and letters not in _PAIRS:
        return text  # "vitamin C I need": the I is a word.
    ends = text.endswith(".") and match.end() == len(match.string)
    return letters + ("." if ends else "")


def _clock(match: re.Match[str]) -> str:
    stop = "." if match["end"] is not None and match[0].endswith(".") else ""
    return f"{match[1]} {match[2].upper()}M{stop}"


def _plain(text: str) -> bool:
    """A first word that may take a capital: not an address, a file or a name such as iPhone."""
    first = text.split(" ", 1)[0]
    return first.strip(",.?!'").isalpha() and first.islower()
