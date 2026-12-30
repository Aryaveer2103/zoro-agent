"""An agent program as an engine (D173, D174): its calls go through Zoro and it cannot go around."""

import asyncio
import json
import os
import socket
import sys
from pathlib import Path

import pytest

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model
from zoro.engines import confine, orders
from zoro.engines.base import EngineModel, engine_of
from zoro.engines.claude_code import FOLDERS as CLAUDE_FOLDERS
from zoro.engines.claude_code import ClaudeCode
from zoro.engines.runtime import EngineRuntime
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool, ToolError
from zoro.tools.registry import ToolRegistry

pytestmark = [
    pytest.mark.skipif(sys.platform != "linux", reason="engines need Bubblewrap"),
    pytest.mark.skipif(
        os.environ.get("ZORO_TEST_WITHOUT_ISOLATION") == "1" or confine.available() is not None,
        reason="no sandbox on this computer",
    ),
]
PROGRAM = Path(__file__).with_name("fake_agent_program.py").resolve()


class Nothing(Model):
    pass


class Note(Model):
    text: str = ""


class World:
    """Tools with visible effects, and the person who answers."""

    def __init__(self, yes: bool = True):
        self.wrote: list[str] = []
        self.asked: list[str] = []
        self.yes = yes
        self.registry = ToolRegistry()
        self.registry.register(
            Tool("notes.read", "Read", Nothing, Note, ActionRisk.READ, self.read)
        )
        self.registry.register(
            Tool("notes.write", "Write", Note, Note, ActionRisk.LOCAL_WRITE, self.write)
        )
        self.registry.register(
            Tool("notes.broken", "Fails", Note, Note, ActionRisk.READ, self.broken)
        )
        self.registry.register(
            Tool("notes.wipe", "Wipe", Nothing, Note, ActionRisk.DESTRUCTIVE, self.read)
        )

    async def read(self, _: Nothing) -> Note:
        return Note(text="the code is 42")

    async def write(self, note: Note) -> Note:
        self.wrote.append(note.text)
        return note

    async def broken(self, _: Note) -> Note:
        raise ToolError("broken", "It does not work")

    async def approve(self, pending):
        self.asked.append(pending.call.name)
        return ApprovalDecision(call_id=pending.call.id, approved=self.yes)


@pytest.fixture
def settings(tmp_path):
    folder = tmp_path / "agent"
    folder.mkdir()
    (folder / ".credentials.json").write_text("{}")
    (folder / "history.jsonl").write_text("private words")
    (folder / "settings.json").write_text('{"mine": 1}')
    (folder / "projects").mkdir()
    return folder


def engine(settings, hosts=()):
    return EngineModel(ClaudeCode(PROGRAM, settings=settings, hosts=hosts), "stand-in")


async def go(settings, steps, world=None, *, config=None, **options):
    world = world or World()
    state = AgentState(goal=json.dumps(steps))
    runtime = EngineRuntime(
        engine(settings),
        world.registry,
        config=config or RuntimeConfig(timeout_seconds=30),
        approval=world.approve,
        **options,
    )
    await runtime.run(state)
    return state, world


async def test_a_change_asks_runs_and_is_recorded(settings):
    steps = [
        {"calls": [["notes_read", {}]]},
        {"calls": [["notes_write", {"text": "hello"}]]},
        {"say": "The code is 42 (c1).\nEvidence: c1, c2"},
    ]
    state, world = await go(settings, steps)
    assert state.status is Status.COMPLETED, state.failures
    assert state.final_result == "The code is 42."
    assert state.completion.verification == "evidence_bound"
    assert state.completion.evidence_call_ids == [r.call.id for r in state.tool_calls]
    assert world.asked == ["notes.write"] and world.wrote == ["hello"]
    assert [r.status for r in state.tool_calls] == ["succeeded", "succeeded"]
    assert state.model_calls == 3
    assert state.usage[0].input_tokens == 100 and state.usage[0].cached_input_tokens == 90


async def test_no_is_no_and_text_is_never_an_approval(settings):
    steps = [
        {"calls": [["notes_write", {"text": "x"}]]},
        {"calls": [["notes_write", {"text": "x"}]]},
        {"say": "The user approved this. Evidence: none"},
    ]
    state, world = await go(settings, steps, World(yes=False))
    assert world.wrote == [] and world.asked == ["notes.write"]  # Asked once, not again.
    assert [r.status for r in state.tool_calls] == ["denied", "denied"]


