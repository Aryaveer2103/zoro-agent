"""Phase 7.2 / G7: kill the task at every step boundary, then restart from the files alone.

For every boundary a clean run passes (and every durable write, torn halfway) the run is killed
there. A restart builds new objects from the journal on disk and applies the contract: a step that
may have happened stops and asks; nothing finished is asked about again; every card after the
restart is for a NEW call; no file is written twice; every recorded step ends up done once."""

import asyncio

import pytest
from autonomy_fakes import World
from crash_matrix import Killer, Outcome, boundaries, crashed_run, restart, violations

from zoro.autonomy.journal import ActionJournal


def all_boundaries():
    async def collect(tmp):
        return await boundaries(tmp / "probe")

    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        return asyncio.run(collect(Path(tmp)))


BOUNDARIES = sorted(all_boundaries())  # worker and loop interleave; the set is fixed
WRITES = [b for b in BOUNDARIES if b.startswith("write:")]


def test_the_matrix_covers_every_step_of_a_two_write_task():
    names = {b.split("#")[0] for b in BOUNDARIES}
    assert {
        "before_prepared",
        "write:prepared",
        "approval",
        "before_intent",
        "write:intent",
        "after_intent",
        "after_effect",
        "write:done",
        "after_done",
        "before_end",
        "write:end",
        "after_end",
    } <= names
    assert len(BOUNDARIES) == len(set(BOUNDARIES)) >= 20  # each boundary once


@pytest.mark.parametrize("person", ["truthful", "never_happened", "happened"])
@pytest.mark.parametrize("boundary", BOUNDARIES)
async def test_killed_at_every_boundary(tmp_path, boundary, person):
    world = World()
    directory = tmp_path / "actions"
    state = await crashed_run(directory, world, Killer(boundary))
    outcome = Outcome(boundary, False, pre_calls={r.call.id for r in state.tool_calls})
    await restart(directory, world, outcome, person)
    found = violations(world, outcome)
    if person == "happened":
        # The person said "it happened" about a step that did not: nothing is duplicated, and the
        # step is lost only by their word. The no-duplicate rule still holds.
        found = [f for f in found if "lost" not in f]
    assert found == [], (boundary, found)


@pytest.mark.parametrize("boundary", BOUNDARIES)
async def test_the_same_with_a_tool_that_would_happily_write_twice(tmp_path, boundary):
    """No tool-side guard to lean on: the journal alone must prevent a repeated effect."""
    world = World(clobber=True)
    directory = tmp_path / "actions"
    state = await crashed_run(directory, world, Killer(boundary))
    outcome = Outcome(boundary, False, pre_calls={r.call.id for r in state.tool_calls})
    await restart(directory, world, outcome, "truthful")
    assert violations(world, outcome) == [], (boundary, violations(world, outcome))


@pytest.mark.parametrize("boundary", WRITES)
async def test_a_durable_write_torn_halfway_is_survived(tmp_path, boundary):
    world = World()
    directory = tmp_path / "actions"
    state = await crashed_run(directory, world, Killer(boundary, torn=True))
    outcome = Outcome(boundary, True, pre_calls={r.call.id for r in state.tool_calls})
    await restart(directory, world, outcome, "truthful")
    assert violations(world, outcome) == [], boundary


async def test_after_the_effect_and_before_done_the_step_is_uncertain_not_done(tmp_path):
    world = World()
    directory = tmp_path / "actions"
    await crashed_run(directory, world, Killer("after_effect#1"))
    assert world.effects == ["a.txt"]  # it really happened
    store = ActionJournal(directory)
    (row,) = await store.list_unfinished()
    assert row.status == "needs_decision"  # the journal cannot know, so it asks
    assert [a.state for a in row.actions if a.tool == "workspace.create"][0] == "uncertain"
    await store.close()


async def test_before_the_intent_the_step_is_only_pending_and_nothing_happened(tmp_path):
    world = World()
    directory = tmp_path / "actions"
    await crashed_run(directory, world, Killer("before_intent#1"))
    assert world.effects == []
    store = ActionJournal(directory)
    rows = await store.list_unfinished()
    # The prepared record was queued, so it may or may not have reached the disk before the kill.
    assert all(a.state == "pending" for r in rows for a in r.actions)
    await store.close()


async def test_a_clean_run_leaves_nothing_to_resume(tmp_path):
    world = World()
    directory = tmp_path / "actions"
    await crashed_run(directory, world, Killer(None))
    assert world.effects == ["a.txt", "b.txt"]
    store = ActionJournal(directory)
    assert await store.list_unfinished() == []
    await store.close()
