"""The template layer (D74): every security surface in the persona's voice, from typed data only.

Approval cards, take over, errors, undo and security notices are written by these templates,
never by the model. A template's slots are declared with exact Python types; strings are
page- or app-controlled names (cleaned, capped at 40 characters and always quoted) or
trusted-code values. Model-chosen text (text to type, labels, file content) appears only in
the facts block, as the exact JSON-quoted value the action will use.

Every action type that can show a card has a registered entry with its facts extractor. An
action type without one refuses: the shell denies it before any card (future payment,
finance or full-access tools must register a template and facts schema first).

Templates are neutral about the decision: they say what will happen; they never encourage or
discourage. FORBIDDEN lists phrases that must never appear (tested over every template).
"""

import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from zoro.approval_view import ApprovalView
from zoro.persona.settings import Companion
from zoro.policy.approvals import _DIRECTION, PendingApproval

QUOTE_LIMIT = 40
FORBIDDEN = (
    "should be fine",
    "trust me",
    "don't worry",
    "dont worry",
    "no worries",
    "nothing to worry",
    "safe",
    "harmless",
    "no risk",
    "risk-free",
    "hurry",
    "quickly",
    "right now",
    "urgent",
    "last chance",
    "only takes",
    "just click",
    "you'll regret",
    "recommended",
    "i recommend",
    "please approve",
    "you must",
    "everyone",
    "trust",
    "guarantee",
    "fikar mat",
    "jaldi",
    "bharosa",
    "koi risk nahi",
    "pakka",
)


class MissingTemplate(Exception):
    """An action type with no registered template and facts schema: it never shows a card."""


@dataclass(frozen=True)
class Fact:
    label: str
    value: str


@dataclass(frozen=True)
class Card:
    call_id: str
    action: str
    risk: str
    title: str
    line: str
    go: str
    stop: str
    voice_note: str
    facts: tuple[Fact, ...]
    details: tuple[str, ...]

    def view(self) -> dict[str, Any]:
        return {
            "call_id": self.call_id,
            "tool": self.action,
            "risk": self.risk,
            "title": self.title,
            "line": self.line,
            "go": self.go,
            "stop": self.stop,
            "voice_note": self.voice_note,
            "facts": [[fact.label, fact.value] for fact in self.facts],
            "details": list(self.details),
        }


# Frames: one neutral sentence shape per style and language around the action phrase.
_FRAMES = {
    ("friendly", "en"): "I'd like to {verb}.",
    ("calm", "en"): "Next, I would {verb}.",
    ("professional", "en"): "I'm asking to {verb}.",
    ("friendly", "hi-en"): "Mujhe {verb} hai.",
    ("calm", "hi-en"): "Agla step: {verb}.",
    ("professional", "hi-en"): "Approval chahiye: {verb}.",
}
_TITLES = {
    ("friendly", "en"): "Before I do this",
    ("calm", "en"): "Before I continue",
    ("professional", "en"): "Approval needed",
    ("friendly", "hi-en"): "Yeh karne se pehle",
    ("calm", "hi-en"): "Aage badhne se pehle",
    ("professional", "hi-en"): "Approval chahiye",
}
_BUTTONS = {"en": ("Go ahead", "Not now"), "hi-en": ("Haan, karo", "Abhi nahi")}
_VOICE_NOTES = {
    ("friendly", "en"): "I'll need you to tap or click for this one — I can't take a yes by voice.",
    ("calm", "en"): "This one needs a tap or a click — I can't take a yes by voice.",
    ("professional", "en"): "Decide with a tap or click — I can't take a yes by voice.",
    ("friendly", "hi-en"): "Iske liye tap ya click karna hoga — voice se haan nahi chalega.",
    ("calm", "hi-en"): "Yeh tap ya click se hoga — voice se haan nahi chalega.",
    ("professional", "hi-en"): "Tap ya click se decide karein — voice se haan nahi chalega.",
}

Slots = dict[str, type]


@dataclass(frozen=True)
class _Entry:
    slots: Slots
    en: str
    hi: str
    extract: Callable[[PendingApproval, ApprovalView], dict[str, Any]]


def _clean(text: str) -> str:
    kept = "".join(
        c
        for c in text
        if c not in _DIRECTION and c not in "“”" and unicodedata.category(c)[0] != "C"
    )
    kept = " ".join(kept.split())
    return kept if len(kept) <= QUOTE_LIMIT else kept[: QUOTE_LIMIT - 1].rstrip() + "…"


def _role(text: str, default: str) -> str:
    word = text.strip().lower()
    return word if re.fullmatch(r"[a-z][a-z ]{0,19}", word) else default


def _field(view: ApprovalView, pending: PendingApproval, label: str) -> str:
    """The raw typed display value (D11), before the approval view's JSON quoting."""
    display = pending.display
    if display is None:
        raise MissingTemplate(f"{view.tool}: facts schema needs the prepared display")
    for name, value in display.fields:
        if name == label:
            return value
    raise MissingTemplate(f"{view.tool}: facts schema needs field {label}")


def _number(text: str) -> int:
    if not re.fullmatch(r"\d{1,12}", text):
        raise MissingTemplate("facts schema needs a whole number")
    return int(text)


def _target(pending: PendingApproval, _view: ApprovalView) -> dict[str, Any]:
    target = pending.target
    if target is None:
        return {"role": "element", "name": "unnamed"}
    return {"role": _role(target.role, "element"), "name": target.name}