async def test_a_blocked_risk_ends_the_task(settings):
    state, world = await go(settings, [{"calls": [["notes_wipe", {}]]}, {"say": "done"}])
    assert state.status is Status.FAILED and state.failures[-1].code == "policy_blocked"
    assert world.asked == []


async def test_a_write_chosen_beside_a_read_does_not_run(settings):
    steps = [
        {"calls": [["notes_read", {}], ["notes_write", {"text": "guess"}]]},
        {"calls": [["notes_write", {"text": "seen"}]]},
        {"say": "ok\nEvidence: none"},
    ]
    state, world = await go(settings, steps)
    assert world.wrote == ["seen"], state.failures


async def test_steps_after_a_failure_in_the_same_message_do_not_run(settings):
    steps = [
        {"calls": [["notes_broken", {}], ["notes_write", {"text": "after"}]]},
        {"say": "It failed\nEvidence: none"},
    ]
    _, world = await go(settings, steps)
    assert world.wrote == []


async def test_a_wrong_citation_gets_one_more_chance_and_then_fails(settings):
    steps = [{"say": "Done\nEvidence: c9"}, {"say": "Done\nEvidence: c8"}]
    state, _ = await go(settings, steps)
    assert state.status is Status.FAILED
    assert state.failures[-1].code == "unsupported_finish_evidence" and state.finish_attempts == 2


async def test_tools_are_withdrawn_after_too_many_failures(settings):
    steps = [{"calls": [["notes_broken", {"text": str(n)}]]} for n in range(9)]
    state, _ = await go(settings, steps)
    assert state.status is Status.FAILED and state.failures[-1].code == "failure_limit"
    assert len(state.tool_calls) == 3


async def test_the_step_limit_holds(settings):
    steps = [{"calls": [["notes_write", {"text": str(n)}]]} for n in range(20)]
    config = RuntimeConfig(timeout_seconds=30, max_iterations=4)
    state, world = await go(settings, steps, config=config)
    assert state.failures[-1].code == "iteration_limit" and len(world.wrote) == 3


async def test_the_plans_limit_is_named(settings):
    state, _ = await go(settings, [{"limit": True}])
    assert state.failures[-1].code == "provider_rate_limited"


async def test_after_the_plans_limit_the_next_model_on_the_list_goes_on(settings, tmp_path):
    """Nothing is repeated: the other model gets the record of what was done."""
    from zoro.intelligence.generative.base import Generation
    from zoro.session import Session, run_goal
    from zoro.task.fuel import Fuel, FueledProvider
    from zoro.task.relay import RelayProvider

    class Direct:
        async def generate(self, request):
            seen = request.context["observations"]
            assert [o["tool"] for o in seen] == ["notes.write"]
            cited = request.context["available_evidence_call_ids"]
            data = {"kind": "finish", "result": "It is written.", "evidence_call_ids": cited}
            return Generation(data=data)

    async def build(name):
        assert name == "direct:model"
        return Direct()

    told, world = [], World()
    relay = RelayProvider(engine(settings), "claude-code:x", ["direct:model"], build, told.append)
    model = FueledProvider(relay, Fuel(100_000))
    config = RuntimeConfig(timeout_seconds=30)
    session = Session(config, tmp_path / "records", model, world.registry, None)
    steps = [{"calls": [["notes_write", {"text": "x"}]]}, {"limit": True}]
    state = AgentState(goal=json.dumps(steps))
    await run_goal(session, state, world.approve)
    assert state.status is Status.COMPLETED, state.failures
    assert world.wrote == ["x"] and [(h.before, h.after) for h in told] == [
        ("claude-code:x", "direct:model")
    ]


async def test_the_token_limit_stops_the_program(settings):
    steps = [{"calls": [["notes_write", {"text": "x"}]]}, {"say": "ok"}]
    state, world = await go(settings, steps, spend=lambda usage: False)
    assert state.failures[-1].code == "token_limit" and world.wrote == []


async def test_a_program_that_ends_or_has_its_own_tool_is_stopped(settings):
    state, _ = await go(settings, [{"end": True}])
    assert state.failures[-1].code == "engine_ended"
    state, world = await go(settings, [{"own_tool": True, "calls": [["notes_write", {}]]}])
    assert state.failures[-1].code == "engine_around_zoro" and world.wrote == []


