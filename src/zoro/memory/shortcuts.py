"""Learned shortcuts (D179): three successes of the same kind become an offer, and the person's own
words start the saved steps again without a model.

A kind is the plan itself: the same tools on the same targets of the same pages. What the person
typed is never kept: it is cut out of their sentence, and only the sentence with a gap is. Notes
per app are made here too, from a checked success, with Zoro's fixed sentences. Everything in this
module is data. It grants nothing: a shortcut runs through the same policy and the same cards.
"""

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import unquote, urlsplit

from zoro.agent.state import AgentState
from zoro.memory import app_steps, privacy, scan, sorting
from zoro.memory.errors import MemoryRefused
from zoro.memory.ids import check_id, new_id
from zoro.memory.skills import (
    MAX_PHRASES,
    SORT,
    Param,
    SkillDraft,
    SkillPlan,
    Step,
    canonical,
    step_line,
)
from zoro.memory.skills import draft_from_run as draft_from_run
from zoro.memory.trace import trace

TIMES = 3  # Successes of one kind before Zoro offers it by itself.
MAX_KINDS = 200
MAX_SEEN = 50
MAX_NOTES = 200
MAX_NOTE_CHARS = 120
NOTES_PER_TASK = 5
MAX_VALUE_WORDS = 6
# A value with one of these may hold a second wish: the model reads it instead.
_SECOND_WISH = re.compile(
    r"[,;:.!?]\s|[&/+]|\b(and|then|but|or|also|except|aur|phir|lekin|ya|instead|without|with|unless|"
    r"after|before|if|when|not|only|plus|until)\b",
    re.I,
)
# Words that say little: a sentence needs another one around its gaps to be this wish and no other.
_SMALL = frozenset(
    "the and for from into onto with this that these those please my your our a an of to in on at "
    "it is me us new all some any search find open show get add send make play go set put buy call "
    "write read tell create delete remove check look start stop close save use run do give".split()
)
_GAP = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")


@dataclass(frozen=True)
class Kind:
    draft: SkillDraft
    times: int


def _words(text: str) -> str:
    return " ".join(text.split()).strip(" .!?")


def _cut(goal: str, value: str, name: str) -> str | None:
    """The sentence with the value replaced by its gap, if the value is in it exactly once."""
    found = re.findall(rf"(?<!\w){re.escape(value)}(?!\w)", goal, re.IGNORECASE)
    if len(found) != 1:
        return None
    return re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", "{" + name + "}", goal, flags=re.IGNORECASE)


def _parts(text: object) -> list[str]:
    """Words without accents, punctuation or case, also out of an address."""
    plain = unicodedata.normalize("NFKD", unquote(str(text)))
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", plain.casefold())


# Arguments of a step in an app that are Zoro's own words.
_OURS = frozenset({"action", "group", "place", "direction", "amount", "element", "background"})


def _names_a_value(steps: list[Step], typed: list[str]) -> bool:
    """Whether a button, link or address of the steps has a word of what was typed. Then the steps
    belong to that one value: with another one they would act on the wrong thing."""
    values = {w for value in typed for w in _parts(value) if len(w) > 2 or not w.isascii()}
    values |= {w for value in typed for w in _parts(value) if len(_parts(value)) == 1}
    fixed: set[str] = set()
    for step in steps:
        texts = [step.expect_url, step.target.name if step.target is not None else None]
        texts += [_GAP.sub(" ", str(v)) for k, v in step.args.items() if k not in _OURS]
        texts += [step.after.opens if step.after is not None else None]
        fixed |= {w for text in texts if text for w in _parts(text)}
    return bool(values & fixed)


def draft(state: AgentState) -> SkillDraft:
    """The steps of a finished task, without the looks in between, with the person's sentence.
    Raises MemoryRefused when the task is not something that can be repeated."""
    base = draft_from_run(state)
    steps = [s for s in base.plan.steps if s.tool != "browser.get_page_state"]
    in_app = any(s.tool == app_steps.STEPS for s in steps)
    if len(steps) < 2 and steps[0].tool != SORT and not in_app:
        raise MemoryRefused("A shortcut needs more than one step")
    typed = (
        app_steps.learn(state).typed
        if in_app
        else [
            str(t.record.call.arguments.get("text", ""))
            for t in trace(state)
            if t.record.status == "succeeded" and t.record.call.name == "browser.type"
        ]
    )
    steps = [_without_value(s, typed) for s in steps]
    if _names_a_value(steps, typed):
        raise MemoryRefused("What you typed is part of a button, link or address in these steps")
    phrase: str | None = _words(state.goal)
    if "{" in state.goal or "}" in state.goal:
        phrase = None
    params: list[Param] = list(base.plan.params)
    for param, value in zip(params, typed, strict=False):
        phrase = _cut(phrase, _words(value), param.name) if phrase and _words(value) else None
    if phrase and params:  # A paraphrase may still name what was typed.
        rest = _GAP.sub(" ", phrase).casefold()
        if any(_words(value).casefold() in rest for value in typed):
            phrase = None
    phrases = [phrase] if phrase and _storable(phrase) and _clear(phrase) else []
    plan = SkillPlan(params=params, steps=steps, phrases=phrases)
    lines = tuple(step_line(i, s, limit=None) for i, s in enumerate(steps, 1))
    told = any(_words(v) and _words(v).casefold() in base.name.casefold() for v in typed)
    name = _name(phrase or "", "A saved shortcut" if told else base.name)
    return replace(base, name=name, plan=plan, summary=lines)


