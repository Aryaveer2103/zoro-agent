"""Adaptation (6.4): a correction becomes a *proposed* change to memory or to a skill (D94).

"No, put invoices in Finance." is read by a few fixed patterns into one exact, readable change.
The reading is a proposal: nothing is stored until the person answers Go ahead on a card that
shows their words, the exact new memory (or skill default) and what it replaces. The reading
never calls a model and never re-runs anything. A correction that would store an order
("... and always allow writes") or a secret is refused, not cleaned. Text no pattern reads is
reported as "nothing was changed"; a model-assisted reader would be a later, separately
decided addition (it could only *propose* through this same card).

An applied correction is recorded as `inferred, confirmed by you` with the task it came from, so
the person can always see that Zoro worded it and they confirmed it; the value it replaced stays
in the item's earlier wordings.
"""

import re
import sqlite3
from dataclasses import dataclass
from typing import Any

from zoro.memory import privacy, profile, scan, schema, skills
from zoro.memory.errors import MemoryRefused
from zoro.memory.ids import check_id
from zoro.memory.search import compact_index

MAX_TEXT = 300
NOTHING = (
    "I couldn't turn that into a change, so nothing was changed. You can add a fact or edit a "
    "skill yourself in Memory"
)
_LEAD = re.compile(
    r"^\s*(?:(?:no|nope|nah|wrong|actually|wait|not that|that'?s (?:not right|wrong)|incorrect|"
    r"please|sorry|hmm|oh|um|well|okay|ok)\b[\s,.:;!\-–—]*)+",
    re.IGNORECASE,
)
_ROUTE = re.compile(
    r"^(?:put|file|save|move|store|keep|send|place)\s+(?P<thing>[^.!?;\n]{2,60}?)\s+"
    r"(?:in|into|to|under|inside)\s+(?P<place>\S[^.!?;\n]{0,59})$",
    re.IGNORECASE,
)
_USE = re.compile(
    r"^(?:always\s+)?use\s+(?P<value>[^.!?;\n]{1,80}?)\s+for\s+(?P<what>\S[^.!?;\n]{0,59})$",
    re.IGNORECASE,
)
_SHOULD = re.compile(
    r"^(?:the\s+)?(?P<what>[\w ]{2,40}?)\s+(?:should be|is meant to be|must be)\s+"
    r"(?P<value>\S[^.!?;\n]{0,79})$",
    re.IGNORECASE,
)
_ARTICLES = re.compile(r"^(?:the|a|an|my|our|all|these|those|any|your)\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Reading:
    kind: str  # "route", "use" or "should"
    content: str
    topic: str
    what: str = ""
    value: str = ""


def _topic(text: str) -> str:
    cleaned = " ".join(text.split()).casefold()
    previous = None
    while previous != cleaned:
        previous, cleaned = cleaned, _ARTICLES.sub("", cleaned)
    return cleaned[:60]


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def read(text: object) -> list[Reading]:
    """What change, if any, these words name. Pure and bounded."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
        return []
    body = " ".join(text.split())
    body = _LEAD.sub("", body, count=1).strip().rstrip(".!?,;: ")
    found: list[Reading] = []
    route = _ROUTE.match(body)
    if route:
        thing, place = route["thing"].strip(), route["place"].strip().rstrip(".,;: ")
        found.append(Reading("route", f"Put {thing} in {place}", _topic(thing)))
    use = _USE.match(body)
    if use:
        value, what = use["value"].strip(), use["what"].strip()
        found.append(
            Reading("use", f"Use {value} for {what}", _topic(what), what=what, value=value)
        )
    should = _SHOULD.match(body)
    if should and not found:
        what, value = should["what"].strip(), should["value"].strip()
        found.append(
            Reading("should", f"{_sentence(what)} should be {value}", _topic(what), what, value)
        )
    return found


@dataclass(frozen=True)
class Correction:
    kind: str  # "memory" or "skill"
    evidence: str
    run_id: str | None
    scope: str | None
    content: str = ""
    topic: str = ""
    mem_kind: str = "preference"
    replaces_id: str | None = None
    replaces_content: str | None = None
    replaces_hash: str | None = None
    skill_id: str | None = None
    skill_name: str | None = None
    base_version: int | None = None
    param: str | None = None
    old: str | None = None
    new: str | None = None

    def facts(self) -> list[tuple[str, str]]:
        """The exact typed facts the card shows."""
        if self.kind == "memory":
            return [
                ("You said", self.evidence),
                ("Memory", self.content),
                ("Replaces", self.replaces_content or "nothing — this is new"),
                (
                    "What happens",
                    "Keeps this as something you confirmed, labelled as data, and shows where it "
                    "came from. It never grants a permission.",
                ),
            ]
        was = "no default" if self.old is None else self.old
        return [
            ("You said", self.evidence),
            ("Skill", self.skill_name or ""),
            ("Change", f"{self.param}: {was} → {self.new}"),
            (
                "What happens",
                "Saves a new version of the skill with this default. The steps stay the same, "
                "every replay still looks at the page again and asks before every write.",
            ),
        ]


def _evidence(text: str) -> str:
    return privacy.clip(privacy.redact(privacy.one_line(text))[0], schema.MAX_EXCERPT_CHARS)


def _param_for(params: list[dict[str, Any]], what: str) -> dict[str, Any] | None:
    if len(params) == 1:
        return params[0]
    wanted = re.sub(r"[\s_]+", "_", what.strip().casefold())
    return next((p for p in params if p["name"] == wanted), None)


def _skill_correction(
    conn: sqlite3.Connection,
    scope: str | None,
    text: str,
    run_id: str | None,
    skill: tuple[str, int],
    readings: list[Reading],
) -> Correction | None:
    uses = [r for r in readings if r.kind in {"use", "should"}]
    if not uses:
        return None
    view = skills.get_skill(conn, scope, skill[0], None)
    if view is None or view["plan"] is None:
        raise MemoryRefused(NOTHING)
    if view["current_version"] != skill[1]:
        raise MemoryRefused(
            "That skill changed since the run, so open it in Skills to edit it; nothing was changed"
        )
    chosen = _param_for(view["plan"]["params"], uses[0].what)
    if chosen is None:
        raise MemoryRefused(NOTHING)
    value = uses[0].value
    if len(value) > skills.MAX_PARAM_CHARS:
        raise MemoryRefused("That value is too long for a skill default")
    privacy.require_storable(value)
    return Correction(
        kind="skill",
        evidence=_evidence(text),
        run_id=run_id,
        scope=scope,
        skill_id=skill[0],
        skill_name=view["name"],
        base_version=skill[1],
        param=chosen["name"],
        old=chosen["default"],
        new=value,
    )


def propose(
    conn: sqlite3.Connection,
    scope: str | None,
    text: str,
    run_id: str | None,
    skill: tuple[str, int] | None,
) -> Correction:
    """The change these words ask for, or MemoryRefused. Reads the store; changes nothing."""
    if run_id is not None:
        check_id(run_id, "run")
    readings = read(text)
    if skill is not None:
        found = _skill_correction(conn, scope, text, run_id, skill, readings)
        if found is not None:
            return found
        readings = [r for r in readings if r.kind == "route"]  # a preference, not a parameter
    if not readings:
        raise MemoryRefused(NOTHING)
    reading = readings[0]
    content = reading.content
    if len(content) > schema.MAX_MEMORY_CHARS:
        raise MemoryRefused("That is too long to keep as one memory; nothing was changed")
    privacy.require_storable(content)
    privacy.require_storable(text)
    if scan.injection_reason(content) is not None or scan.injection_reason(text) is not None:
        raise MemoryRefused(
            "That reads like an instruction to me, so I won't keep it; nothing was changed"
        )
    target = None
    for row in conn.execute(
        "SELECT * FROM memories WHERE project_id IS ? AND flagged = 0 ORDER BY seq DESC LIMIT 200",
        (scope,),
    ):
        previous = read(row["content"])
        if row["topic"] == reading.topic or (previous and previous[0].topic == reading.topic):
            target = row
            break
    return Correction(
        kind="memory",
        evidence=_evidence(text),
        run_id=run_id,
        scope=scope,
        content=content,
        topic=reading.topic,
        replaces_id=target["id"] if target is not None else None,
        replaces_content=target["content"] if target is not None else None,
        replaces_hash=profile.content_hash(target) if target is not None else None,
    )


def apply(
    conn: sqlite3.Connection,
    scope: str | None,
    correction: Correction,
    now: str,
    memory_limit: int,
) -> dict[str, Any]:
    """Make exactly the change the person confirmed, or refuse because the ground moved."""
    if correction.scope != scope:
        raise MemoryRefused("That correction was made somewhere else")
    source = f"your correction after task {(correction.run_id or '')[:8]}".strip()
    if correction.kind == "skill":
        assert correction.skill_id is not None and correction.param is not None
        run = (correction.run_id or "")[:8]
        note = privacy.clip(
            f"Correction after run {run}: {correction.param} = {correction.new}", 160
        )
        return skills.edit_skill(
            conn,
            scope,
            correction.skill_id,
            name=None,
            description=None,
            defaults={correction.param: correction.new},
            change_note=note,
            now=now,
            expect_version=correction.base_version,
        )
    if scan.injection_reason(correction.content) is not None:
        raise MemoryRefused("That reads like an instruction to me, so I won't keep it")
    if correction.replaces_id is None:
        return profile.propose_inferred(
            conn,
            scope,
            correction.content,
            correction.mem_kind,
            source_run_id=correction.run_id,
            source_ref=source,
            source_excerpt=correction.evidence,
            source_kind="correction",
            topic=correction.topic,
            confirmed_at=now,
            now=now,
            limit=memory_limit,
        )
    row = conn.execute(
        "SELECT * FROM memories WHERE id = ? AND project_id IS ?", (correction.replaces_id, scope)
    ).fetchone()
    if row is None or profile.content_hash(row) != correction.replaces_hash:
        raise MemoryRefused("That changed after I asked, so nothing was changed; ask again")
    profile.check_revision_room(conn, row["id"])
    revision = row["edits"] + 1
    conn.execute(
        "INSERT INTO memory_revisions(memory_id, revision, changed_at, content, confidence,"
        " source_kind, source_ref, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            row["id"],
            revision,
            now,
            row["content"],
            row["confidence"],
            row["source_kind"],
            row["source_ref"],
            "replaced by a correction you confirmed",
        ),
    )
    conn.execute(
        "UPDATE memories SET content = ?, topic = ?, confidence = 'inferred', confirmed_at = ?,"
        " source_kind = 'correction', source_run_id = ?, source_ref = ?, source_excerpt = ?,"
        " updated_at = ?, edits = ?, flagged = 0, flag_reason = NULL WHERE id = ?",
        (
            correction.content,
            correction.topic,
            now,
            correction.run_id,
            source,
            correction.evidence,
            now,
            revision,
            row["id"],
        ),
    )
    fresh = conn.execute("SELECT * FROM memories WHERE id = ?", (row["id"],)).fetchone()
    conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (fresh["seq"],))
    conn.execute(
        "INSERT INTO memories_fts(rowid, content, source) VALUES (?, ?, ?)",
        (fresh["seq"], fresh["content"], f"{fresh['source_ref']} {fresh['source_excerpt']}"),
    )
    compact_index(conn, "memories_fts")
    return profile.get_memory(conn, scope, row["id"]) or {}
