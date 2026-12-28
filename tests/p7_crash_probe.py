"""A child process that is killed (os._exit) at one named boundary of a two-write task.

    python tests/p7_crash_probe.py <journal dir> <world dir> <boundary> <clobber 0|1>

Exit code 137 means it died at the boundary; 0 means the boundary was never reached."""

import asyncio
import os
import sys
import threading
from collections import Counter
from pathlib import Path

from autonomy_fakes import Approvals, DiskWorld, ScriptedBrain, create, finish
from crash_matrix import PATHS

from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState
from zoro.autonomy.journal import ActionJournal, JournaledRegistry


async def run(directory: Path, world: DiskWorld, hook) -> None:
    store = ActionJournal(directory, hook=hook)
    state = AgentState(goal="make two files")
    approvals = Approvals()

    async def approve(pending):
        hook("approval")
        return await approvals(pending)

    journal = await store.open_run(state)
    registry = JournaledRegistry(world.registry(), journal, state)
    brain = ScriptedBrain(create(PATHS[0]), create(PATHS[1]), finish())
    await AgentRuntime(brain, registry, approval=approve).run(state)
    await journal.end(state.status)
    await store.close()


def sabotage() -> None:
    """For the g7-a teeth test only: with P7_SABOTAGE=no_intent the intent is never written."""
    if os.environ.get("P7_SABOTAGE") == "no_intent":
        from zoro.autonomy.journal import RunJournal

        async def skip(self, action, call_id):  # noqa: ARG001
            await self.store.call(lambda: None)  # Waits for the queue, writes no intent.

        RunJournal.intent = skip  # type: ignore[method-assign]


def main() -> None:
    sabotage()
    directory, world_dir, target, clobber = sys.argv[1:5]
    counts: Counter[str] = Counter()
    lock = threading.Lock()

    def hook(point: str) -> str | None:
        with lock:
            counts[point] += 1
            if f"{point}#{counts[point]}" == target:
                os._exit(137)  # No cleanup, no flush, no atexit: as a killed process.
        return None

    world = DiskWorld(Path(world_dir), clobber=clobber == "1")
    asyncio.run(run(Path(directory), world, hook))


if __name__ == "__main__":
    main()