def _without_value(step: Step, typed: list[str]) -> Step:
    """Where a step led is not kept when the typed value is in that address."""
    if step.after is None or not step.after.url:
        return step
    there = set(_parts(step.after.url))
    if any(there & set(_parts(value)) for value in typed):
        return step.model_copy(update={"after": step.after.model_copy(update={"url": None})})
    return step


def _name(phrase: str, otherwise: str) -> str:
    text = _GAP.sub("…", phrase)
    return privacy.clip(text, 60) if text else otherwise


def _clear(phrase: str) -> bool:
    """A sentence with a gap says enough by itself: "add {x}" would catch any wish to add."""
    if not _GAP.search(phrase):
        return True
    said = {w for w in _parts(_GAP.sub(" ", phrase)) if len(w) > 1 and w not in _SMALL}
    return bool(said)


def _storable(text: str) -> bool:
    return (
        3 <= len(text) <= 160
        and bool(re.search(r"\w{2}", _GAP.sub("", text)))
        and privacy.forbidden_reason(text) is None
        and not privacy.redact(text)[1]
        and scan.injection_reason(text) is None
    )


def _bare(step: Step) -> Step:
    # Sorting a folder is one kind, whichever types of files were there that day (D187). How the
    # steps in an app were divided into cards does not make another kind.
    args = {**step.args, "rule": ""} if step.tool == SORT else step.args
    args = {k: v for k, v in args.items() if k != "group"}
    return step.model_copy(update={"after": None, "args": args})


def kind_of(plan: SkillPlan) -> str:
    """The same steps on the same targets, whatever was typed and wherever each run came out."""
    bare = plan.model_copy(update={"phrases": [], "steps": [_bare(s) for s in plan.steps]})
    return hashlib.sha256(canonical(bare).encode()).hexdigest()


def _both(old: Step, new: Step) -> Step:
    if old.tool == SORT:
        rule = sorting.join(str(old.args["rule"]), str(new.args["rule"]))
        return new.model_copy(update={"args": {**new.args, "rule": rule}})
    return old if old.after == new.after else old.model_copy(update={"after": None})


def _merge(old: SkillPlan, new: SkillPlan) -> SkillPlan:
    """Only a result that every run had is checked later; every sentence that worked is kept."""
    steps = [_both(a, b) for a, b in zip(old.steps, new.steps, strict=True)]
    seen: dict[str, str] = {p.casefold(): p for p in [*new.phrases, *old.phrases]}
    return SkillPlan(params=new.params, steps=steps, phrases=list(seen.values())[:MAX_PHRASES])


def count(conn: sqlite3.Connection, scope: str | None, state: AgentState, now: str) -> Kind | None:
    """One more success of this kind. None: the task is not one that can be repeated."""
    try:
        made = draft(state)
    except MemoryRefused:
        return None
    kind, times, plan = kind_of(made.plan), 1, made.plan
    seen = [state.task_id]
    where = "kind = ? AND project_id = ?"
    row = conn.execute(
        f"SELECT times, plan, runs FROM habits WHERE {where}", (kind, scope or "")
    ).fetchone()
    if row is not None:
        times = row["times"] + 1
        plan = _merge(SkillPlan.model_validate_json(row["plan"]), made.plan)
        seen += row["runs"].split()
    conn.execute(
        "INSERT INTO habits(kind, project_id, times, plan, runs, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(kind, project_id) DO UPDATE SET times = excluded.times,"
        " plan = excluded.plan, runs = excluded.runs, updated_at = excluded.updated_at",
        (kind, scope or "", times, canonical(plan), " ".join(seen[:MAX_SEEN]), now),
    )
    conn.execute(
        "DELETE FROM habits WHERE rowid NOT IN"
        " (SELECT rowid FROM habits ORDER BY updated_at DESC, rowid DESC LIMIT ?)",
        (MAX_KINDS,),
    )
    if _saved(conn, scope, kind):
        return None  # The person has it already.
    lines = tuple(step_line(i, s, limit=None) for i, s in enumerate(plan.steps, 1))
    return Kind(replace(made, plan=plan, summary=lines), times)


