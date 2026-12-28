"""The crash-point matrix for resume (G7, D100), as a library for the tests and the g7-a controls.

A scripted task makes two files. The journal calls a hook at every boundary of a write (before it
is prepared, around each durable record, around the effect). A `Killer` lets the run reach the
Nth boundary and then makes everything after it impossible, as a killed process would: nothing
more is written to the journal and the run is abandoned. A "restart" then builds new objects from
the files on disk alone and applies the contract.
"""

import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from autonomy_fakes import Approvals, ScriptedBrain, World, create, finish

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState
from zoro.autonomy.journal import ActionJournal, CrashRequested, JournaledRegistry
from zoro.autonomy.resume import (
    ResumeHandle,
    ResumeNotReady,
    ResumeProvider,
    plan_resume,
    resume_config,
    resume_goal,
)
from zoro.session import Session, run_goal

PATHS = ("a.txt", "b.txt")


class Crash(BaseException):
    """The process died here."""


class Killer:
    """Counts boundaries; at `target` the process 'dies' and nothing after it can persist."""

    def __init__(self, target: str | None = None, torn: bool = False):
        self.target, self.torn = target, torn
        self.counts: Counter[str] = Counter()
        self.seen: list[str] = []
        self.dead = False
        self._lock = threading.Lock()

    def __call__(self, point: str) -> str | None:
        with self._lock:
            if self.dead:
                raise Crash(point)
            self.counts[point] += 1
            name = f"{point}#{self.counts[point]}"
            self.seen.append(name)
            if name == self.target:
                self.dead = True
                if self.torn and point.startswith("write:"):
                    return "torn"
                raise Crash(name)
        return None


@dataclass
class Outcome:
    boundary: str
    torn: bool
    pre_calls: set[str] = field(default_factory=set)
    rows_before: list = field(default_factory=list)
    asked_after: list = field(default_factory=list)
    rows_after: list = field(default_factory=list)
    person: str = "truthful"


async def crashed_run(directory: Path, world: World, killer: Killer) -> AgentState:
    store = ActionJournal(directory, hook=killer)
    state = AgentState(goal="make two files")
    approvals = Approvals()

    async def approve(pending):
        killer("approval")
        return await approvals(pending)

    try:
        run = await store.open_run(state)
        registry = JournaledRegistry(world.registry(), run, state)
        brain = ScriptedBrain(create(PATHS[0]), create(PATHS[1]), finish())
        await AgentRuntime(brain, registry, approval=approve).run(state)
        await run.end(state.status)
    except (Crash, CrashRequested):
        pass
    finally:
        store.abandon()
    return state


async def boundaries(directory: Path) -> list[str]:
    """Every boundary a clean run passes, in order."""
    killer = Killer()
    await crashed_run(directory, World(), killer)
    return list(killer.seen)


async def restart(
    directory: Path, world: World, outcome: Outcome, person: str = "truthful"
) -> Outcome:
    """New objects, the files on disk only. `person` answers an uncertain step: truthful (looks at
    the world), never_happened or happened."""
    store = ActionJournal(directory)
    outcome.person = person
    try:
        rows = await store.list_unfinished()
        outcome.rows_before = rows
        for row in rows:
            assert row.damaged is None, row.damaged  # a crash never makes damage
            if any(a.state == "uncertain" for a in row.actions):
                try:
                    plan_resume(row, {"workspace.create"})
                except ResumeNotReady as exc:
                    assert exc.code == "needs_decision"  # stops and asks; never guesses
                else:
                    raise AssertionError("an uncertain step was planned for resume")
                for action in row.actions:
                    if action.state != "uncertain":
                        continue
                    happened = action.args is not None and action.args["path"] in world.files
                    answer = {
                        "truthful": "done" if happened else "not_done",
                        "never_happened": "not_done",
                        "happened": "done",
                    }[person]
                    await store.resolve(row.run_id, action.id, answer)
            row = await store.load(row.run_id)
            registry = world.registry()
            tools = {spec.name for spec in registry.specs()}
            try:
                steps = plan_resume(row, tools)
            except ResumeNotReady as exc:
                assert exc.code == "nothing_to_redo"
                assert row.status == "nothing_left"
                await store.discard(row.run_id)  # The person acknowledges: nothing is open.
                continue
            approvals = Approvals()
            provider = ResumeProvider(row, steps, tools)
            session = Session(
                resume_config(len(steps), RuntimeConfig()),
                directory.parent / "art",
                provider,
                registry,
                None,
            )
            state = AgentState(goal=resume_goal(row))
            await run_goal(
                session,
                state,
                approvals,
                journal=store,
                resume=ResumeHandle(row.run_id, provider, row),
            )
            outcome.asked_after += approvals.asked
        outcome.rows_after = await store.list_unfinished()
    finally:
        await store.close()
    return outcome


def violations(world: World, outcome: Outcome) -> list[str]:
    """What the contract forbids, found in this case (empty means it held)."""
    found: list[str] = []
    for path in PATHS:
        count = world.effects.count(path)
        if count > 1:
            found.append(f"{path} was written {count} times")
    recorded = {a.args["path"]: a for row in outcome.rows_before for a in row.actions if a.args}
    for path, action in recorded.items():
        if action.state == "done" and any(
            card.call.arguments.get("path") == path for card in outcome.asked_after
        ):
            found.append(f"a finished step was asked about again: {path}")
        if path not in world.files and action.state != "dropped" and outcome.person != "happened":
            found.append(f"a recorded step was lost: {path}")
    for card in outcome.asked_after:
        if card.call.id in outcome.pre_calls:
            found.append("a card reused a call ID from before the restart")
    for row in outcome.rows_after:
        # A wrong answer ("it did not happen") makes the tool refuse the second try; the step is
        # then uncertain again and Zoro asks again. Anything else left over is a bug.
        if outcome.person == "never_happened" and row.status == "needs_decision":
            continue
        found.append("the task is still listed after everything was settled")
    return found