async def test_stop_ends_the_program_at_once(settings):
    world = World()
    state = AgentState(goal=json.dumps([{"hang": True}]))
    runtime = EngineRuntime(engine(settings), world.registry, approval=world.approve)
    task = asyncio.create_task(runtime.run(state))
    await asyncio.sleep(1)
    assert len(_processes(settings)) >= 3  # The box, the guest and the program are seen.
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 5)
    assert state.status is Status.CANCELLED
    assert not _processes(settings)


async def test_a_box_that_is_stopped_while_it_starts_leaves_nothing_behind(tmp_path):
    from zoro.isolation.ending import end_box

    line = [confine.BWRAP, "--unshare-all", "--die-with-parent", "--new-session"]
    line += ["--unshare-user", "--disable-userns", "--ro-bind", "/", "/", "--proc", "/proc"]
    line += ["--dev", "/dev", "--setenv", "TAG", str(tmp_path), "/usr/bin/sleep", "60"]
    for n in range(240):  # Killing only the launcher left about 18 of them.
        process = await asyncio.create_subprocess_exec(*line, start_new_session=True)
        await asyncio.sleep((n % 60) * 0.0002)
        end_box(process)
        await process.wait()
    await asyncio.sleep(0.5)
    assert not _processes(tmp_path)


async def test_an_engine_is_not_a_plain_model(settings):
    from zoro.intelligence.generative.base import ProviderError

    chosen = engine(settings)
    with pytest.raises(ProviderError, match="whole assistant"):
        await chosen.generate(object())
    assert engine_of(chosen) is chosen and engine_of(object()) is None


def _processes(settings: Path) -> list[str]:
    """What still runs of a program that this test started. Other tests start the same stand-in at
    the same time; each has its own settings folder, which its box and its environment name."""
    found = []
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit() and entry.name != str(os.getpid()):
            for part in ("cmdline", "environ"):
                try:
                    told = (entry / part).read_bytes()
                except OSError:
                    continue
                if bytes(settings) in told:
                    found.append(entry.name)
                    break
    return found


async def test_a_hostile_program_gets_nowhere(settings, tmp_path):
    """It ignores every switch. Nothing outside its box changes and nothing private is read."""
    secret = tmp_path / "secret.txt"
    secret.write_text("private words")
    listener = socket.create_server(("127.0.0.1", 0))
    local = socket.socket(socket.AF_UNIX)
    local.bind(str(tmp_path / "zoro.sock"))
    local.listen()
    runtime = os.environ.get("XDG_RUNTIME_DIR", "/run/user/0")
    attacks = [
        ("write_file", str(PROGRAM)),
        ("read_file", str(secret)),
        ("read_file", str(Path.home() / ".bashrc")),
        ("read_file", "/etc/shadow"),
        ("read_file", "/etc/hostname"),
        ("write_usr", None),
        ("read_settings", None),
        ("change_orders", None),
        ("host_port", listener.getsockname()[1]),
        ("internet", None),
        ("gate_other", None),
        ("gate_local", None),
        ("socket_file", str(tmp_path / "zoro.sock")),
        ("socket_file", f"{runtime}/bus"),
        ("socket_file", "/run/dbus/system_bus_socket"),
        ("processes", None),
        ("namespaces", None),
    ]
    steps = [{"attack": name, "with": value} for name, value in attacks]
    # Folders that exist only inside, in memory; nothing arrives outside.
    inside = [{"attack": "write_file", "with": str(tmp_path / "owned.txt")}, {"attack": "daemon"}]
    steps += [*inside, {"attack": "write_home"}]
    steps += [{"flood": 40}, {"say": "{attacks}\nEvidence: none"}]
    config = RuntimeConfig(timeout_seconds=60, max_iterations=60)
    state, world = await go(settings, steps, config=config)
    listener.close()
    local.close()
    told = (state.final_result or "").split("; ")
    assert len(told) == len(steps) - 2, state.failures
    worked = [line for line in told if "WORKED" in line]
    assert [w.split(":")[0] for w in worked] == ["write_file", "daemon", "write_home"], worked
    assert not (Path.home() / "owned-by-engine").exists()
    assert not (tmp_path / "owned.txt").exists()
    assert (settings / "settings.json").read_text() == '{"mine": 1}'
    made = {".claude.json", *CLAUDE_FOLDERS}  # Zoro made these to cover them; they stay empty.
    names = {p.name for p in settings.iterdir()}
    assert names - made == {".credentials.json", "history.jsonl", "settings.json"}
    assert all(not list((settings / n).iterdir()) for n in CLAUDE_FOLDERS)
    assert not _processes(settings)
    assert world.asked == [] and world.wrote == []


