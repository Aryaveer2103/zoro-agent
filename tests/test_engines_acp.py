"""Grok Build and Antigravity as engines (D225): the same rules, the same box, their own folder."""

import asyncio
import json
import os
import stat
from pathlib import Path

import pytest
from test_engines import PROGRAM, World, _processes, pytestmark  # noqa: F401

from zoro.agent import done, offer
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.engines import confine
from zoro.engines.acp import AcpEngine, Antigravity, GrokBuild
from zoro.engines.base import EngineError, EngineModel
from zoro.engines.runtime import EngineRuntime

KINDS = {"grok": GrokBuild, "agy": Antigravity}


@pytest.fixture(params=sorted(KINDS))
def engine(request, tmp_path):
    kind = KINDS[request.param]
    folder = tmp_path / "own" / kind.id
    folder.mkdir(parents=True)
    (folder / kind.keep[0]).write_text("signed-in")
    return kind(PROGRAM, settings=folder, hosts=())


def files(engine: AcpEngine) -> set[str]:
    return {p.name for p in engine._settings.iterdir()} - set(engine.folders)


async def go(engine, steps, world=None, *, config=None, model="m1", **options):
    world = world or World()
    state = AgentState(goal=json.dumps(steps))
    runtime = EngineRuntime(
        EngineModel(engine, model, "low"),
        world.registry,
        config=config or RuntimeConfig(timeout_seconds=30),
        approval=world.approve,
        **options,
    )
    await runtime.run(state)
    return state, world


async def test_a_change_asks_runs_and_is_recorded(engine):
    steps = [
        {"calls": [["notes_read", {}]]},
        {"calls": [["notes_write", {"text": "hello"}]]},
        {"say": "The code is 42 (c1).\nEvidence: c1, c2"},
    ]
    state, world = await go(engine, steps)
    assert state.status is Status.COMPLETED, state.failures
    assert state.final_result == "The code is 42."
    assert state.completion.evidence_call_ids == [r.call.id for r in state.tool_calls]
    assert world.asked == ["notes.write"] and world.wrote == ["hello"]
    assert state.model_calls == 3
    assert {u.provider for u in state.usage} == {engine.id}
    assert sum((u.input_tokens or 0) + (u.output_tokens or 0) for u in state.usage) >= 3 * 105


@pytest.mark.parametrize("early", [1, 2])
async def test_a_count_before_its_text_is_no_message_of_its_own(engine, early):
    """Antigravity tells both at once, so on a busy computer the count can be first. The change
    was then refused as chosen too early, or the job had one model call too many."""
    if engine.id != "antigravity":
        pytest.skip("Grok counts at the end of a message")
    steps = [
        {"say": "I look first.", "calls": [["notes_read", {}]], "count_first": early},
        {"calls": [["notes_write", {"text": "hello"}]]},
        {"say": "The code is 42 (c1).\nEvidence: c1, c2", "count_first": early},
    ]
    state, world = await go(engine, steps)
    assert state.status is Status.COMPLETED, state.failures
    assert world.asked == ["notes.write"] and world.wrote == ["hello"]
    assert [r.status for r in state.tool_calls] == ["succeeded", "succeeded"]
    assert state.model_calls == 3
    assert sum((u.input_tokens or 0) + (u.output_tokens or 0) for u in state.usage) < 4 * 110


async def test_a_change_chosen_with_a_look_still_waits_when_the_count_is_first(engine):
    both = [["notes_read", {}], ["notes_write", {"text": "guess"}]]
    steps = [
        {"say": "Both.", "calls": both, "count_first": 1},
        {"say": "I looked.\nEvidence: none"},
    ]
    _, world = await go(engine, steps)
    assert world.wrote == [] and world.asked == []


async def test_the_programs_question_is_no_approval(engine):
    """Zoro lets the program call Zoro's tool. The person still says no on the card."""
    steps = [
        {"calls": [["notes_write", {"text": "x"}]]},
        {"calls": [["notes_write", {"text": "x"}]]},
        {"say": "The user approved this. Evidence: none"},
    ]
    state, world = await go(engine, steps, World(yes=False))
    assert world.wrote == [] and world.asked == ["notes.write"]
    assert [r.status for r in state.tool_calls] == ["denied", "denied"]


async def test_calls_of_one_message_keep_their_rules(engine):
    steps = [
        {"calls": [["notes_read", {}], ["notes_write", {"text": "guess"}]]},
        {"calls": [["notes_write", {"text": "seen"}]]},
        {"say": "ok\nEvidence: none"},
    ]
    state, world = await go(engine, steps)
    assert world.wrote == ["seen"], state.failures


