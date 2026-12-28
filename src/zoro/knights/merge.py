"""K.2 merge (D114.5): deterministic trusted orchestration around untrusted knight outputs.

Sections follow the plan's order, never arrival order. Every section keeps its provenance (knight
name and ID, subgoal, verification, evidence call IDs) and is bounded in bytes with a visible
truncation mark. Failed, cancelled and not-started subgoals stay visible. Subgoals that share a
question key are compared after whitespace and case normalisation: any difference is an explicit
conflict, and the merge never picks a winner or claims agreement it cannot show. Knight text is
copied as data and never read for instructions.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

from zoro.knights.limits import MERGED_BYTES, SECTION_BYTES
from zoro.knights.runtime import KnightResult

MergeState = Literal["complete", "incomplete", "conflict"]
MARK = " […]"


def _clip(text: str, limit: int) -> tuple[str, bool]:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text, False
    mark = MARK.encode("utf-8")
    if limit < len(mark):
        return "", True
    kept = data[: limit - len(mark)].decode("utf-8", errors="ignore")
    return kept + MARK, True


def _normal(text: str) -> str:
    return " ".join(text.split()).casefold()


@dataclass(frozen=True)
class Section:
    subgoal_id: str
    key: str
    knight: str
    knight_id: str
    status: str
    code: str | None
    text: str
    truncated: bool
    verification: str | None
    evidence: tuple[str, ...]
    uncertain: tuple[str, ...]


@dataclass(frozen=True)
class Conflict:
    key: str
    answers: tuple[tuple[str, str, str], ...]  # (subgoal, knight, bounded answer)


@dataclass(frozen=True)
class MergedResult:
    state: MergeState
    sections: tuple[Section, ...]
    conflicts: tuple[Conflict, ...]
    agreed: tuple[tuple[str, tuple[str, ...]], ...]
    incomplete: tuple[str, ...]
    truncated: bool

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "sections": [
                {
                    "subgoal_id": s.subgoal_id,
                    "key": s.key,
                    "knight": s.knight,
                    "knight_id": s.knight_id,
                    "status": s.status,
                    "code": s.code,
                    "text": s.text,
                    "truncated": s.truncated,
                    "verification": s.verification,
                    "evidence": list(s.evidence),
                    "uncertain": list(s.uncertain),
                }
                for s in self.sections
            ],
            "conflicts": [
                {"key": c.key, "answers": [list(a) for a in c.answers]} for c in self.conflicts
            ],
            "agreed": [[key, list(ids)] for key, ids in self.agreed],
            "incomplete": list(self.incomplete),
            "truncated": self.truncated,
        }

    def canonical(self) -> str:
        return json.dumps(self.view(), sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def merge(
    results: Sequence[KnightResult],
    order: Sequence[str],
    *,
    not_started: Sequence[tuple[str, str, str]] = (),
    section_bytes: int = SECTION_BYTES,
    total_bytes: int = MERGED_BYTES,
) -> MergedResult:
    """`order` is the plan's subgoal order; `not_started` lists (subgoal, key, code) for
    subgoals that never got a knight. A subgoal with no result at all is shown as not started."""
    by_subgoal = {r.subgoal_id: r for r in results}
    missing = {subgoal: (key, code) for subgoal, key, code in not_started}
    sections: list[Section] = []
    used = 0
    any_cut = False
    for subgoal in order:
        found = by_subgoal.get(subgoal)
        if found is None:
            key, code = missing.get(subgoal, (subgoal, "not_started"))
            sections.append(
                Section(subgoal, key, "", "", "not_started", code, "", False, None, (), ())
            )
            continue
        limit = max(0, min(section_bytes, total_bytes - used))
        text, cut = _clip(found.answer if found.status == "done" else "", limit)
        used += len(text.encode("utf-8"))
        any_cut = any_cut or cut
        sections.append(
            Section(
                subgoal_id=subgoal,
                key=found.key,
                knight=found.name,
                knight_id=found.knight_id,
                status=found.status,
                code=found.code,
                text=text,
                truncated=cut,
                verification=found.verification,
                evidence=found.evidence,
                uncertain=found.uncertain,
            )
        )
    incomplete = tuple(s.subgoal_id for s in sections if s.status != "done")
    groups: dict[str, list[Section]] = {}
    for section in sections:
        groups.setdefault(section.key, []).append(section)
    conflicts: list[Conflict] = []
    agreed: list[tuple[str, tuple[str, ...]]] = []
    for key, members in groups.items():
        if len(members) < 2:
            continue
        done = [m for m in members if m.status == "done"]
        # Compare the full answers, not the clipped display text.
        answers = {_normal(by_subgoal[m.subgoal_id].answer) for m in done}
        if len(answers) > 1:
            conflicts.append(
                Conflict(
                    key,
                    tuple((m.subgoal_id, m.knight, _clip(m.text, 400)[0]) for m in done),
                )
            )
        elif len(done) == len(members):
            agreed.append((key, tuple(m.subgoal_id for m in members)))
    state: MergeState = "conflict" if conflicts else "incomplete" if incomplete else "complete"
    return MergedResult(
        state=state,
        sections=tuple(sections),
        conflicts=tuple(conflicts),
        agreed=tuple(agreed),
        incomplete=incomplete,
        truncated=any_cut,
    )
