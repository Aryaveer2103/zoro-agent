"""Decision cards for what Zoro remembers (D92): the P1 template layer for memory, history, skills,
corrections, projects and the wipe.

These are not tool approvals: nothing here lets an agent do anything. Each card asks the person to
confirm one change to Zoro's own stored data, so it follows the same rules as an approval card.
The persona line is written by Zoro from typed slots; model-, page- or file-derived text (a
remembered sentence, a skill name) appears only in the facts block, as the exact JSON-quoted
value. Every kind registers its fact labels, so a card with missing or extra facts refuses.
Both buttons weigh the same, "Not now" comes first, and a yes is never taken by voice.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from zoro.persona.settings import Companion
from zoro.persona.templates import (
    _BUTTONS,
    _FRAMES,
    _TITLES,
    _VOICE_NOTES,
    FORBIDDEN,
    Fact,
    MissingTemplate,
    _clean,
)

FACT_CHARS = 600
# Facts that must show everything that will be saved: past the limit the card is refused, never
# cut short. (A skill's steps and its sentences are the whole of what saving it keeps.)
EXACT_FACTS = {("skill.save", "Steps"): 6000, ("skill.save", "Starts when you say"): 1000}
KINDS = ("fact", "preference")  # The only plain words a {kind} slot may take.


@dataclass(frozen=True)
class DecisionCard:
    decision_id: str
    kind: str
    title: str
    line: str
    go: str
    stop: str
    voice_note: str
    facts: tuple[Fact, ...]

    def view(self) -> dict[str, Any]:
        return {
            "decision_id": self.decision_id,
            "kind": self.kind,
            "title": self.title,
            "line": self.line,
            "go": self.go,
            "stop": self.stop,
            "voice_note": self.voice_note,
            "facts": [[fact.label, fact.value] for fact in self.facts],
        }


@dataclass(frozen=True)
class _Kind:
    slots: dict[str, type]
    en: str
    hi: str
    # (label, is_data): data values came from a model, page, file or the person's own typing and
    # are shown JSON-quoted; the rest is fixed text written by Zoro's code.
    facts: tuple[tuple[str, bool], ...]


_KINDS: dict[str, _Kind] = {
    "memory.confirm": _Kind(
        {"kind": str},
        "keep this {kind} as something you've confirmed (I worked it out; you didn't say it)",
        "is {kind} ko aapki confirm ki hui baat ke roop mein rakhna (andaza tha, kaha nahi gaya)",
        (("Memory", True), ("Where from", True), ("Date", False), ("What happens", False)),
    ),
    "memory.delete": _Kind(
        {"kind": str},
        "delete this {kind} from what I remember",
        "is {kind} ko yaaddasht se hatana",
        (("Memory", True), ("Where from", True), ("What happens", False)),
    ),
    "run.delete": _Kind(
        {},
        "delete this run from your history",
        "is run ko aapki history se hatana",
        (("Run", True), ("When", False), ("What happens", False)),
    ),
    "skill.save": _Kind(
        {"steps": int},
        "save these steps as a skill you can run again (steps: {steps})",
        "in steps ko skill ke roop mein save karna, jise dobara chalaya ja sake (steps: {steps})",
        (
            ("Skill", True),
            ("Steps", True),
            ("Starts when you say", True),
            ("Needs", False),
            ("Replay", False),
            ("What happens", False),
        ),
    ),
    "skill.delete": _Kind(
        {"versions": int},
        "delete this skill and all its versions (versions: {versions})",
        "is skill ko aur uske saare versions ko hatana (versions: {versions})",
        (("Skill", True), ("What happens", False)),
    ),
    "correction.memory": _Kind(
        {"kind": str},
        "remember this {kind} because you corrected me",
        "aapke sudhaar ke baad yeh {kind} yaad rakhna",
        (("You said", True), ("Memory", True), ("Replaces", True), ("What happens", False)),
    ),
    "correction.skill": _Kind(
        {"param": str},
        "change what this skill uses for {param}, as a new version",
        "is skill mein {param} ki value badalna, naye version ke roop mein",
        (("You said", True), ("Skill", True), ("Change", True), ("What happens", False)),
    ),
    "project.delete": _Kind(
        {"memories": int, "skills": int, "runs": int},
        "delete this project and what it holds (memories: {memories}, skills: {skills}, "
        "runs: {runs})",
        "is project ko aur uske andar ka sab kuch hatana (memories: {memories}, skills: "
        "{skills}, runs: {runs})",
        (("Project", True), ("What happens", False)),
    ),
    "gate.enforce": _Kind(
        {},
        "turn on the strict write check (it has not been measured yet)",
        "strict write check on karna (isko abhi measure nahi kiya gaya hai)",
        (("Now", False), ("After", False), ("What happens", False)),
    ),
    "gate.loosen": _Kind(
        {},
        "make the write check less strict",
        "write check ko kam strict karna",
        (("Now", False), ("After", False), ("What happens", False)),
    ),
    "unattended.on": _Kind(
        {},
        "let your scheduled tasks run while you are away",
        "aapke scheduled tasks ko aapke peeche chalne dena",
        (("What happens", False),),
    ),
    "background.on": _Kind(
        {},
        "let me wait in the background, also with my window closed",
        "mujhe window band hone par bhi background mein wait karne dena",
        (("What happens", False), ("What is added", False)),
    ),
    "schedule.create": _Kind(
        {"tools": int},
        "add this scheduled task (tools it may use: {tools})",
        "yeh scheduled task jodna (tools jo woh use kar sakta hai: {tools})",
        (
            ("Name", True),
            ("Goal", True),
            ("When", False),
            ("Tools", True),
            ("Project", True),
            ("Folder it may read", True),
            ("Only when this page changes", True),
            ("Uses", False),
            ("What happens", False),
        ),
    ),
    "schedule.delete": _Kind(
        {},
        "remove this scheduled task",
        "is scheduled task ko hatana",
        (("Schedule", True), ("What happens", False)),
    ),
    "schedule.enable": _Kind(
        {},
        "turn this scheduled task back on",
        "is scheduled task ko dobara on karna",
        (("Schedule", True), ("What happens", False)),
    ),
    "queue.discard": _Kind(
        {},
        "drop this waiting step without doing it",
        "is ruke hue step ko bina kiye hata dena",
        (("Waiting step", True), ("What happens", False)),
    ),
    "resume.mark_done": _Kind(
        {},
        "record that this step did happen, and skip it",
        "yeh record karna ki yeh step ho chuka hai, aur ise chhod dena",
        (("Step", True), ("What happened", False), ("What happens", False)),
    ),
    "resume.mark_not_done": _Kind(
        {},
        "record that this step did not happen, so I ask you about it again",
        "yeh record karna ki yeh step nahi hua, taaki main dobara poochhun",
        (("Step", True), ("What happened", False), ("What happens", False)),
    ),
    "resume.discard": _Kind(
        {"steps": int},
        "forget this interrupted task and its recorded steps (steps: {steps})",
        "is adhoore task aur uske recorded steps ko bhoolna (steps: {steps})",
        (("Task", True), ("What happens", False)),
    ),
    "suggestions.on": _Kind(
        {},
        "start suggesting things while you work",
        "aapke kaam ke dauran suggestions dena shuru karna",
        (("What happens", False),),
    ),
    "observe.start": _Kind(
        {"folders": int, "apps": int},
        "watch only the places you named for this session (folders: {folders}, apps: {apps})",
        "is session mein sirf aapke bataye places dekhna (folders: {folders}, apps: {apps})",
        (("Watching", True), ("What is noted", False), ("What happens", False)),
    ),
    "autonomy.wipe": _Kind(
        {"unfinished": int, "waiting": int, "schedules": int},
        "delete everything kept on the autonomy page (unfinished: {unfinished}, waiting: "
        "{waiting}, schedules: {schedules})",
        "autonomy page par rakha sab kuch hatana (unfinished: {unfinished}, waiting: "
        "{waiting}, schedules: {schedules})",
        (("What happens", False),),
    ),
    "knights.start": _Kind(
        {"knights": int},
        "start {knights} helpers on this one task (helpers have not been measured yet)",
        "is ek task par {knights} helpers shuru karna (helpers abhi measure nahi kiye gaye hain)",
        (
            ("Goal", True),
            ("Subgoals", True),
            ("Limits", False),
            ("Model", True),
            ("Browser", False),
            ("What happens", False),
        ),
    ),
    # Phase 9 (D119.6): offered only after a typed run outcome; only a yes runs it again.
    "routing.escalate": _Kind(
        {},
        "run this command again on the next model, using what is left of its budget",
        "yeh command agle model par dobara chalana, bache hue budget mein",
        (
            ("Goal", True),
            ("Ran on", True),
            ("Stopped because", False),
            ("Next", True),
            ("Budget left", False),
            ("What happens", False),
        ),
    ),
    "data.wipe": _Kind(
        {"memories": int, "skills": int, "runs": int, "projects": int},
        "delete everything I keep (memories: {memories}, skills: {skills}, runs: {runs}, "
        "projects: {projects})",
        "jo kuch yaad rakha gaya hai woh sab hatana (memories: {memories}, skills: {skills}, "
        "runs: {runs}, projects: {projects})",
        (("What happens", False),),
    ),
}


def kinds() -> tuple[str, ...]:
    return tuple(_KINDS)


def all_text() -> list[str]:
    """Every raw decision template string, for the forbidden-phrase scan."""
    return [text for entry in _KINDS.values() for text in (entry.en, entry.hi)]


def _check_texts() -> None:
    for name, entry in _KINDS.items():
        lowered = (entry.en + " " + entry.hi).lower()
        if any(phrase in lowered for phrase in FORBIDDEN):
            raise ValueError(f"{name}: template contains a forbidden persuasive phrase")


_check_texts()


def _quote(value: str, limit: int = FACT_CHARS, exact: bool = False) -> str:
    if exact and len(value) > limit:
        raise MissingTemplate("a fact is too long to show in full")
    if len(value) <= limit:
        return json.dumps(value, ensure_ascii=True)
    # Only Zoro's own cut mark is a plain "…"; one from the data stays visible as an escape.
    return json.dumps(value[: limit - 1], ensure_ascii=True)[:-1] + '…"'


def _slot(name: str, kind: type, value: Any) -> str:
    if type(value) is not kind:
        raise TypeError(f"slot {name} must be {kind.__name__}")
    if kind is int:
        return f"{value:,}"
    if name == "kind":
        if value not in KINDS:
            raise TypeError("slot kind must be fact or preference")
        return str(value)
    return "“" + _clean(str(value)) + "”"


def build(
    name: str,
    companion: Companion,
    decision_id: str,
    facts: Sequence[tuple[str, str]],
    /,
    **slots: Any,
) -> DecisionCard:
    """The card for one exact pending change; raises MissingTemplate for an unregistered kind or
    for facts that do not match the kind's registered labels. (Positional-only, so a slot may
    itself be called `kind`.)"""
    entry = _KINDS.get(name)
    if entry is None:
        raise MissingTemplate(name)
    if set(slots) != set(entry.slots):
        raise MissingTemplate(f"{name}: slots must be exactly {sorted(entry.slots)}")
    if [label for label, _ in facts] != [label for label, _ in entry.facts]:
        raise MissingTemplate(f"{name}: facts must be {[label for label, _ in entry.facts]}")
    rendered = {name: _slot(name, entry.slots[name], slots[name]) for name in entry.slots}
    verb = (entry.hi if companion.language == "hi-en" else entry.en).format(**rendered)
    style = (companion.style, companion.language)
    go, stop = _BUTTONS[companion.language]
    shown = tuple(
        Fact(
            label,
            _quote(value, EXACT_FACTS.get((name, label), FACT_CHARS), (name, label) in EXACT_FACTS)
            if is_data
            else value,
        )
        for (label, is_data), (_, value) in zip(entry.facts, facts, strict=True)
    )
    return DecisionCard(
        decision_id=decision_id,
        kind=name,
        title=_TITLES[style],
        line=_FRAMES[style].format(verb=verb),
        go=go,
        stop=stop,
        voice_note=_VOICE_NOTES[style],
        facts=shown,
    )