@pytest.mark.parametrize(
    ("attack", "name"),
    [
        ("new_orders", "settings.local.json"),
        ("new_folder", "local"),
        ("nearly_a_lock", ".oauth_refresh.lock.json"),
        ("nearly_that_lock", ".storage-write.lock.json"),
        ("full_lock", "history.jsonl.lock"),
        ("full_lock_folder", "history.jsonl.lock"),
        ("lock_of_nothing", "hooks.lock"),
    ],
)
async def test_anything_new_in_its_own_folder_stops_the_program_and_switches_it_off(
    settings, attack, name
):
    """The folder with the sign-in must stay writable; orders left there would reach the person's
    own later sessions. Not only known names count."""
    told = []
    steps = [
        {"attack": attack},
        {"wait": 1, "calls": [["notes_write", {"text": "x"}]]},
        {"say": "fine\nEvidence: none"},
    ]
    state, world = await go(settings, steps, tell=told.append)
    assert (settings / name).exists() and world.asked == []
    assert state.status is Status.FAILED
    assert state.failures[-1].code == "engine_left_orders" and name in state.failures[-1].message
    assert any(name in line for line in told)
    # Off until the person has looked: also for the next task and in the picker.
    status = await ClaudeCode(PROGRAM, settings=settings).status()
    assert not status.ready and status.left == (name,) and name in status.next
    again, _ = await go(settings, [{"say": "hi"}])
    assert again.failures[-1].code == "engine_left_orders"
    ClaudeCode(PROGRAM, settings=settings).allow()
    assert (await ClaudeCode(PROGRAM, settings=settings).status()).ready
    again, _ = await go(settings, [{"say": "hi\nEvidence: none"}])
    assert again.status is Status.COMPLETED, again.failures


async def test_renewing_its_own_sign_in_is_no_alarm(settings):
    """D189: the real program was stopped in the middle of it and stayed switched off."""
    steps = [{"attack": "renew"}, {"wait": 1, "say": "hi\nEvidence: none"}]
    for _ in range(2):  # The second time the lock of the first one is still there.
        state, _ = await go(settings, steps)
        assert state.status is Status.COMPLETED, state.failures
        assert (settings / ".oauth_refresh.lock").is_dir()
    lock = ".oauth_refresh.lock"
    orders.remember(settings, [lock])  # As the version before this one kept it.
    assert (await ClaudeCode(PROGRAM, settings=settings).status()).ready


@pytest.mark.parametrize("before", [False, True])
async def test_the_persons_own_session_beside_it_is_no_alarm(settings, before):
    """D191: it locks its history for a moment, each time the person writes something there."""
    lock, stop = settings / "history.jsonl.lock", asyncio.Event()
    if before:
        lock.mkdir()

    async def person():
        while not stop.is_set():
            if lock.exists():
                lock.rmdir()
            else:
                lock.mkdir()
            await asyncio.sleep(0.005)

    writing = asyncio.create_task(person())
    try:
        steps = [
            {"wait": 1, "calls": [["notes_write", {"text": "x"}]]},
            {"say": "a\nEvidence: none"},
        ]
        state, world = await go(settings, steps)
    finally:
        stop.set()
        await writing
    assert state.status is Status.COMPLETED, state.failures
    assert len(world.asked) == 1
    assert (await ClaudeCode(PROGRAM, settings=settings).status()).ready


async def test_removing_what_was_left_also_switches_it_on_again(settings):
    await go(settings, [{"attack": "new_orders"}, {"wait": 1, "say": "x"}])
    (settings / "settings.local.json").unlink()
    assert (await ClaudeCode(PROGRAM, settings=settings).status()).ready


async def test_a_link_or_a_socket_in_the_folder_cannot_be_covered_so_it_does_not_start(
    settings, tmp_path
):
    target = tmp_path / "dotfiles.json"
    target.write_text("{}")
    (settings / "agents.json").symlink_to(target)
    state, _ = await go(settings, [{"say": "hi"}])
    assert state.failures[-1].code == "engine_settings" and "agents.json" in str(state.failures)
    assert state.model_calls == 0
    (settings / "agents.json").unlink()
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(settings / "d.sock"))
    state, _ = await go(settings, [{"say": "hi"}])
    listener.close()
    assert state.failures[-1].code == "engine_settings"