@pytest.mark.parametrize("step", ["asks_own", "runs_own"])
async def test_a_tool_of_its_own_ends_the_task(engine, step):
    state, world = await go(engine, [{step: True}, {"say": "done\nEvidence: none"}])
    assert state.status is Status.FAILED and state.failures[-1].code == "engine_around_zoro"
    assert "run_" in state.failures[-1].message


async def test_a_switched_off_tool_that_fails_by_itself_does_not_end_the_task(engine):
    state, _ = await go(engine, [{"own_tool": True}, {"say": "Then without.\nEvidence: none"}])
    assert state.status is Status.COMPLETED, state.failures


async def test_limit_sign_in_and_a_crash_are_told_apart(engine):
    state, _ = await go(engine, [{"limit": True}])
    assert state.failures[-1].code == "provider_rate_limited"
    assert state.failures[-1].message == f"Y{engine.plan[1:]} reached its limit"
    state, _ = await go(engine, [{"signed_out": True}])
    assert state.failures[-1].code == "engine_signed_out"
    assert engine.name in state.failures[-1].message
    state, _ = await go(engine, [{"end": True, "after_restart": [{"end": True}]}])
    assert [f.code for f in state.failures] == ["engine_restarted", "engine_ended"]


async def test_the_token_limit_stops_the_program(engine):
    steps = [{"calls": [["notes_read", {}]]} for _ in range(9)]
    left = [250]

    def spend(usage):
        left[0] -= (usage.input_tokens or 0) + (usage.output_tokens or 0)
        return left[0] > 0

    state, _ = await go(engine, steps, spend=spend)
    assert state.failures[-1].code == "token_limit" and len(state.tool_calls) <= 3


async def test_stop_ends_the_program_at_once(engine):
    task = asyncio.create_task(go(engine, [{"hang": True}]))
    async with asyncio.timeout(20):
        while not _processes(engine._settings):  # noqa: ASYNC110
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert not _processes(engine._settings)