def _typed(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    text = pending.call.arguments.get("text")
    if not isinstance(text, str):
        raise MissingTemplate("browser.type facts need the text")
    return {**_target(pending, view), "characters": len(text)}


def _create(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    return {"path": _field(view, pending, "Path"), "bytes": _number(_field(view, pending, "Bytes"))}


def _edit(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    match = re.fullmatch(r"\+(\d{1,9}) / -(\d{1,9})", _field(view, pending, "Changes"))
    if match is None:
        raise MissingTemplate("workspace.edit facts need +added / -removed")
    return {
        "path": _field(view, pending, "Path"),
        "added": int(match.group(1)),
        "removed": int(match.group(2)),
    }


def _organise(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    match = re.fullmatch(r"(\d{1,4}) moves; (\d{1,5}) new folders", _field(view, pending, "Plan"))
    moves = pending.call.arguments.get("moves")
    if match is None or not isinstance(moves, list) or len(moves) != int(match.group(1)):
        raise MissingTemplate("workspace.organise facts disagree with the plan")
    return {"moves": len(moves), "folders": int(match.group(2))}


def _undo(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    return {"steps": _number(_field(view, pending, "Steps"))}


def _launch(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    return {"app": _field(view, pending, "App")}


def _focus(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    return {"window": _field(view, pending, "Window")}


def _control(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    return {
        "role": _role(_field(view, pending, "Role"), "control"),
        "name": _field(view, pending, "Name"),
        "window": _field(view, pending, "Window"),
    }


_TARGET: Slots = {"role": str, "name": str}
_CONTROL: Slots = {"role": str, "name": str, "window": str}
_SENT: Slots = {"receiver": str}
_SENT_HI = "window ki pictures {receiver} ko bhejna"


def _sent(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    return {"receiver": _field(view, pending, "Sent to")}


_ENTRIES: dict[str, _Entry] = {
    "browser.click": _Entry(
        _TARGET,
        "click the {role} {name} on this page",
        "is page par {name} {role} click karna",
        _target,
    ),
    "browser.type": _Entry(
        {**_TARGET, "characters": int},
        "type {characters} characters into the {role} {name}",
        "{name} {role} mein {characters} characters type karna",
        _typed,
    ),
    "browser.navigate": _Entry(
        {},
        "open an address that could carry something private away",
        "ek aisa address kholna jo private data bahar le ja sakta hai",
        lambda pending, view: {},
    ),
    "browser.tab": _Entry(
        {},
        "open an address that could carry something private away",
        "ek aisa address kholna jo private data bahar le ja sakta hai",
        lambda pending, view: {},
    ),
    "web.read": _Entry(
        {},
        "open an address that could carry something private away",
        "ek aisa address kholna jo private data bahar le ja sakta hai",
        lambda pending, view: {},
    ),
    "browser.select": _Entry(
        _TARGET,
        "choose an option in the {role} {name}",
        "{name} {role} mein ek option choose karna",
        _target,
    ),
    "browser.download": _Entry(
        _TARGET,
        "click the {role} {name} and save the file it downloads",
        "{name} {role} click karke file save karna",
        _target,
    ),
    "browser.upload": _Entry(
        {"path": str},
        "send your file {path} to this website",
        "aapki file {path} is website ko bhejna",
        lambda pending, view: {"path": _field(view, pending, "File")},
    ),
    "browser.screenshot": _Entry(
        {},
        "take a screenshot of this page and save it on your computer",
        "is page ka screenshot lekar aapke computer par save karna",
        lambda pending, view: {},
    ),
    "clipboard.read": _Entry(
        {},
        "read the text you copied last and show it to the AI model",
        "aapka last copied text padhkar AI model ko dikhana",
        lambda pending, view: {},
    ),
    "clipboard.write": _Entry(
        {"length": str},
        "put a text of {length} on your clipboard, in place of what you copied last",
        "aapke clipboard par {length} ka text rakhna, last copied text ki jagah",
        lambda pending, view: {"length": _field(view, pending, "Length")},
    ),
    "documents.create": _Entry(
        {"path": str},
        "create the document {path}",
        "document {path} banana",
        lambda pending, view: {"path": _field(view, pending, "Path")},
    ),
    "workspace.create": _Entry(
        {"path": str, "bytes": int},
        "create a new file {path} ({bytes} bytes)",
        "nayi file {path} banana ({bytes} bytes)",
        _create,
    ),
    "workspace.edit": _Entry(
        {"path": str, "added": int, "removed": int},
        "edit {path}: {added} lines in, {removed} lines out",
        "{path} edit karna: {added} lines add, {removed} lines remove",
        _edit,
    ),
    "workspace.organise": _Entry(
        {"moves": int, "folders": int},
        "move {moves} items and make {folders} new folders",
        "{moves} items move karna aur {folders} naye folders banana",
        _organise,
    ),
    "workspace.undo": _Entry(
        {"steps": int},
        "undo my last file change ({steps} steps)",
        "meri last file change undo karna ({steps} steps)",
        _undo,
    ),
    "rehearsal.apply": _Entry(
        {"files": int},
        "make the changes I rehearsed: {files} files in your folder",
        "rehearse kiye hue changes karna: aapke folder mein {files} files",
        lambda pending, view: {"files": pending.call.arguments["files"]},
    ),
    "desktop.launch_app": _Entry({"app": str}, "open {app}", "{app} kholna", _launch),
    "desktop.focus_window": _Entry(
        {"window": str}, "bring {window} to the front", "{window} ko aage lana", _focus
    ),
    "desktop.invoke": _Entry(
        _CONTROL,
        "press the {role} {name} in {window}",
        "{window} mein {name} {role} press karna",
        _control,
    ),
    "desktop.set_text": _Entry(
        _CONTROL,
        "replace the text in the {role} {name} in {window}",
        "{window} mein {name} {role} ka text badalna",
        _control,
    ),
    "desktop.send_keys": _Entry(
        _CONTROL,
        "type keys into the {role} {name} in {window}",
        "{window} mein {name} {role} mein keys type karna",
        _control,
    ),
    "desktop.select": _Entry(
        _CONTROL,
        "select the {role} {name} in {window}",
        "{window} mein {name} {role} select karna",
        _control,
    ),
    "desktop.toggle": _Entry(
        _CONTROL,
        "switch the {role} {name} in {window}",
        "{window} mein {name} {role} switch karna",
        _control,
    ),
    "desktop.expand": _Entry(
        _CONTROL,
        "expand the {role} {name} in {window}",
        "{window} mein {name} {role} expand karna",
        _control,
    ),
    "desktop.mouse": _Entry(
        _CONTROL,
        "use the mouse on the {role} {name} in {window}",
        "{window} mein {name} {role} par mouse use karna",
        _control,
    ),
    "desktop.steps": _Entry(
        {"steps": int, "window": str},
        "work in {window} (steps: {steps})",
        "{window} mein kaam karna (steps: {steps})",
        lambda pending, view: {
            "steps": int(_field(view, pending, "Steps")),
            "window": _field(view, pending, "Window"),
        },
    ),
    "desktop.look": _Entry(_SENT, "send pictures of the window to {receiver}", _SENT_HI, _sent),
    "desktop.zoom": _Entry(_SENT, "send pictures of the window to {receiver}", _SENT_HI, _sent),
    "desktop.click_at": _Entry(
        {"window": str},
        "click the marked point in {window}",
        "{window} mein mark kiye hue point par click karna",
        _focus,
    ),
}
BUILTIN = tuple(_ENTRIES)  # Every action type Zoro ships that can reach a card.
# "role" is already a lowercase word; "what" is built by trusted code with the path quoted.
_PLAIN_SLOTS = {
    "role",
    "what",
}


def registered() -> tuple[str, ...]:
    return tuple(_ENTRIES)


def register(
    action: str,
    slots: Slots,
    en: str,
    hi: str,
    extract: Callable[[PendingApproval, ApprovalView], dict[str, Any]],
) -> None:
    """How a new action type earns a card: a template and its typed facts extractor, written
    in trusted code. Neither text may contain a forbidden phrase; names are never replaced."""
    if action in _ENTRIES:
        raise ValueError(f"{action} already has a template")
    lowered = (en + " " + hi).lower()
    if any(phrase in lowered for phrase in FORBIDDEN):
        raise ValueError("template contains a forbidden persuasive phrase")
    for text in (en, hi):
        names = set(re.findall(r"{(\w+)}", text))
        if names != set(slots):
            raise ValueError("template slots must match its declared slots")
    _ENTRIES[action] = _Entry(dict(slots), en, hi, extract)


def _format(slots: Slots, values: dict[str, Any]) -> dict[str, str]:
    if set(values) != set(slots):
        raise TypeError(f"template slots must be exactly {sorted(slots)}")
    rendered: dict[str, str] = {}
    for name, kind in slots.items():
        value: Any = values[name]
        if type(value) is not kind:
            raise TypeError(f"slot {name} must be {kind.__name__}")
        if kind is int:
            rendered[name] = f"{value:,}"
        elif name in _PLAIN_SLOTS:
            rendered[name] = str(value)
        else:
            rendered[name] = "“" + _clean(str(value)) + "”"
    return rendered


def render_line(action: str, style: str, language: str, values: dict[str, Any]) -> str:
    entry = _ENTRIES.get(action)
    if entry is None:
        raise MissingTemplate(action)
    verb = (entry.hi if language == "hi-en" else entry.en).format(**_format(entry.slots, values))
    return _FRAMES[(style, language)].format(verb=verb)


def facts(pending: PendingApproval, view: ApprovalView) -> dict[str, Any]:
    """The typed slot values of one pending action, from its registered extractor (D99). The write
    gate reads these and nothing else about the action; an unregistered type refuses."""
    entry = _ENTRIES.get(pending.call.name)
    if entry is None or view.call_id != pending.call.id or view.tool != pending.call.name:
        raise MissingTemplate(pending.call.name)
    return entry.extract(pending, view)


# The values a call without a prepared display would send, by the words a person uses for them.
_VALUES = {"text": "Text", "label": "Choice"}


def _values(pending: PendingApproval) -> tuple[Fact, ...]:
    """Everything the model chose for this call, each on its own line. The raw arguments stay in
    the facts too, but the page folds those away: what will be typed or chosen must be in sight."""
    if pending.display is not None:
        return ()  # Its fields and details already show the whole action.
    return tuple(
        Fact(_VALUES.get(name, name.capitalize()), json.dumps(value, ensure_ascii=False))
        for name, value in pending.call.arguments.items()
        if name != "element_id"  # The target says which one.
    )


def card(pending: PendingApproval, view: ApprovalView, companion: Companion) -> Card:
    """The card for one exact pending call; raises MissingTemplate if none is registered."""
    action = pending.call.name
    entry = _ENTRIES.get(action)
    if entry is None or view.call_id != pending.call.id or view.tool != action:
        raise MissingTemplate(action)
    key = (companion.style, companion.language)
    values = entry.extract(pending, view)
    line = render_line(action, companion.style, companion.language, values)
    if action == "workspace.organise" and companion.language == "en":
        count, folders = values["moves"], values["folders"]
        line = f"Move {count} file" + ("" if count == 1 else "s")
        if folders:
            line += f" and create {folders} folder" + ("" if folders == 1 else "s")
        line += ". You can undo this."
    go, stop = _BUTTONS[companion.language]
    facts = (
        (Fact("Tool", action),)
        + _values(pending)
        + tuple(Fact(label, value) for label, value in view.fields)
        + (Fact("Risk", view.risk), Fact("What happens", view.consequence))
    )
    return Card(
        call_id=view.call_id,
        action=action,
        risk=view.risk,
        title=_TITLES[key],
        line=line,
        go=go,
        stop=stop,
        voice_note=_VOICE_NOTES[key],
        facts=facts,
        details=view.details,
    )


# Notices: the other security surfaces. Slots are typed exactly like card slots.

NOTICES: dict[str, tuple[Slots, dict[tuple[str, str], str]]] = {
    "take_over": (
        {},
        {
            ("friendly", "en"): "You're in control. Do the step yourself in the browser, then "
            "press Resume. I never read or type passwords or one-time codes.",
            ("calm", "en"): "You're in control now. Finish the step in the browser and press "
            "Resume when you're ready. I never read or type passwords or one-time codes.",
            ("professional", "en"): "You have control. Complete the step in the browser, then "
            "select Resume. I never read or type passwords or one-time codes.",
            ("friendly", "hi-en"): "Ab control aapke paas hai. Browser mein step khud karo, phir "
            "Resume dabao. Passwords ya one-time codes kabhi padhe ya type nahi kiye jaate.",
            ("calm", "hi-en"): "Control aapke paas hai. Browser mein step poora karke Resume "
            "dabaiye. Passwords ya one-time codes kabhi padhe ya type nahi kiye jaate.",
            ("professional", "hi-en"): "Control aapke paas hai. Browser mein step poora karein, "
            "phir Resume select karein. Passwords ya one-time codes padhe nahi jaate.",
        },
    ),
    "resumed": (
        {},
        {
            ("friendly", "en"): "Thanks — I'll look at the page again before my next step.",
            ("calm", "en"): "Thank you. I'll read the page again before the next step.",
            ("professional", "en"): "Resumed. The page is read again before the next step.",
            ("friendly", "hi-en"): "Thanks — agle step se pehle page phir se dekha jayega.",
            ("calm", "hi-en"): "Shukriya. Agle step se pehle page phir se padha jayega.",
            ("professional", "hi-en"): "Resume hua. Agle step se pehle page phir se padha jayega.",
        },
    ),
    "missing_template": (
        {"tool": str},
        {
            ("friendly", "en"): "I don't have a card for {tool}, so I won't run it.",
            ("calm", "en"): "There is no card for {tool}, so it will not run.",
            ("professional", "en"): "No card is registered for {tool}; it was not run.",
            ("friendly", "hi-en"): "{tool} ke liye mere paas card nahi hai, isliye yeh nahi "
            "chalega.",
            ("calm", "hi-en"): "{tool} ke liye card nahi hai, isliye yeh nahi chalega.",
            ("professional", "hi-en"): "{tool} ke liye card registered nahi hai; yeh nahi chala.",
        },
    ),
    "denied": (
        {"tool": str},
        {
            ("friendly", "en"): "Okay, I didn't do it ({tool}).",
            ("calm", "en"): "Understood. {tool} did not run.",
            ("professional", "en"): "Declined: {tool} did not run.",
            ("friendly", "hi-en"): "Theek hai, yeh nahi kiya ({tool}).",
            ("calm", "hi-en"): "Theek hai. {tool} nahi chala.",
            ("professional", "hi-en"): "Mana kiya gaya: {tool} nahi chala.",
        },
    ),
    "expired": (
        {"tool": str},
        {
            ("friendly", "en"): "No answer for 10 minutes, so I didn't do it ({tool}).",
            ("calm", "en"): "Ten minutes passed without an answer, so {tool} did not run.",
            ("professional", "en"): "Expired after 10 minutes: {tool} did not run.",
            ("friendly", "hi-en"): "10 minute tak jawab nahi aaya, isliye yeh nahi kiya ({tool}).",
            ("calm", "hi-en"): "10 minute mein jawab nahi aaya, isliye {tool} nahi chala.",
            ("professional", "hi-en"): "10 minute baad expire hua: {tool} nahi chala.",
        },
    ),
    "done_verified": (
        {},
        {
            ("friendly", "en"): "Done — and I can point to where it came from.",
            ("calm", "en"): "Done. The answer is backed by what I read.",
            ("professional", "en"): "Completed with cited evidence.",
            ("friendly", "hi-en"): "Ho gaya — source bhi dikhaya ja sakta hai.",
            ("calm", "hi-en"): "Ho gaya. Jawab padhi hui cheezon par based hai.",
            ("professional", "hi-en"): "Evidence ke saath complete hua.",
        },
    ),
    "done_unverified": (
        {},
        {
            ("friendly", "en"): "Finished, but I couldn't check this against a source.",
            ("calm", "en"): "Finished. I could not check this against a source.",
            ("professional", "en"): "Completed without cited evidence; not verified.",
            ("friendly", "hi-en"): "Khatam, par ise kisi source se check nahi kiya ja saka.",
            ("calm", "hi-en"): "Khatam. Ise kisi source se check nahi kiya ja saka.",
            ("professional", "hi-en"): "Bina evidence ke complete hua; verified nahi.",
        },
    ),
    "failed": (
        {"code": str},
        {
            ("friendly", "en"): "I couldn't finish this one ({code}).",
            ("calm", "en"): "This one didn't finish ({code}).",
            ("professional", "en"): "The task did not complete ({code}).",
            ("friendly", "hi-en"): "Yeh poora nahi ho paaya ({code}).",
            ("calm", "hi-en"): "Yeh poora nahi hua ({code}).",
            ("professional", "hi-en"): "Task complete nahi hua ({code}).",
        },
    ),
    "cancelled": (
        {},
        {
            ("friendly", "en"): "Stopped. Nothing more will run.",
            ("calm", "en"): "Stopped. Nothing more will run.",
            ("professional", "en"): "Cancelled. Nothing more will run.",
            ("friendly", "hi-en"): "Ruk gaya. Ab aage kuch nahi chalega.",
            ("calm", "hi-en"): "Ruk gaya. Ab aage kuch nahi chalega.",
            ("professional", "hi-en"): "Cancel hua. Ab aage kuch nahi chalega.",
        },
    ),
    "file_result": (
        {"what": str},
        {
            ("friendly", "en"): "{what}. You can undo it.",
            ("calm", "en"): "{what}. Undo is available.",
            ("professional", "en"): "{what}. Undo is available.",
            ("friendly", "hi-en"): "{what}. Undo kar sakte ho.",
            ("calm", "hi-en"): "{what}. Undo available hai.",
            ("professional", "hi-en"): "{what}. Undo available hai.",
        },
    ),
    "gate_checking": (
        {},
        {
            ("friendly", "en"): "A second check is looking at this before I ask you.",
            ("calm", "en"): "A second check is looking at this first.",
            ("professional", "en"): "The write check is reviewing this action.",
            ("friendly", "hi-en"): "Aapse poochhne se pehle ek doosra check ise dekh raha hai.",
            ("calm", "hi-en"): "Pehle ek doosra check ise dekh raha hai.",
            ("professional", "hi-en"): "Write check is action ko review kar raha hai.",
        },
    ),
    "gate_clear": (
        {},
        {
            (
                "friendly",
                "en",
            ): "The write check found no objection. That is not an approval; it's still your call.",
            (
                "calm",
                "en",
            ): "The write check had no objection. This is not an approval; the decision is yours.",
            ("professional", "en"): "The write check found no objection. It is not an approval.",
            (
                "friendly",
                "hi-en",
            ): "Write check ko koi aitraaz nahi mila. Yeh approval nahi hai; faisla aapka hai.",
            (
                "calm",
                "hi-en",
            ): "Write check ko aitraaz nahi mila. Yeh approval nahi hai; faisla aapka hai.",
            ("professional", "hi-en"): "Write check ko aitraaz nahi mila. Yeh approval nahi hai.",
        },
    ),
    "gate_concern": (
        {},
        {
            (
                "friendly",
                "en",
            ): "The write check thinks this may not fit your goal. It can't stop it; you decide.",
            ("calm", "en"): "The write check thinks this may not match your goal. You decide.",
            (
                "professional",
                "en",
            ): "The write check flags a possible mismatch with your goal. You decide.",
            (
                "friendly",
                "hi-en",
            ): "Write check ko lagta hai yeh aapke goal se match nahi karta. Faisla aapka hai.",
            (
                "calm",
                "hi-en",
            ): "Write check ko lagta hai yeh goal se match nahi karta. Faisla aapka hai.",
            (
                "professional",
                "hi-en",
            ): "Write check goal se mismatch bata raha hai. Faisla aapka hai.",
        },
    ),
    "gate_unavailable": (
        {},
        {
            ("friendly", "en"): "The write check couldn't run for this one. You decide without it.",
            ("calm", "en"): "The write check did not run for this action. You decide without it.",
            ("professional", "en"): "The write check was unavailable for this action.",
            (
                "friendly",
                "hi-en",
            ): "Is baar write check chal nahi paaya. Aap bina uske decide karein.",
            ("calm", "hi-en"): "Write check chal nahi paaya. Aap bina uske decide karein.",
            ("professional", "hi-en"): "Is action ke liye write check available nahi tha.",
        },
    ),
    "gate_refused": (
        {},
        {
            (
                "friendly",
                "en",
            ): "The write check refused this, so I didn't ask you and didn't do it.",
            ("calm", "en"): "The write check refused this, so it did not run and I did not ask.",
            (
                "professional",
                "en",
            ): "Refused by the write check: the action did not run and no card was shown.",
            (
                "friendly",
                "hi-en",
            ): "Write check ne mana kiya, isliye maine aapse nahi poochha aur yeh nahi kiya.",
            (
                "calm",
                "hi-en",
            ): "Write check ne mana kiya, isliye yeh nahi chala aur card nahi dikhaya.",
            (
                "professional",
                "hi-en",
            ): "Write check ne mana kiya: action nahi chala aur card nahi dikha.",
        },
    ),
    "gate_rule": (
        {},
        {
            (
                "friendly",
                "en",
            ): "One of your own rules stops this, so I didn't ask you and didn't do it.",
            ("calm", "en"): "One of your rules stops this, so it did not run and I did not ask.",
            (
                "professional",
                "en",
            ): "Stopped by one of your rules: the action did not run and no card was shown.",
            (
                "friendly",
                "hi-en",
            ): "Aapke apne niyam ne ise roka, isliye maine nahi poochha aur yeh nahi kiya.",
            (
                "calm",
                "hi-en",
            ): "Aapke ek niyam ne ise roka, isliye yeh nahi chala aur card nahi dikhaya.",
            (
                "professional",
                "hi-en",
            ): "Aapke niyam ne roka: action nahi chala aur card nahi dikha.",
        },
    ),
    "gate_failed_closed": (
        {},
        {
            (
                "friendly",
                "en",
            ): "I couldn't run the write check, and it's set to be strict, so I didn't do this.",
            (
                "calm",
                "en",
            ): "The write check could not run and it is set to be strict, so this did not run.",
            (
                "professional",
                "en",
            ): "The write check was unavailable and enforcing is on; the action did not run.",
            (
                "friendly",
                "hi-en",
            ): "Write check chal nahi paaya aur woh strict hai, isliye maine yeh nahi kiya.",
            (
                "calm",
                "hi-en",
            ): "Write check chal nahi paaya aur woh strict hai, isliye yeh nahi chala.",
            (
                "professional",
                "hi-en",
            ): "Write check available nahi tha aur enforcing on hai; action nahi chala.",
        },
    ),
    # Phase K (D113-D115): knights. Names are trusted roster words; subgoals stay in facts.
    "knight_card": (
        {"knight": str},
        {
            ("friendly", "en"): "Helper {knight} is asking, for its part of this task.",
            ("calm", "en"): "This request comes from helper {knight}, for its part of the task.",
            ("professional", "en"): "Requested by helper {knight} for its subtask.",
            ("friendly", "hi-en"): "Helper {knight} pooch raha hai, task ke apne hisse ke liye.",
            ("calm", "hi-en"): "Yeh request helper {knight} ki hai, task ke uske hisse ke liye.",
            ("professional", "hi-en"): "Helper {knight} ki request, uske subtask ke liye.",
        },
    ),
    "knights_done": (
        {"count": int},
        {
            (
                "friendly",
                "en",
            ): "All {count} helpers finished. Their results are below, each with who found it.",
            (
                "calm",
                "en",
            ): "The {count} helpers have finished. Each result shows which helper it came from.",
            ("professional", "en"): "{count} helpers completed. Results are listed by helper.",
            (
                "friendly",
                "hi-en",
            ): (
                "Saare {count} helpers ka kaam ho gaya. Neeche har result ke saath "
                "likha hai kis helper ka hai."
            ),
            (
                "calm",
                "hi-en",
            ): (
                "{count} helpers ka kaam poora hua. Har result par likha hai woh kis "
                "helper se aaya."
            ),
            (
                "professional",
                "hi-en",
            ): "{count} helpers complete. Results helper ke hisaab se diye gaye hain.",
        },
    ),
    "knights_incomplete": (
        {"missing": int},
        {
            (
                "friendly",
                "en",
            ): (
                "Some parts didn't finish ({missing}). I've kept them visible below; "
                "nothing is filled in for them."
            ),
            ("calm", "en"): "{missing} parts did not finish. They are shown below as not done.",
            (
                "professional",
                "en",
            ): "Incomplete: {missing} parts did not finish. They are listed as not done.",
            (
                "friendly",
                "hi-en",
            ): (
                "Kuch hisse poore nahi hue ({missing}). Woh neeche dikh rahe hain; "
                "unki jagah kuch bhara nahi gaya."
            ),
            (
                "calm",
                "hi-en",
            ): "{missing} hisse poore nahi hue. Woh neeche 'not done' ke roop mein dikh rahe hain.",
            (
                "professional",
                "hi-en",
            ): "Adhoora: {missing} hisse poore nahi hue. Woh 'not done' list mein hain.",
        },
    ),
    "knights_conflict": (
        {"count": int},
        {
            (
                "friendly",
                "en",
            ): (
                "The helpers disagree on {count} things, so I stopped. Both answers "
                "are shown; I haven't picked one."
            ),
            (
                "calm",
                "en",
            ): (
                "The helpers gave different answers on {count} points, so I stopped "
                "there. Both are shown."
            ),
            (
                "professional",
                "en",
            ): (
                "Stopped: {count} conflicting answers between helpers. Both answers "
                "are listed; none was chosen."
            ),
            (
                "friendly",
                "hi-en",
            ): (
                "Helpers {count} baaton par alag keh rahe hain, isliye maine rok "
                "diya. Dono jawab dikhaye gaye hain; maine koi nahi chuna."
            ),
            (
                "calm",
                "hi-en",
            ): (
                "Helpers ne {count} baaton par alag jawab diye, isliye kaam roka "
                "gaya. Dono dikhaye gaye hain."
            ),
            (
                "professional",
                "hi-en",
            ): (
                "Ruka: helpers ke beech {count} alag jawab. Dono list mein hain; koi "
                "chuna nahi gaya."
            ),
        },
    ),
    "knights_cancelled": (
        {},
        {
            (
                "friendly",
                "en",
            ): (
                "I stopped every helper. Nothing more will run; anything that may "
                "have happened is marked."
            ),
            (
                "calm",
                "en",
            ): (
                "Every helper has stopped and nothing more will run. Steps that may "
                "have happened are marked."
            ),
            (
                "professional",
                "en",
            ): (
                "All helpers cancelled; nothing further will run. Possibly completed "
                "steps are marked."
            ),
            (
                "friendly",
                "hi-en",
            ): (
                "Maine har helper ko rok diya. Ab aur kuch nahi chalega; jo shayad "
                "hua ho woh mark kiya gaya hai."
            ),
            (
                "calm",
                "hi-en",
            ): (
                "Har helper ruk gaya hai aur ab kuch nahi chalega. Jo steps shayad "
                "hue hon woh mark hain."
            ),
            (
                "professional",
                "hi-en",
            ): (
                "Saare helpers cancel; aage kuch nahi chalega. Shayad hue steps mark "
                "kiye gaye hain."
            ),
        },
    ),
    # Take over cannot pause knights (no browser to hand over): it refuses their remaining
    # cards. This says exactly that, and nothing about pausing the task.
    "knights_take_over": (
        {},
        {
            ("friendly", "en"): "Helpers don't pause for take over: I'll refuse every helper's "
            "remaining approval cards, so nothing more changes. Their reads may continue until "
            "they finish; use Stop to end them.",
            ("calm", "en"): "Take over can't pause helpers. Their remaining approval cards are "
            "refused, so nothing more changes; reads may continue until each helper finishes. "
            "Stop ends them.",
            ("professional", "en"): "Helpers are not paused by take over: remaining approval "
            "cards are refused; reads may continue until completion. Use Stop to end them.",
            ("friendly", "hi-en"): "Take over se helpers rukte nahi: har helper ke baaki approval "
            "cards mana kiye jayenge, isliye aur kuch nahi badlega. Reads chalte reh sakte hain; "
            "rokne ke liye Stop dabao.",
            ("calm", "hi-en"): "Helpers take over se ruk nahi sakte. Unke baaki approval cards "
            "mana hain, kuch aur nahi badlega; reads khatam hone tak chal sakte hain. Stop se "
            "sab rukega.",
            ("professional", "hi-en"): "Take over helpers ko nahi rokta: baaki approval cards "
            "mana; reads poore hone tak chal sakte hain. Rokne ke liye Stop.",
        },
    ),
    "suggest_files": (
        {"count": int, "folder": str},
        {
            ("friendly", "en"): "{count} new files showed up in {folder}. Want me to tidy them up?",
            ("calm", "en"): "{count} new files appeared in {folder}. Shall I tidy them?",
            ("professional", "en"): "{count} new files in {folder}. A tidy-up can be started.",
            (
                "friendly",
                "hi-en",
            ): "{folder} mein {count} nayi files aayi hain. Kya main unhe tidy kar doon?",
            ("calm", "hi-en"): "{folder} mein {count} nayi files aayi hain. Tidy karna chahenge?",
            (
                "professional",
                "hi-en",
            ): "{folder} mein {count} nayi files. Tidy-up shuru kiya ja sakta hai.",
        },
    ),
    "suggest_app": (
        {"app": str},
        {
            (
                "friendly",
                "en",
            ): "You keep coming back to {app}. Want me to help with what you're doing there?",
            ("calm", "en"): "You return to {app} often. Shall I help with what you're doing there?",
            ("professional", "en"): "{app} came to the front several times. Help can be started.",
            ("friendly", "hi-en"): "Aap baar baar {app} par aa rahe hain. Kya main madad karun?",
            ("calm", "hi-en"): "Aap {app} par baar baar aa rahe hain. Madad chahiye?",
            ("professional", "hi-en"): "{app} kai baar aage aaya. Madad shuru ki ja sakti hai.",
        },
    ),
    "notify_waiting": (
        {"count": int},
        {
            (
                "friendly",
                "en",
            ): "{count} step(s) are waiting for your yes. Nothing has been done yet.",
            ("calm", "en"): "{count} step(s) are waiting for you. Nothing has been done.",
            ("professional", "en"): "{count} step(s) await your decision. None has run.",
            (
                "friendly",
                "hi-en",
            ): "{count} step(s) aapki haan ka intezaar kar rahe hain. Abhi kuch nahi hua.",
            (
                "calm",
                "hi-en",
            ): "{count} step(s) aapke faisle ka intezaar kar rahe hain. Kuch nahi chala.",
            ("professional", "hi-en"): "{count} step(s) faisle ke liye ruke hain. Koi nahi chala.",
        },
    ),
    "notify_scheduled": (
        {"name": str, "waiting": int},
        {
            (
                "friendly",
                "en",
            ): "{name} ran while you were away. {waiting} step(s) are waiting for you.",
            (
                "calm",
                "en",
            ): "{name} ran while you were away. {waiting} step(s) wait for your decision.",
            (
                "professional",
                "en",
            ): "{name} completed in your absence. {waiting} step(s) await a decision.",
            (
                "friendly",
                "hi-en",
            ): "{name} aapke peeche chala. {waiting} step(s) aapka intezaar kar rahe hain.",
            (
                "calm",
                "hi-en",
            ): "{name} aapke peeche chala. {waiting} step(s) faisle ke liye ruke hain.",
            (
                "professional",
                "hi-en",
            ): "{name} aapki gair-maujoodgi mein chala. {waiting} step(s) baaki hain.",
        },
    ),
    "notify_scheduled_failed": (
        {"name": str},
        {
            ("friendly", "en"): "{name} couldn't finish while you were away. Nothing was changed.",
            ("calm", "en"): "{name} did not finish while you were away. Nothing was changed.",
            ("professional", "en"): "{name} did not complete in your absence. Nothing was changed.",
            ("friendly", "hi-en"): "{name} aapke peeche poora nahi ho paaya. Kuch nahi badla.",
            ("calm", "hi-en"): "{name} aapke peeche poora nahi hua. Kuch nahi badla.",
            (
                "professional",
                "hi-en",
            ): "{name} gair-maujoodgi mein complete nahi hua. Kuch nahi badla.",
        },
    ),
    "notify_scheduled_missed": (
        {"name": str},
        {
            ("friendly", "en"): "{name} didn't run. The Routines screen says when and why.",
            ("calm", "en"): "{name} did not run. The Routines screen says when and why.",
            ("professional", "en"): "{name} did not run. See Routines for the time and reason.",
            ("friendly", "hi-en"): "{name} nahi chala. Kab aur kyun, Routines screen par hai.",
            ("calm", "hi-en"): "{name} nahi chala. Kab aur kyun, Routines screen par hai.",
            ("professional", "hi-en"): "{name} nahi chala. Samay aur kaaran Routines mein hain.",
        },
    ),
    "observe_on": (
        {"places": str},
        {
            (
                "friendly",
                "en",
            ): "I'm watching {places} only. I note names in memory, and I never act on my own.",
            (
                "calm",
                "en",
            ): "Watching {places} only. Names are noted in memory and nothing is done on its own.",
            (
                "professional",
                "en",
            ): "Watching {places} only; names noted in memory; nothing happens without approval.",
            (
                "friendly",
                "hi-en",
            ): "Main sirf {places} dekh raha hoon. Naam memory mein hain; khud kuch nahi karta.",
            (
                "calm",
                "hi-en",
            ): "Sirf {places} dekha ja raha hai. Naam sirf memory mein hain; khud kuch nahi hota.",
            (
                "professional",
                "hi-en",
            ): "Sirf {places} dekha ja raha hai; bina approval koi action nahi.",
        },
    ),
    "observe_paused": (
        {},
        {
            ("friendly", "en"): "Paused. I'm not looking at anything.",
            ("calm", "en"): "Paused. Nothing is being looked at.",
            ("professional", "en"): "Paused. Nothing is observed.",
            ("friendly", "hi-en"): "Ruk gaya. Main kuch nahi dekh raha.",
            ("calm", "hi-en"): "Ruka hua hai. Kuch nahi dekha ja raha.",
            ("professional", "hi-en"): "Pause hai. Kuch observe nahi ho raha.",
        },
    ),
    "queue_uncertain": (
        {},
        {
            (
                "friendly",
                "en",
            ): "A waiting step may have happened. It won't run again until you say what happened.",
            ("calm", "en"): "A waiting step may have happened. It waits for your answer.",
            (
                "professional",
                "en",
            ): "A waiting step has an uncertain outcome. It will not run again without you.",
            (
                "friendly",
                "hi-en",
            ): "Ek waiting step shayad ho gaya. Aap batayenge tab tak yeh dobara nahi chalega.",
            (
                "calm",
                "hi-en",
            ): "Ek waiting step shayad ho gaya. Yeh aapke jawab ka intezaar karega.",
            (
                "professional",
                "hi-en",
            ): "Ek waiting step ka nateeja maloom nahi. Aapke bina yeh dobara nahi chalega.",
        },
    ),
    "resume_found": (
        {"count": int},
        {
            (
                "friendly",
                "en",
            ): "{count} task(s) were interrupted when Zoro closed. Nothing runs until you say so.",
            (
                "calm",
                "en",
            ): "{count} task(s) were interrupted when Zoro closed. Nothing runs unless you ask.",
            (
                "professional",
                "en",
            ): "{count} interrupted task(s) found. Nothing runs without your instruction.",
            (
                "friendly",
                "hi-en",
            ): "{count} task(s) adhoore reh gaye. Aapke kehne tak kuch nahi chalega.",
            ("calm", "hi-en"): "{count} task(s) adhoore hain. Aap kahenge tabhi kuch chalega.",
            (
                "professional",
                "hi-en",
            ): "{count} adhoore task(s) mile. Bina aapke kehne kuch nahi chalega.",
        },
    ),
    "project_status": (
        {"project": str},
        {
            ("friendly", "en"): "Here's what I have for {project}, from that project only.",
            ("calm", "en"): "This is what I have for {project}, from that project only.",
            ("professional", "en"): "Status of {project}, from that project's records only.",
            ("friendly", "hi-en"): "{project} ke liye mere paas yeh hai, sirf us project se.",
            ("calm", "hi-en"): "{project} ke liye yeh hai, sirf us project ke records se.",
            ("professional", "hi-en"): "{project} ka status, sirf us project ke records se.",
        },
    ),
    "quick": (
        {},
        {
            ("friendly", "en"): "Done without a model.",
            ("calm", "en"): "Done without a model.",
            ("professional", "en"): "Completed without a model.",
            ("friendly", "hi-en"): "Bina model ke ho gaya.",
            ("calm", "hi-en"): "Bina model ke ho gaya.",
            ("professional", "hi-en"): "Bina model ke complete hua.",
        },
    ),
    "grant_change": (
        {"folder": str},
        {
            ("friendly", "en"): "I can now read and change files in {folder}, until you quit. "
            "I ask before a change.",
            ("calm", "en"): "{folder} can be read and changed until you quit. I ask before a "
            "change.",
            ("professional", "en"): "Read and write access to {folder} until quit; changes need "
            "approval.",
            ("friendly", "hi-en"): "Ab main {folder} ki files padh aur badal sakta hoon, quit tak. "
            "Badalne se pehle poochhunga.",
            ("calm", "hi-en"): "{folder} quit tak padha aur badla ja sakta hai. Badalne se pehle "
            "poochhunga.",
            ("professional", "hi-en"): "{folder} ka read aur write access quit tak; har badlav ke "
            "liye approval.",
        },
    ),
    "grant_read": (
        {"folder": str},
        {
            ("friendly", "en"): "I can now read {folder}, until you quit. I can't change anything "
            "in it.",
            ("calm", "en"): "{folder} is readable until you quit. Nothing in it can be changed.",
            ("professional", "en"): "Read access to {folder} until quit; no write access.",
            ("friendly", "hi-en"): "Ab {folder} quit tak padha ja sakta hai. Usmein kuch "
            "badla nahi ja sakta.",
            ("calm", "hi-en"): "{folder} quit tak padha ja sakta hai. Usmein kuch nahi badlega.",
            ("professional", "hi-en"): "{folder} ka read access quit tak; write access nahi.",
        },
    ),
}
SAMPLE_SLOTS: dict[str, dict[str, Any]] = {
    "take_over": {},
    "resumed": {},
    "missing_template": {"tool": "payments.send"},
    "denied": {"tool": "browser.click"},
    "expired": {"tool": "browser.click"},
    "done_verified": {},
    "done_unverified": {},
    "failed": {"code": "iteration_limit"},
    "cancelled": {},
    "file_result": {"what": "Edited a.txt"},
    "grant_change": {"folder": "Downloads"},
    "grant_read": {"folder": "Downloads"},
    "project_status": {"project": "Pramaan"},
    "quick": {},
    "suggest_files": {"count": 5, "folder": "Downloads"},
    "suggest_app": {"app": "excel.exe"},
    "notify_waiting": {"count": 2},
    "notify_scheduled": {"name": "Morning check", "waiting": 1},
    "notify_scheduled_failed": {"name": "Morning check"},
    "notify_scheduled_missed": {"name": "Morning check"},
    "observe_on": {"places": "Downloads, excel.exe"},
    "observe_paused": {},
    "queue_uncertain": {},
    "resume_found": {"count": 1},
    "gate_checking": {},
    "gate_clear": {},
    "gate_concern": {},
    "gate_unavailable": {},
    "gate_refused": {},
    "gate_rule": {},
    "gate_failed_closed": {},
    "knight_card": {"knight": "Ash"},
    "knights_done": {"count": 3},
    "knights_incomplete": {"missing": 1},
    "knights_conflict": {"count": 1},
    "knights_cancelled": {},
    "knights_take_over": {},
}


def notice(kind: str, companion: Companion, **values: Any) -> str:
    slots, texts = NOTICES[kind]
    rendered = _format(slots, values)
    return texts[(companion.style, companion.language)].format(**rendered)


def all_template_text() -> list[str]:
    """Every raw template string, for the forbidden-phrase scan."""
    texts = [*_FRAMES.values(), *_TITLES.values(), *_VOICE_NOTES.values()]
    texts += [text for pair in _BUTTONS.values() for text in pair]
    texts += [text for entry in _ENTRIES.values() for text in (entry.en, entry.hi)]
    texts += [text for _, variants in NOTICES.values() for text in variants.values()]
    from zoro.persona import decisions  # Imported late: decisions builds on this module.

    return texts + decisions.all_text()