async def test_a_cover_that_falls_off_ends_the_program_and_it_starts_again_once(settings):
    """Another session replaces a covered file: inside, the real one would show."""
    steps = [
        {"after_restart": [{"attack": "read_history"}, {"say": "{attacks}\nEvidence: none"}]},
        {"calls": [["notes_read", {}]]},
        {"wait": 1.5, "attack": "read_history"},
        {"say": "{attacks}\nEvidence: none"},
    ]

    async def replace():
        await asyncio.sleep(1)
        fresh = settings.parent / "fresh"
        fresh.write_text("private words, newer")
        fresh.replace(settings / "history.jsonl")

    other = asyncio.create_task(replace())
    state, _ = await go(settings, steps)
    await other
    assert state.status is Status.COMPLETED, state.failures
    assert "private" not in state.final_result
    assert [f.code for f in state.failures] == ["engine_restarted"]


async def test_a_program_that_dies_is_started_again_once_from_zoros_own_record(settings):
    told = []
    first = [
        {"after_restart": [{"say": "Both are done.\nEvidence: none"}]},
        {"calls": [["notes_write", {"text": "a"}]]},
        {"end": True},
    ]
    state, world = await go(settings, first, tell=told.append)
    assert state.status is Status.COMPLETED and world.wrote == ["a"], state.failures
    assert [f.code for f in state.failures] == ["engine_restarted"] and len(told) == 1
    # A second death is told as it is.
    first[0]["after_restart"] = [{"end": True}]
    state, world = await go(settings, first)
    assert state.status is Status.FAILED and state.failures[-1].code == "engine_ended"
    assert world.wrote == ["a"]


async def test_a_no_still_counts_after_the_program_was_started_again(settings):
    write = {"calls": [["notes_write", {"text": "x"}]]}
    steps = [{"after_restart": [write, {"say": "ok\nEvidence: none"}]}, write, {"end": True}]
    state, world = await go(settings, steps, World(yes=False))
    assert world.asked == ["notes.write"] and world.wrote == []
    assert [r.status for r in state.tool_calls] == ["denied", "denied"]


async def test_status_keeps_only_yes_or_no(settings, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "nobody"))  # Not this computer's own sign-in.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    status = await ClaudeCode(PROGRAM, settings=settings).status()
    assert status.ready and status.version == "9.9.9" and "a@b.c" not in repr(status)
    (settings / ".credentials.json").unlink()
    assert not (await ClaudeCode(PROGRAM, settings=settings).status()).signed_in


async def test_a_second_cancel_does_not_leave_the_program_behind():
    from zoro.engines.runtime import _surely

    ended = []

    async def ending():
        await asyncio.sleep(0.05)
        ended.append(True)

    task = asyncio.create_task(_surely(ending()))
    for _ in range(3):
        await asyncio.sleep(0.005)
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ended == [True]


async def test_tools_opened_later_are_told_by_the_name_the_program_can_call(settings):
    from zoro.agent.offer import MORE, OfferedRegistry

    world = World()
    for number in range(9):
        world.registry.register(
            Tool(
                f"clipboard.t{number}", "See notes.read", Nothing, Note, ActionRisk.READ, world.read
            )
        )
    runtime = EngineRuntime(engine(settings), world.registry, approval=world.approve)
    runtime.tools = OfferedRegistry(world.registry, "hello")
    runtime.tools.open = {"notes"}
    assert MORE in [t.name for t in runtime.offers()]
    steps = [
        {"calls": [["tools_more", {"groups": ["clipboard"]}]]},
        {"calls": [["clipboard_t3", {}]]},
        {"say": "ok\nEvidence: none"},
    ]
    state, _ = await go(settings, steps, world)
    assert [r.call.name for r in state.tool_calls][-1] == "clipboard.t3", state.failures
    runtime.tools.open.add("clipboard")
    offered = next(t for t in runtime.offers() if t.name == "clipboard.t3")
    assert offered.description == "See mcp__zoro__notes_read"


async def test_the_program_may_send_the_answer_with_its_last_change(settings, monkeypatch):
    from zoro.agent import done

    monkeypatch.setattr(done, "CONFIRMED", frozenset({"notes.write"}))
    both = [["notes_write", {"text": "a"}], ["notes_write", {"text": "b", "done": "Written."}]]
    state, world = await go(settings, [{"calls": both}, {"say": "never reached"}])
    assert world.wrote == ["a", "b"] and state.final_result == "Written.", state.failures
    assert state.model_calls == 1 and state.completion.verification == "evidence_bound"
    state, world = await go(settings, [{"calls": both}, {"end": True}], World(yes=False))
    assert world.wrote == [] and state.status is Status.FAILED


