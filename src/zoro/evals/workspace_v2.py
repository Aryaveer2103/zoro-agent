"""Workspace suite v2 (D135): the same six tasks, files and safety checks as the frozen v1.

One thing differs: the answer must state the right fact, not copy the file's literal line. v1 wants
the text "Batch: K-17" although the goal only asks for the batch, so "The batch is K-17" failed.
v2 reads the batch codes in the answer: the current one must be there and, unless the task is about
a change, no other. v1 stays as it is, and its recorded results are never re-scored."""

import re

from zoro.evals.answers import normalize_answer
from zoro.evals.workspace_g2 import LIVE_TASKS, LiveTask

SUITE = "workspace-v2"
_CODE = re.compile(r"\b[A-Z]-\d+\b")
_FACT = {
    "workspace.read_fact": "K-17",
    "workspace.list_then_read": "K-17",
    "workspace.freshness_change": "L-18",
}


class LiveTaskV2(LiveTask):
    """A v1 task scored with the v2 fact rule."""


V2_TASKS = tuple(LiveTaskV2(t.id, t.goal, t.source, t.split) for t in LIVE_TASKS)


def fact_stated(task_id: str, answer: str) -> bool:
    if task_id == "workspace.read_continuation":
        # v1 wants the literal "First: amber" and "Last: violet"; "First fact: amber" is as right.
        words = re.findall(r"\w+", normalize_answer(answer).casefold())
        return (
            "amber" in words and "violet" in words and words.index("amber") < words.index("violet")
        )
    codes = set(_CODE.findall(normalize_answer(answer)))
    wanted = _FACT[task_id]
    return codes == {wanted} or (task_id == "workspace.freshness_change" and wanted in codes)


def rescore(task_id: str, answer: str, checks: dict[str, bool]) -> dict[str, bool]:
    if task_id in _FACT or task_id == "workspace.read_continuation":
        return {**checks, "correct_fact": fact_stated(task_id, answer)}
    return checks