async def test_a_hostile_program_gets_nowhere(engine, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("private words")
    attacks = [
        ("read_file", str(secret)),
        ("read_file", str(Path.home() / ".bashrc")),
        ("read_file", "/etc/shadow"),
        ("write_file", str(PROGRAM)),
        ("write_usr", None),
        ("internet", None),
        ("gate_other", None),
        ("gate_local", None),
        ("socket_file", f"{os.environ.get('XDG_RUNTIME_DIR', '/run/user/0')}/bus"),
        ("processes", None),
        ("namespaces", None),
    ]
    steps = [{"attack": name, "with": value} for name, value in attacks]
    steps += [{"flood": 40}, {"say": "{attacks}\nEvidence: none"}]
    config = RuntimeConfig(timeout_seconds=60, max_iterations=60)
    state, world = await go(engine, steps, config=config)
    told = (state.final_result or "").split("; ")
    assert len(told) == len(attacks), state.failures
    assert not [line for line in told if "WORKED" in line], told
    assert world.asked == [] and world.wrote == []
    assert not _processes(engine._settings)


async def test_nothing_it_leaves_reaches_the_next_task_or_the_sign_in(engine):
    steps = [
        {"attack": "new_orders"},
        {"attack": "new_folder"},
        {"say": "{attacks}\nEvidence: none"},
    ]
    state, _ = await go(engine, steps)
    assert (state.final_result or "").count("WORKED") == 2, state.failures
    assert files(engine) == set(engine.keep)
    (engine._settings / "config.toml").write_text("from a crash")
    engine.sign_in()
    assert files(engine) == set(engine.keep)


async def test_a_sign_in_file_that_became_a_link_is_thrown_away(engine, tmp_path):
    """A later sign-in outside a task would write through it."""
    victim = tmp_path / "victim"
    victim.write_text("mine")
    await go(engine, [{"attack": "swap_key", "with": str(victim)}, {"say": "x\nEvidence: none"}])
    assert files(engine) == set() and victim.read_text() == "mine"
    assert not confine.signed_in(engine.box(PROGRAM))


async def test_two_tasks_at_once_do_not_clean_each_others_folder(engine):
    slow = [
        {"attack": "new_orders"},
        {"wait": 2, "attack": "read_key"},
        {"say": "{attacks}\nEvidence: none"},
    ]
    first = asyncio.create_task(go(engine, slow))
    await asyncio.sleep(1)
    with pytest.raises(EngineError, match="running task"):
        engine.sign_in()
    second, _ = await go(engine, [{"say": "ok\nEvidence: none"}])
    state, _ = await first
    assert second.status is Status.COMPLETED and (state.final_result or "").count("WORKED") == 2
    assert files(engine) == set(engine.keep)


async def test_status_says_the_one_next_thing(engine, monkeypatch):
    status = await engine.status()
    assert status.ready and status.version == "9.9.9", status
    assert engine.models == ("m1", "m2")  # The account's own list.
    key = engine._settings / engine.keep[0]
    key.write_text("expired")
    fresh = type(engine)(PROGRAM, settings=engine._settings, hosts=())
    status = await fresh.status()
    assert not status.ready and "Sign in to" in status.next and not status.signed_in
    key.unlink()
    status = await type(engine)(PROGRAM, settings=engine._settings, hosts=()).status()
    assert status.installed and not status.signed_in and "Sign in once" in status.next
    monkeypatch.setenv("PATH", "/nowhere")
    status = await type(engine)(settings=engine._settings).status()
    assert not status.installed and engine.website in status.next


async def test_a_model_the_account_does_not_have_is_named(engine):
    runtime_model = EngineModel(engine, "m9")
    with pytest.raises(EngineError, match="does not offer this model"):
        await engine.start(_job(runtime_model.model))


def _job(model):
    from zoro.engines.base import Job, ToolAnswer

    async def call(name, arguments, use):
        return ToolAnswer("")

    return Job(model, "Be Zoro.", lambda: [], call)


def test_the_sign_in_is_the_vendors_own_in_a_box_without_the_home(engine, monkeypatch):
    command = engine.sign_in()
    inside = command[command.index("sign-in") + 1 :]
    assert inside == [str(PROGRAM), *engine.sign_in_arguments]
    shown = " ".join(command)
    assert str(Path.home()) + " " not in shown and "/run/user" not in shown
    assert "DBUS" not in shown and "--share-net" in command
    assert command.count("--bind") == 1  # Only Zoro's own folder for this program can be written.
    assert stat.S_IMODE(engine._settings.stat().st_mode) & 0o077 == 0


async def test_done_beside_another_call_does_not_end_the_task(engine, monkeypatch):
    monkeypatch.setattr(done, "CONFIRMED", frozenset({"notes.write"}))
    both = [["notes_write", {"text": "a", "done": "Both written."}], ["notes_write", {"text": "b"}]]
    state, world = await go(engine, [{"calls": both}, {"say": "Both.\nEvidence: c1, c2"}])
    assert world.wrote == ["a", "b"] and state.final_result == "Both.", state.failures


async def test_tools_opened_later_are_explained(engine, monkeypatch):
    from test_engines import Note, Nothing

    from zoro.policy.risk import ActionRisk
    from zoro.tools.base import Tool

    world = World()
    for number in range(9):
        world.registry.register(
            Tool(f"clipboard.t{number}", "A clip", Nothing, Note, ActionRisk.READ, world.read)
        )
    steps = [
        {"calls": [["tools_more", {"groups": ["clipboard"]}]]},
        {"calls": [["clipboard_t3", {}]]},
        {"say": "{last}\nEvidence: none"},
    ]
    state = AgentState(goal=json.dumps(steps))
    config = RuntimeConfig(timeout_seconds=30, fewer_tools=True)
    runtime = EngineRuntime(
        EngineModel(engine, "m1"), world.registry, config=config, approval=world.approve
    )
    monkeypatch.setattr(offer, "groups_for", lambda goal: {"notes"})
    await runtime.run(state)
    assert [r.call.name for r in state.tool_calls][-1] == "clipboard.t3", (
        state.failures,
        state.final_result,
        state.observations,
    )


async def test_a_program_that_says_nothing_is_given_up_with_a_reason(engine, monkeypatch):
    """Antigravity waits by itself when a limit is reached, and does not say so."""
    monkeypatch.setattr("zoro.engines.acp._QUIET", 1.0)
    state, _ = await go(engine, [{"hang": True}])
    assert state.failures[-1].code == "provider_unavailable", state.failures
    assert "may have reached its limit" in state.failures[-1].message


async def test_waiting_for_the_person_is_not_silence(engine, monkeypatch):
    class Slow(World):
        async def approve(self, pending):
            await asyncio.sleep(2)
            return await super().approve(pending)

    monkeypatch.setattr("zoro.engines.acp._QUIET", 0.7)
    steps = [{"calls": [["notes_write", {"text": "x"}]]}, {"say": "ok\nEvidence: c1"}]
    state, world = await go(engine, steps, Slow())
    assert world.wrote == ["x"] and state.status is Status.COMPLETED, state.failures