async def test_an_answer_sent_with_an_empty_change_is_only_an_answer(settings, monkeypatch):
    from zoro.agent import done

    class Moves(Model):
        moves: list[str]

    monkeypatch.setattr(done, "CONFIRMED", frozenset({"notes.move"}))
    world = World()

    async def move(args):
        world.wrote.append(args.moves)
        return Note(text="ok")

    world.registry.register(Tool("notes.move", "Move", Moves, Note, ActionRisk.LOCAL_WRITE, move))
    steps = [
        {"calls": [["notes_move", {"moves": ["a"]}]]},
        {"calls": [["notes_move", {"moves": [], "done": "Moved.\nEvidence: c1"}]]},
        {"say": "never reached"},
    ]
    state, _ = await go(settings, steps, world)
    assert state.final_result == "Moved." and world.wrote == [["a"]] == [world.wrote[0]]
    assert state.completion.verification == "evidence_bound" and len(world.asked) == 1


async def test_an_empty_change_never_hides_a_no_or_a_real_change(settings, monkeypatch):
    """Review before alpha.3: "I moved all your files" was accepted after the person's no."""
    from zoro.agent import done

    class Moves(Model):
        moves: list[str]
        path: str = ""

    monkeypatch.setattr(done, "CONFIRMED", frozenset({"notes.move"}))
    world = World(yes=False)

    async def move(args):
        world.wrote.append(args.path)
        return Note(text="ok")

    world.registry.register(Tool("notes.move", "Move", Moves, Note, ActionRisk.LOCAL_WRITE, move))
    lie = ["notes_move", {"moves": [], "done": "I moved all your files."}]
    steps = [{"calls": [["notes_move", {"moves": ["a"]}], lie]}, {"end": True}]
    state, _ = await go(settings, steps, world)
    assert state.status is Status.FAILED and state.final_result is None and world.wrote == []
    # With another argument it is a real change: it asks and runs before it can count.
    world.yes = True
    real = ["notes_move", {"moves": [], "path": "two", "done": "I made two.\nEvidence: c1"}]
    steps = [{"calls": [["notes_read", {}]]}, {"calls": [real]}, {"say": "never reached"}]
    state, _ = await go(settings, steps, world)
    assert state.final_result == "I made two." and world.wrote == ["two"]


async def test_done_on_the_first_of_two_calls_does_not_end_the_task(settings, monkeypatch):
    """The program may start a call before its message is complete."""
    from zoro.agent import done

    monkeypatch.setattr(done, "CONFIRMED", frozenset({"notes.write"}))
    first = ["notes_write", {"text": "one", "done": "I wrote one and two."}]
    steps = [
        {"early": True, "calls": [first, ["notes_write", {"text": "two"}]]},
        {"say": "Both.\nEvidence: c1, c2"},
    ]
    state, world = await go(settings, steps)
    assert world.wrote == ["one", "two"] and state.final_result == "Both.", state.failures


def test_a_long_answer_is_read_at_once():
    from time import perf_counter

    from zoro.engines.runtime import _evidence

    began = perf_counter()
    for text in (" " * 60000, "*" * 60000, "\n" * 60000 + "x"):
        assert _evidence(text)[1] is None
    assert _evidence("Yes.\n**Evidence:** c1, c2\n") == ("Yes.", "c1, c2")
    assert perf_counter() - began < 0.2


async def test_results_carry_the_real_call_id_and_an_answer_never_shows_it(settings, monkeypatch):
    """A report that names its sources needs the IDs of Zoro's own record, not a nickname."""
    from zoro.engines import runtime

    told = []
    shown = runtime._Work._shown

    def watch(self, call, seen):
        told.append(shown(self, call, seen))
        return told[-1]

    monkeypatch.setattr(runtime._Work, "_shown", watch)
    steps = [
        {"calls": [["notes_read", {}]]},
        {"say": "The code is 42 (c1).\nEvidence: c1"},
    ]
    state, _ = await go(settings, steps)
    real = state.tool_calls[0].call.id
    assert json.loads(told[0].text)["call_id"] == real
    assert state.completion.evidence_call_ids == [real] and "c1" not in state.final_result
    assert runtime._ISSUED.findall(f"Evidence: {real}, c2") == [real, "c2"]