def _enabled(
    conn: sqlite3.Connection, scope: str | None
) -> Iterable[tuple[sqlite3.Row, SkillPlan]]:
    rows = conn.execute(
        "SELECT s.id, s.name, v.version, v.plan, v.plan_sha256 FROM skills s JOIN skill_versions v"
        " ON v.skill_id = s.id AND v.version = s.current_version"
        " WHERE s.enabled = 1 AND v.flagged = 0 AND (s.project_id = ? OR s.project_id IS NULL)",
        (scope,),
    )
    for row in rows:
        if hashlib.sha256(row["plan"].encode()).hexdigest() != row["plan_sha256"]:
            continue
        try:
            yield row, SkillPlan.model_validate_json(row["plan"])
        except ValueError:
            continue


def _saved(conn: sqlite3.Connection, scope: str | None, kind: str) -> bool:
    return any(kind_of(plan) == kind for _, plan in _enabled(conn, scope))


# ------------------------------------------------------------------ the person's own words


@dataclass(frozen=True)
class Spoken:
    """A sentence that starts a shortcut."""

    skill_id: str
    phrase: str
    version: int = 1
    name: str = ""


def phrases(conn: sqlite3.Connection, scope: str | None) -> list[Spoken]:
    return [
        Spoken(row["id"], phrase, row["version"], row["name"])
        for row, plan in _enabled(conn, scope)
        for phrase in plan.phrases
        if set(_GAP.findall(phrase)) == {p.name for p in plan.params if p.default is None}
    ]


def match(command: str, known: list[Spoken]) -> tuple[Spoken, dict[str, str]] | None:
    """The one shortcut that this whole sentence names, with its values. Two: none of them."""
    text = _words(command)
    if not text or len(text) > 400:
        return None
    found: dict[str, tuple[Spoken, dict[str, str]]] = {}
    for spoken in known:
        if not _clear(spoken.phrase):
            continue
        fixed = set(_parts(_GAP.sub(" ", spoken.phrase)))
        pattern, last = "", 0
        for gap in _GAP.finditer(spoken.phrase):
            pattern += re.escape(spoken.phrase[last : gap.start()]) + f"(?P<{gap[1]}>.+?)"
            last = gap.end()
        pattern += re.escape(spoken.phrase[last:])
        hit = re.fullmatch(pattern, text, re.IGNORECASE)
        if hit is None:
            continue
        values = {k: v.strip().strip("\"'“”") for k, v in hit.groupdict().items()}
        if any(
            # A word of the sentence itself inside a value: it could be split in another way.
            not v
            or len(v.split()) > MAX_VALUE_WORDS
            or _SECOND_WISH.search(v)
            or fixed & {*_parts(v)}
            for v in values.values()
        ):
            continue
        if spoken.skill_id in found and found[spoken.skill_id][1] != values:
            return None
        found[spoken.skill_id] = spoken, values
    return next(iter(found.values())) if len(found) == 1 else None


# ------------------------------------------------------------------ short notes per app


def learned(state: AgentState) -> list[tuple[str, str]]:
    """(app, note) from a checked success. The sentences are Zoro's. A control is named only when
    the person used the same word, so no text of an app or page becomes a note by itself."""
    if state.completion is None or state.completion.verification != "evidence_bound":
        return []
    said = set(re.findall(r"\w+|[^\w\s]", state.goal.casefold()))
    notes: list[tuple[str, str]] = []
    app = ""
    for step in trace(state):
        call = step.record.call
        if step.record.status != "succeeded":
            continue
        if call.name == "desktop.launch_app":
            app = str(call.arguments.get("app", ""))
        data = step.observation.data if step.observation is not None else None
        if call.name.startswith("browser.") and isinstance(data, dict):
            app = urlsplit(str(data.get("url", ""))).hostname or app
        if not app:
            continue
        if call.name == "desktop.send_keys":
            key = re.fullmatch(r"\{([A-Z]+)\}", str(call.arguments.get("keys", "")))
            if key is not None:
                notes.append((app, f"The {key[1].capitalize()} key works here"))
        target = step.target
        if call.name in {"desktop.invoke", "browser.click"} and target is not None:
            name = _words(target.name)
            words = re.findall(r"\w+|[^\w\s]", name.casefold())  # Every sign counts.
            if words and len(words) <= 4 and set(words) <= said:
                notes.append((app, f"“{name}” is a {target.role} here"))
        if call.name == "desktop.set_text":
            notes.append((app, "Text can be put into a field at once here"))
    return [n for n in dict.fromkeys(notes) if _storable(n[1]) and _app(n[0]) is not None]


def _app(name: object) -> str | None:
    text = " ".join(str(name).split())
    return text if re.fullmatch(r"[\w][\w .:+-]{0,59}", text) else None


def keep_notes(conn: sqlite3.Connection, scope: str | None, state: AgentState, now: str) -> None:
    for app, text in learned(state):
        put_note(conn, app, text, now, by="task", scope=scope, task=state.task_id)


def put_note(
    conn: sqlite3.Connection,
    app: object,
    text: object,
    now: str,
    *,
    by: str = "person",
    scope: str | None = None,
    task: str = "",
) -> dict[str, Any]:
    """A learned note belongs to its project and its task, and is deleted with either. One that
    the person wrote counts everywhere."""
    name, note = _app(app), " ".join(str(text).split())
    if name is None:
        raise MemoryRefused("Give the name of an app or a site")
    if (
        by != "person"
        and conn.execute(
            "SELECT 1 FROM unlearned WHERE mark = ?", (_mark(name.casefold(), note),)
        ).fetchone()
    ):
        return {}  # The person deleted it before.
    if not note or len(note) > MAX_NOTE_CHARS:
        raise MemoryRefused(f"A note is 1 to {MAX_NOTE_CHARS} characters")
    privacy.require_storable(note)
    if scan.injection_reason(note) is not None:
        raise MemoryRefused("That reads like an order to me, not like a note about an app")
    if conn.execute("SELECT COUNT(*) FROM app_notes").fetchone()[0] >= MAX_NOTES:
        if by != "person":
            return {}
        raise MemoryRefused(f"There are {MAX_NOTES} notes; delete one first")
    conn.execute(
        "INSERT INTO app_notes(id, app, app_key, note, by, updated_at, project_id, task_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(app_key, note, project_id) DO NOTHING",
        (new_id(), name, name.casefold(), note, by, now, scope or "", task),
    )
    return {"app": name, "note": note}


def notes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, app, note, by, project_id FROM app_notes ORDER BY app_key, updated_at, id"
    )
    return [dict(row) for row in rows]


def edit_note(conn: sqlite3.Connection, note_id: str, text: str, now: str) -> dict[str, Any]:
    row = _note(conn, note_id)
    done = put_note(conn, row["app"], text, now)
    if done["note"] != row["note"]:
        delete_note(conn, note_id)
    return done


def delete_note(conn: sqlite3.Connection, note_id: str) -> bool:
    """Its words are gone. Of one that a task had made a hash stays, so it is not learned again."""
    row = _note(conn, note_id)
    conn.execute("DELETE FROM app_notes WHERE id = ?", (note_id,))
    if row["by"] == "task":
        mark = _mark(row["app_key"], row["note"])
        conn.execute("INSERT OR IGNORE INTO unlearned(mark) VALUES (?)", (mark,))
    return True


def _mark(app_key: str, note: str) -> str:
    return hashlib.sha256(f"{app_key}\n{note}".encode()).hexdigest()


def _note(conn: sqlite3.Connection, note_id: str) -> sqlite3.Row:
    check_id(note_id, "note")
    row = conn.execute("SELECT * FROM app_notes WHERE id = ?", (note_id,)).fetchone()
    if row is None:
        raise MemoryRefused("That note is already gone")
    return row  # type: ignore[no-any-return]


def for_goal(conn: sqlite3.Connection, goal: str, scope: str | None = None) -> list[str]:
    """The notes of the apps and sites that the person names, at most NOTES_PER_TASK: those of
    this project and those without one."""
    text = f" {' '.join(re.findall(r'[\w.-]+', goal.casefold()))} "
    out = []
    for note in notes(conn):
        if note["project_id"] not in ("", scope or ""):
            continue
        key = note["app"].casefold()
        short = key.removeprefix("www.").split(".")[0]
        if any(f" {name} " in text for name in {key, short} if len(name) > 2):
            out.append(f"{note['app']}: {note['note']}")
    return out[:NOTES_PER_TASK]


def export(conn: sqlite3.Connection) -> dict[str, Any]:
    kinds = conn.execute("SELECT * FROM habits ORDER BY kind, project_id")
    return {
        "app_notes": notes(conn),
        "seen": [
            {"times": k["times"], "project_id": k["project_id"], "plan": json.loads(k["plan"])}
            for k in kinds
        ],
    }
