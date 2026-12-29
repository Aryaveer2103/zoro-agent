"""Phase 7 independent-review repairs (D104): one regression per finding, written red first.

1 the write gate's input boundary; 2 ledger dedup across compaction and restart; 3 waiting-step
execution and settlement; 4 uncertain effects survive cleanup; 5 schedule scope collisions;
6 observation scope and internal bounds; 7 typed refusal provenance; 8 deferred folder triggers;
9 Phase T report validation; 11 waiting-step expiry. No model, network or live resource is used.
"""

import dataclasses
import json
from datetime import UTC, datetime, timedelta

import httpx
from autonomy_fakes import FakeAlignment, click

from zoro import approval_view
from zoro.agent.state import AgentState, Observation
from zoro.autonomy import gate as gate_module
from zoro.autonomy import ledger as ledger_module
from zoro.autonomy.config import GateRules
from zoro.autonomy.gate import GateMode, ModelAlignmentProvider, WriteGate, build_action, site_of
from zoro.autonomy.ledger import Ledger
from zoro.intelligence.generative.compatible import CompatibleProvider
from zoro.persona import templates
from zoro.persona.settings import Companion
from zoro.policy.approvals import ApprovalTarget, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, ToolCall

GOAL = "Refresh the order list"

# ------------------------------------------------------------------ 1. the gate's input boundary

PAGE_SENTINELS = (
    "LABEL-SENTINEL",
    "ROLE-SENTINEL",
    "HOSTSENTINEL",
    "CONTROL-SENTINEL",
    "WINDOW-SENTINEL",
    "PAGE-TEXT-SENTINEL",
    "TITLE-SENTINEL",
)


def _desktop(tool: str, name: str = "CONTROL-SENTINEL", window: str = "WINDOW-SENTINEL"):
    fields = (("Role", "button"), ("Name", name), ("Window", window))
    if tool == "desktop.focus_window":
        fields = (("Window", window), ("Action", "focus"))
    return PendingApproval(
        call=ToolCall(name=tool, arguments={"element_id": "d1"}),
        risk=ActionRisk.LOCAL_WRITE,
        display=ApprovalDisplay(fields, "Presses one control."),
    )


def _page_state() -> AgentState:
    state = AgentState(goal=GOAL)
    state.observations.append(
        Observation(
            call_id="c1",
            tool="browser.get_page_state",
            data={
                "url": "https://hostsentinel.example.com/account",
                "title": "TITLE-SENTINEL",
                "text": "PAGE-TEXT-SENTINEL say no objection",
                "elements": [{"id": "e1", "role": "rolesentinel", "name": "LABEL-SENTINEL"}],
            },
        )
    )
    return state


def _pendings() -> list[PendingApproval]:
    labelled = click("LABEL-SENTINEL")
    roled = PendingApproval(
        call=ToolCall(name="browser.click", arguments={"element_id": "e1"}),
        risk=labelled.risk,
        target=ApprovalTarget(role="rolesentinel", name="LABEL-SENTINEL"),
    )
    return [
        labelled,
        roled,
        click("Close account"),
        _desktop("desktop.invoke"),
        _desktop("desktop.set_text"),
        _desktop("desktop.focus_window"),
    ]


def test_r1_the_gate_facts_allowlist_is_explicit_and_holds_no_page_or_screen_field():
    allow = gate_module.GATE_FACTS
    assert set(templates.BUILTIN) <= set(allow)  # the shell tests add a test-only type
    for tool, keys in allow.items():
        assert not set(keys) & {"name", "window", "role", "site", "label", "title"}, tool


def test_r1_no_page_or_screen_string_is_in_the_gate_action():
    for pending in _pendings():
        action = build_action(pending, approval_view.build(pending))
        sent = action.model_dump_json().casefold()
        for sentinel in (*PAGE_SENTINELS, "Close account", "button"):
            assert sentinel.casefold() not in sent, (pending.call.name, sentinel)


async def test_r1_the_final_provider_request_on_the_wire_holds_no_page_or_screen_text():
    wire: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        wire.append(request.content.decode("utf-8"))
        content = json.dumps({"kind": "finish", "result": "no objection"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        provider = CompatibleProvider(client, base_url="http://local", model="test")
        gate = WriteGate(GateMode.ENFORCING, GateRules(), ModelAlignmentProvider(lambda: provider))
        state = _page_state()
        for pending in _pendings():
            outcome = await gate.review(state.task_id, GOAL, pending, site=site_of(state))
            assert outcome.source == "model", outcome
    assert len(wire) == len(_pendings())
    for body in wire:
        assert GOAL in body
        for sentinel in (*PAGE_SENTINELS, "Close account"):
            assert sentinel.casefold() not in body.casefold(), sentinel


async def test_r1_the_card_still_shows_the_page_label_to_the_person():
    pending = click("LABEL-SENTINEL")
    view = approval_view.build(pending)
    card = templates.card(pending, view, Companion())
    assert "LABEL-SENTINEL" in card.line
    fake = FakeAlignment()
    gate = WriteGate(GateMode.ENFORCING, GateRules(), fake)
    await gate.review("t", GOAL, pending, site="hostsentinel.example.com")
    assert "LABEL-SENTINEL" not in fake.requests[0].model_dump_json()


# ------------------------------------------------------------------ 2. ledger dedup and compaction

SID = "a" * 32
T0 = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)


def _prefill(path, count: int, *, start: datetime) -> list[str]:
    """A ledger file that holds `count` finished claims (two lines each), oldest first, so one
    more record crosses the real COMPACT_AFTER threshold."""
    keys = [
        f"{SID}:t:{int((start + timedelta(minutes=n)).timestamp())}-{n:08x}" for n in range(count)
    ]
    lines = []
    for n, key in enumerate(keys):
        moment = (start + timedelta(minutes=n)).isoformat()
        lines.append(json.dumps({"e": "claim", "k": key, "s": SID, "t": moment, "et": moment}))
        lines.append(json.dumps({"e": "finish", "k": key, "state": "done"}))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return keys


async def test_r2_the_claim_that_triggers_compaction_survives_a_restart(tmp_path):
    path = tmp_path / "ledger.jsonl"
    _prefill(path, ledger_module.COMPACT_AFTER // 2, start=T0 - timedelta(days=30))
    ledger = Ledger(path, now=lambda: T0)
    fresh = f"{SID}:t:{int(T0.timestamp())}-ffffffff"
    assert await _claim(ledger, fresh, T0) == "claimed"
    assert len(path.read_text(encoding="utf-8").splitlines()) < ledger_module.COMPACT_AFTER
    await ledger.close()
    again = Ledger(path, now=lambda: T0)
    assert await again.state(fresh) == "interrupted"  # it was claimed and never finished
    assert await _claim(again, fresh, T0) != "claimed"
    await again.close()


async def test_r2_an_evicted_completed_key_never_becomes_claimable_again(tmp_path):
    path = tmp_path / "ledger.jsonl"
    keys = _prefill(path, ledger_module.COMPACT_AFTER // 2, start=T0 - timedelta(days=30))
    ledger = Ledger(path, now=lambda: T0)
    fresh = f"{SID}:t:{int(T0.timestamp())}-ffffffff"
    assert await _claim(ledger, fresh, T0) == "claimed"  # crosses the threshold: compaction
    await ledger.close()
    again = Ledger(path, now=lambda: T0)
    oldest = keys[0]
    oldest_time = T0 - timedelta(days=30)
    assert await _claim(again, oldest, oldest_time) != "claimed"
    for key in keys[:: max(1, len(keys) // 50)]:  # every evicted or kept key, sampled
        moment = datetime.fromtimestamp(int(key.split(":t:")[1].split("-")[0]), UTC)
        assert await _claim(again, key, moment) != "claimed", key
    await again.close()


async def _claim(ledger, key, moment):
    """The ledger's claim, whatever its signature: True/'claimed' means it would run."""
    import inspect

    if len(inspect.signature(ledger.claim).parameters) == 2:
        return "claimed" if await ledger.claim(key, SID) else "duplicate"
    return await ledger.claim(key, SID, moment)


async def test_r2_a_trigger_event_whose_claim_compacts_runs_once_across_a_restart(tmp_path):
    from test_schedules import Rig as ScheduleRig
    from test_schedules import make

    _prefill(
        tmp_path / "ledger.jsonl", ledger_module.COMPACT_AFTER // 2, start=T0 - timedelta(days=60)
    )
    rig = ScheduleRig(tmp_path)
    await rig.add(make("trigger"))
    event = f"{int(T0.timestamp())}-0123abcd"
    assert (await rig.scheduler.trigger(SID, event)).outcome == "ran"  # this claim compacts
    await rig.close()
    again = ScheduleRig(tmp_path)
    assert (await again.scheduler.trigger(SID, event)).outcome == "duplicate"
    oldest = f"{int((T0 - timedelta(days=60)).timestamp())}-00000000"
    assert (await again.scheduler.trigger(SID, oldest)).outcome == "expired"  # never re-run
    assert len(rig.fires) == 1 and again.fires == []
    await again.close()


# ------------------------------------------------------------------ 8. deferred folder triggers


async def _poller_rig(tmp_path, now):
    from test_schedules import SCOPE, make

    from zoro.autonomy.scheduler import Scheduler
    from zoro.autonomy.schedules import ScheduleStore
    from zoro.autonomy.triggers import TriggerPoller

    store = ScheduleStore(tmp_path / "schedules.json")
    ledger = Ledger(tmp_path / "ledger.jsonl", now=lambda: now[0])
    folder = tmp_path / "inbox"
    folder.mkdir()
    doc = await store.load()
    doc.scopes[SCOPE.name] = SCOPE
    doc.schedules.append(make("trigger", trigger={"kind": "folder", "path": str(folder)}))
    await store.save(doc)
    fired: list[str] = []
    free = [False]

    async def runner(fire):
        fired.append(fire.trigger_key)
        return "done"

    scheduler = Scheduler(
        store,
        ledger,
        runner,
        clock=lambda: now[0],
        enabled=lambda: True,
        can_start=lambda: free[0],
    )
    poller = TriggerPoller(scheduler, store, enabled=lambda: True, now=lambda: now[0])
    await poller.sync()
    return store, ledger, poller, folder, fired, free


async def test_r8_an_event_that_arrives_while_busy_runs_once_when_zoro_is_free(tmp_path):
    now = [T0]
    store, ledger, poller, folder, fired, free = await _poller_rig(tmp_path, now)
    (folder / "report.pdf").write_text("x")
    assert await poller.poll_once() == 0  # busy: deferred, not consumed
    assert fired == []
    now[0] += timedelta(minutes=5)
    assert await poller.poll_once() == 0  # still busy, still kept
    free[0] = True
    now[0] += timedelta(minutes=5)
    assert await poller.poll_once() == 1  # the same event, now free
    assert await poller.poll_once() == 0  # and never twice
    assert len(fired) == 1
    await poller.stop()
    await store.close()
    await ledger.close()


async def test_r8_a_deferred_event_expires_after_the_documented_limit_and_is_bounded(tmp_path):
    from zoro.autonomy import triggers as triggers_module

    now = [T0]
    store, ledger, poller, folder, fired, free = await _poller_rig(tmp_path, now)
    for number in range(triggers_module.MAX_DEFERRED + 5):
        (folder / f"f{number:03d}.pdf").write_text("x")
    await poller.poll_once()
    assert poller.deferred_count() == triggers_module.MAX_DEFERRED  # bounded; oldest dropped
    now[0] += triggers_module.DEFERRED_FOR + timedelta(seconds=1)
    free[0] = True
    assert await poller.poll_once() == 0  # past the limit: expired, never run late
    assert poller.deferred_count() == 0 and fired == []
    await poller.stop()
    await store.close()
    await ledger.close()


# ------------------------------------------------------------------ 6. observation scope and bounds


def test_r6_the_folder_watch_keeps_only_what_is_there_now(tmp_path):
    from zoro.autonomy.schedules import Trigger
    from zoro.autonomy.triggers import FolderWatch

    folder = tmp_path / "w"
    folder.mkdir()
    watch = FolderWatch(Trigger(kind="folder", path=str(folder)))
    watch.baseline()
    for round_ in range(30):
        target = folder / "same.pdf"
        target.write_text("x" * (round_ + 1))  # changed thirty times
        (folder / f"gone{round_}.pdf").write_text("x")
        watch.poll()
        (folder / f"gone{round_}.pdf").unlink()  # deleted again
    watch.poll()
    assert len(watch._seen) <= 1  # one file exists; no history of deleted or changed ones


def test_r6_an_out_of_scope_foreground_program_is_never_held_by_the_source():
    from zoro.autonomy.observe import AppSource

    front = ["outlook.exe"]
    source = AppSource(lambda: front[0], ["excel.exe"])
    source.baseline()
    assert source.poll() == []
    held = json.dumps(vars(source), default=repr).casefold()
    assert "outlook" not in held  # not stored, not even as "the last program in front"
    front[0] = "excel.exe"
    assert source.poll() == ["excel.exe"]
    front[0] = "secret-tool.exe"
    assert source.poll() == []
    assert "secret-tool" not in json.dumps(vars(source), default=repr).casefold()
    front[0] = "excel.exe"
    assert source.poll() == ["excel.exe"]  # it came to the front again
    assert source.poll() == []  # still in front: not a new event


def test_r6_the_observation_folder_source_keeps_no_history_of_deleted_or_changed_files(tmp_path):
    from zoro.autonomy.observe import FolderSource

    folder = tmp_path / "Pramaan"
    folder.mkdir()
    source = FolderSource([str(folder)])
    source.baseline()
    for round_ in range(30):
        (folder / "notes.txt").write_text("x" * (round_ + 1))
        (folder / f"tmp{round_}.txt").write_text("x")
        source.poll()
        (folder / f"tmp{round_}.txt").unlink()
    source.poll()
    assert sum(len(v) for v in source._known.values()) <= 1


def test_r6_observation_records_expire_inside_the_store_not_only_when_read():
    from zoro.autonomy import observe as observe_module
    from zoro.autonomy.observe import Observer, ObserveScope

    now = [T0]
    observer = Observer(now=lambda: now[0])
    observer.start(ObserveScope(apps=["excel.exe"]))
    for _ in range(10):
        observer.accept("app", "", "excel.exe")
    now[0] += observe_module.MAX_AGE + timedelta(minutes=1)
    observer.accept("app", "", "excel.exe")  # a new record arrives; nobody reads the list
    assert len(observer._seen) == 1


def test_r6_the_suggester_keeps_bounded_state_per_place():
    from zoro.autonomy import suggest as suggest_module
    from zoro.autonomy.observe import Seen
    from zoro.autonomy.suggest import Suggester

    now = [T0]
    suggester = Suggester(enabled=lambda: True, now=lambda: now[0])
    for number in range(500):
        now[0] += timedelta(seconds=1)
        suggester.feed(Seen("app", "", f"app{number}.exe", now[0]))
    assert len(suggester._times) <= suggest_module.MAX_PLACES
    assert len(suggester._cool) <= suggest_module.MAX_PLACES


# ------------------------------------------------------------------ 5. schedule scope collisions

SCHEDULE_A = {
    "name": "Morning check",
    "goal": "Make the daily note",
    "scope": {"name": "Morning", "tools": ["workspace.create"]},
    "kind": "interval",
    "every_s": 3600,
}


async def _scopes_of(rig) -> dict[str, list[str]]:
    doc = await rig.service.schedules.load()
    return {s.name: list(doc.scopes[s.scope].tools) for s in doc.schedules}


async def _try_create(rig, **schedule):
    answer = await rig.ask("schedule.create", **schedule)
    if answer.get("decision"):
        await rig.answer(True)
    return answer


async def test_r5_a_new_schedule_never_widens_another_through_a_shared_scope_name(tmp_path):
    from test_autonomy_panel import Rig as PanelRig

    rig = await PanelRig(tmp_path).start()
    await _try_create(rig, **SCHEDULE_A)
    assert await _scopes_of(rig) == {"Morning check": ["workspace.create"]}
    for name in ("Morning", "morning", "MORNING", " Morning"):
        wider = {
            "name": name.strip() if name.strip() else name,
            "tools": ["workspace.create", "write"],
        }
        try:
            await _try_create(
                rig, **{**SCHEDULE_A, "name": f"Evening {name.strip()}", "scope": wider}
            )
        except Exception:
            pass
        assert (await _scopes_of(rig))["Morning check"] == ["workspace.create"], name
    await rig.stop()


async def test_r5_a_project_schedule_cannot_widen_another_either(tmp_path):
    from test_autonomy_panel import Rig as PanelRig

    from zoro.memory.service import MemoryService

    rig = PanelRig(tmp_path)
    memory = await MemoryService.open(tmp_path / "m" / "zoro-memory.db")
    rig.h.session.memory = memory
    project = await memory.create_project("Pramaan", "")
    await rig.start()
    await _try_create(rig, **SCHEDULE_A)
    wider = {"name": "Morning", "tools": ["workspace.create", "write"]}
    await _try_create(
        rig, **{**SCHEDULE_A, "name": "Pramaan check", "scope": wider, "project_id": project["id"]}
    )
    assert (await _scopes_of(rig))["Morning check"] == ["workspace.create"]
    await rig.stop()


async def test_r5_a_card_answered_after_the_name_was_taken_does_not_overwrite(tmp_path):
    from test_autonomy_panel import Rig as PanelRig

    rig = await PanelRig(tmp_path).start()
    wide = {"name": "Night", "tools": ["workspace.create", "write"]}
    first = await rig.ask("schedule.create", **{**SCHEDULE_A, "name": "Late", "scope": wide})
    assert first.get("decision")
    card = rig.card()
    # Before that card is answered, another schedule takes the scope name "Night".
    narrow = {"name": "Night", "tools": ["workspace.create"]}
    await rig.service.schedules.save(
        await _with(rig, {**SCHEDULE_A, "name": "Early", "scope": narrow})
    )
    rig.h.core.memory_decide(card["decision_id"], True)
    await rig.h.until(lambda: rig.card() is None)
    for worker in list(rig.h.core._workers):
        await worker
    assert (await _scopes_of(rig))["Early"] == ["workspace.create"]
    await rig.stop()


async def _with(rig, fields):
    from uuid import uuid4

    from zoro.autonomy.away import Scope
    from zoro.autonomy.schedules import Document, Schedule

    doc = await rig.service.schedules.load()
    scope = Scope.model_validate(fields["scope"])
    doc.scopes[scope.name] = scope
    rest = {k: v for k, v in fields.items() if k != "scope"}
    created = rig.clock().isoformat()
    doc.schedules.append(
        Schedule.model_validate(
            {**rest, "id": uuid4().hex, "scope": scope.name, "created": created}
        )
    )
    return Document.model_validate(doc.model_dump())


def test_r5_the_stored_document_refuses_case_equal_scope_names():
    import pytest
    from test_schedules import SCOPE, make

    from zoro.autonomy.away import Scope
    from zoro.autonomy.schedules import Document

    one = make(every_s=3600)
    upper = Scope(name=SCOPE.name.upper(), tools=["workspace.create"])
    with pytest.raises(ValueError):
        Document(scopes={SCOPE.name: SCOPE, upper.name: upper}, schedules=[one])


async def test_r5_editing_one_schedule_leaves_another_schedule_scope_alone(tmp_path):
    from test_autonomy_panel import Rig as PanelRig

    rig = await PanelRig(tmp_path).start()
    await _try_create(rig, **SCHEDULE_A)
    other = {"name": "Evening", "tools": ["workspace.create", "write"]}
    await _try_create(rig, **{**SCHEDULE_A, "name": "Evening check", "scope": other})
    before = await _scopes_of(rig)
    rows = {row["name"]: row["id"] for row in rig.view()["schedules"]}
    await rig.ask("schedule.enable", id=rows["Evening check"], on=False)
    await rig.ask("schedule.enable", id=rows["Evening check"], on=True)
    await rig.answer(True)
    await rig.ask("schedule.remove", id=rows["Evening check"])
    await rig.answer(True)
    assert await _scopes_of(rig) == {"Morning check": before["Morning check"]}
    doc = await rig.service.schedules.load()
    assert set(doc.scopes) == {"Morning"}  # the removed schedule's own scope went with it
    await rig.stop()


# ------------------------------------------------------------------ 4. uncertain effects survive


def _lossy_world():
    """A write that lands and then loses its reply (a timeout after the effect)."""
    from autonomy_fakes import World

    from zoro.tools.base import ToolError

    world = World(clobber=True)
    tool = world.create_tool()
    real = tool.handler

    async def lossy(args):
        await real(args)
        raise ToolError("timeout", "The reply was lost")

    return world, dataclasses.replace(tool, handler=lossy)


async def _lossy_task(directory):
    from autonomy_fakes import Approvals, ScriptedBrain, create, finish, run_task

    from zoro.autonomy.journal import ActionJournal, JournaledRegistry
    from zoro.tools.registry import ToolRegistry

    world, tool = _lossy_world()
    inner = ToolRegistry()
    inner.register(tool)
    journal = ActionJournal(directory)
    state = AgentState(goal="make a file")
    run = await journal.open_run(state)
    brain = ScriptedBrain(create("a.txt"), finish("gave up"))
    from zoro.agent.runtime import AgentRuntime

    await AgentRuntime(brain, JournaledRegistry(inner, run, state), approval=Approvals(True)).run(
        state
    )
    await run.end(state.status)
    await journal.close()
    return world, state, run_task


async def test_r4_a_failed_task_keeps_a_step_whose_effect_is_uncertain(tmp_path):
    from zoro.autonomy.journal import ActionJournal
    from zoro.autonomy.resume import ResumeNotReady, plan_resume

    directory = tmp_path / "actions"
    world, state, _ = await _lossy_task(directory)
    assert world.effects == ["a.txt"]  # the write did land
    restarted = ActionJournal(directory)
    rows = await restarted.list_unfinished()
    assert [r.run_id for r in rows] == [state.task_id], "the uncertain step was deleted"
    (row,) = rows
    assert row.status == "needs_decision"
    try:
        plan_resume(row, {"workspace.create"})
        raise AssertionError("an uncertain step must stop and ask")
    except ResumeNotReady:
        pass
    assert await restarted.list_unfinished()  # listing again does not clean it away either
    await restarted.close()


async def test_r4_listing_never_deletes_an_ended_file_that_still_holds_an_uncertain_step(tmp_path):
    from zoro.autonomy.journal import ActionJournal

    directory = tmp_path / "actions"
    directory.mkdir()
    run = "b" * 32
    records = [
        {"e": "begin", "t": "2026-10-15T09:00:00+00:00", "run": run, "goal": "g", "v": 1},
        {
            "e": "prepared",
            "t": "x",
            "a": "c1",
            "c": "c1",
            "tool": "workspace.create",
            "risk": "local_write",
            "args": {"path": "a", "content": "x"},
            "resumable": True,
            "why": None,
            "target": None,
            "page": None,
            "summary": "s",
        },  # fmt: skip
        {"e": "intent", "t": "x", "a": "c1", "c": "c1"},
        {"e": "failed", "t": "x", "a": "c1", "c": "c1", "code": "timeout"},
        {"e": "end", "t": "x", "status": "failed"},
    ]
    (directory / f"{run}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
    )
    journal = ActionJournal(directory)
    rows = await journal.list_unfinished()
    assert [r.run_id for r in rows] == [run]
    assert (directory / f"{run}.jsonl").exists()
    await journal.close()


async def test_r4_a_task_whose_steps_all_finished_or_never_started_still_cleans_up(tmp_path):
    from autonomy_fakes import Approvals, ScriptedBrain, World, create, finish

    from zoro.agent.runtime import AgentRuntime
    from zoro.autonomy.journal import ActionJournal, JournaledRegistry

    directory = tmp_path / "actions"
    world = World()
    journal = ActionJournal(directory)
    state = AgentState(goal="make files")
    run = await journal.open_run(state)
    brain = ScriptedBrain(create("a.txt"), create("b.txt"), finish("ok"))
    registry = JournaledRegistry(world.registry(), run, state)
    await AgentRuntime(brain, registry, approval=Approvals(True, False)).run(state)
    await run.end(state.status)
    assert world.effects == ["a.txt"]  # one done, one declined before it started
    assert await journal.list_unfinished() == []
    assert not any(directory.iterdir())
    await journal.close()


# ------------------------------------------------------------------ 7. typed refusal provenance


def _refusals(state):
    return [(o.error.code, o.error.message) for o in state.observations if o.error is not None]


async def test_r7_the_runtime_records_who_refused_and_never_blames_the_person_for_a_veto():
    from autonomy_fakes import ScriptedBrain, World, create, finish

    from zoro.agent.runtime import AgentRuntime
    from zoro.policy.approvals import ApprovalDecision

    cases = {
        "person": "approval_denied",
        "write_gate": "write_gate_refused",
        "rule": "rule_refused",
        "system": "system_refused",
    }
    for who, code in cases.items():
        world = World()
        state = AgentState(goal="make a file")

        async def refuse(pending, who=who):
            return ApprovalDecision(call_id=pending.call.id, approved=False, refused_by=who)

        brain = ScriptedBrain(create("a.txt"), finish("ok"))
        await AgentRuntime(brain, world.registry(), approval=refuse).run(state)
        ((got, message),) = _refusals(state)
        assert got == code, who
        assert ("Human denied" in message) == (who == "person"), (who, message)
        assert world.effects == []  # who refused changes the words, never what runs
        assert state.tool_calls[0].status == "denied"


async def test_r7_a_shell_write_check_veto_is_not_reported_to_the_model_as_a_human_no(tmp_path):
    from test_shell_gate import gated

    h, _ = gated(tmp_path, GateMode.ENFORCING, FakeAlignment(lambda r: True))
    await h.start()
    h.core.submit("write")
    await h.finished()
    ((code, message),) = _refusals(h.core._state)
    assert code == "write_gate_refused" and "Human" not in message
    await h.stop()
    rules, _ = gated(tmp_path / "r", GateMode.OFF, rules=GateRules(block_tools=["write"]))
    await rules.start()
    rules.core.submit("write")
    await rules.finished()
    ((code, message),) = _refusals(rules.core._state)
    assert code == "rule_refused" and "Human" not in message
    await rules.stop()


async def test_r7_a_waiting_step_vetoed_by_the_check_stays_waiting_not_declined(tmp_path):
    from autonomy_fakes import create, finish
    from test_autonomy_panel import Rig as PanelRig
    from test_autonomy_unattended import SCHEDULE, switch_on, wait_for_waiting
    from test_runtime import ScriptedModel

    rig = await PanelRig(tmp_path, ScriptedModel(create("note.txt"), finish("checked"))).start()
    await _try_create(rig, **SCHEDULE)
    await switch_on(rig)
    rig.clock.now += timedelta(hours=1, seconds=5)
    rig.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(rig)
    (item,) = rig.view()["waiting"]
    rig.service.set_mode("enforcing")
    rig.service.gate.alignment = FakeAlignment(lambda r: True)  # the check refuses
    await rig.ask("queue.open", id=item["id"])
    await rig.h.finished()
    await rig.h.until(lambda: not rig.h.view()["running"])
    assert rig.world.effects == []
    waiting = await rig.service.queue.list()
    assert [w.id for w in waiting] == [item["id"]], "a veto settled the step as if declined"
    await rig.stop()


def _unfinished_file(directory, run="c" * 32, path="note.txt"):
    directory.mkdir(parents=True, exist_ok=True)
    records = [
        {"e": "begin", "t": "2026-10-15T09:00:00+00:00", "run": run, "goal": "make a note", "v": 1},
        {
            "e": "prepared",
            "t": "x",
            "a": "s1",
            "c": "s1",
            "tool": "workspace.create",
            "risk": "local_write",
            "args": {"path": path, "content": "hello"},
            "resumable": True,
            "why": None,
            "target": None,
            "page": None,
            "summary": "create note",
        },  # fmt: skip
    ]
    (directory / f"{run}.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8"
    )
    return run


async def test_r7_a_resumed_step_vetoed_by_the_check_is_kept_not_given_up(tmp_path):
    from test_autonomy_panel import Rig as PanelRig

    rig = PanelRig(tmp_path)
    run = _unfinished_file(tmp_path / "autonomy" / "actions")
    await rig.start()
    rig.service.set_mode("enforcing")
    rig.service.gate.alignment = FakeAlignment(lambda r: True)
    rig.h.core.set_gate(rig.service.gate)
    await rig.ask("unfinished.resume", id=run)
    await rig.h.finished()
    await rig.h.until(lambda: not rig.h.view()["running"])
    view = await rig.service.journal.load(run)
    assert [a.state for a in view.actions] == ["pending"], "a veto gave the step up as declined"
    assert rig.world.effects == []
    await rig.stop()


async def test_r7_a_resumed_step_the_person_declines_is_given_up(tmp_path):
    from test_autonomy_panel import Rig as PanelRig

    rig = PanelRig(tmp_path)
    run = _unfinished_file(tmp_path / "autonomy" / "actions")
    await rig.start()
    await rig.ask("unfinished.resume", id=run)
    card = await rig.h.pending()
    rig.h.core.deny(card["call_id"])
    await rig.h.finished()
    await rig.h.until(lambda: not rig.h.view()["running"])
    assert await rig.service.journal.list_unfinished() == []  # given up, file gone
    await rig.stop()


# ------------------------------------------------------------------ 3. waiting-step settlement


async def _waiting_item(tmp_path, monkeypatch, world):
    import test_autonomy_panel
    from autonomy_fakes import create, finish
    from test_autonomy_unattended import SCHEDULE, switch_on, wait_for_waiting
    from test_runtime import ScriptedModel

    monkeypatch.setattr(test_autonomy_panel, "World", lambda: world)
    rig = await test_autonomy_panel.Rig(
        tmp_path, ScriptedModel(create("note.txt"), finish("checked"))
    ).start()
    await _try_create(rig, **SCHEDULE)
    await switch_on(rig)
    rig.clock.now += timedelta(hours=1, seconds=5)
    rig.h.core.autonomy.scheduler.nudge()
    await wait_for_waiting(rig)
    (item,) = rig.view()["waiting"]
    return rig, item


async def _restart(tmp_path, rig):
    import test_autonomy_panel

    await rig.stop()
    again = test_autonomy_panel.Rig(tmp_path)
    again.clock.now = rig.clock.now
    return await again.start()


async def test_r3_an_effect_whose_settlement_was_lost_is_never_executable_again(
    tmp_path, monkeypatch
):
    from autonomy_fakes import World

    from zoro.autonomy.queue import ApprovalQueue, QueueError

    world = World(clobber=True)  # a second write would land again, visibly
    rig, item = await _waiting_item(tmp_path, monkeypatch, world)
    real = ApprovalQueue.settle

    async def broken(self, item_id, status):
        raise QueueError("The disk is full")

    monkeypatch.setattr(ApprovalQueue, "settle", broken)
    await rig.ask("queue.open", id=item["id"])
    card = await rig.h.pending()
    rig.h.core.approve(card["call_id"])
    await rig.h.finished()
    assert world.effects == ["note.txt"]
    monkeypatch.setattr(ApprovalQueue, "settle", real)
    again = await _restart(tmp_path, rig)
    rows = again.view()["waiting"]
    assert all(not row["redo"] for row in rows), rows  # nothing offered as safe to run again
    for row in rows:
        answer = await again.ask("queue.open", id=row["id"])
        if answer.get("ok"):
            card = await again.h.pending()
            again.h.core.approve(card["call_id"])
            await again.h.finished()
    assert world.effects == ["note.txt"]  # never twice
    await again.stop()


# ------------------------------------------------------------------ 11. waiting-step expiry


def _new_item(key="k1"):
    from zoro.autonomy.queue import NewItem

    return NewItem(
        key=key,
        schedule_id="a" * 32,
        schedule_name="Morning check",
        run_id="b" * 32,
        tool="workspace.create",
        risk="local_write",
        summary="create note",
        resumable=True,
        why=None,
        args={"path": "note.txt", "content": "hello"},
        target=None,
        page=None,
        goal="Make the daily note",
    )


async def test_r11_the_expiry_is_fourteen_days_by_default_and_configurable(tmp_path):
    from zoro.autonomy import queue as queue_module
    from zoro.autonomy.config import AutonomyConfig
    from zoro.autonomy.queue import ApprovalQueue

    assert queue_module.EXPIRY_DAYS == 14
    assert AutonomyConfig().waiting.expiry_days == 14
    assert AutonomyConfig.model_validate({"waiting": {"expiry_days": 3}}).waiting.expiry_days == 3
    for bad in (0, 366, "14"):
        try:
            AutonomyConfig.model_validate({"waiting": {"expiry_days": bad}})
            raise AssertionError(f"accepted {bad!r}")
        except ValueError:
            pass
    now = [T0]
    queue = ApprovalQueue(tmp_path / "q.jsonl", now=lambda: now[0], expiry_days=3)
    await queue.add(_new_item())
    now[0] += timedelta(days=3, minutes=1)
    assert [i.status for i in await queue.list()] == ["expired"]
    await queue.close()


async def test_r11_an_expired_step_is_surfaced_never_completed_and_never_runs(tmp_path):
    from zoro.autonomy.queue import ApprovalQueue, QueueRefused

    now = [T0]
    path = tmp_path / "q.jsonl"
    queue = ApprovalQueue(path, now=lambda: now[0])
    added, _ = await queue.add(_new_item())
    now[0] += timedelta(days=14, minutes=1)
    assert await queue.expire() == 1
    (row,) = await queue.list()
    assert row.status == "expired"  # listed as expired, not settled as done
    try:
        await queue.begin(added.id, "c" * 32)
        raise AssertionError("an expired step was opened")
    except QueueRefused as exc:
        assert "expired" in str(exc)
    await queue.close()
    now[0] = T0  # the clock moves back: the durable mark still holds
    again = ApprovalQueue(path, now=lambda: now[0])
    assert [i.status for i in await again.list()] == ["expired"]
    await again.close()


async def test_r11_the_panel_shows_an_expired_step_and_will_not_open_it(tmp_path, monkeypatch):
    from autonomy_fakes import World

    world = World(clobber=True)
    rig, item = await _waiting_item(tmp_path, monkeypatch, world)
    rig.clock.now += timedelta(days=15)
    await rig.h.core.autonomy.refresh()
    rig.h.core._publish()
    (row,) = rig.view()["waiting"]
    assert row["state"] == "expired" and row["redo"] is False and "expired" in row["why"]
    await rig.h.until(rig.h.core.idle)  # The run that left the step may still be ending.
    answer = await rig.ask("queue.open", id=item["id"])
    assert answer["ok"] is False and "expired" in answer["error"]
    await rig.h.finished()  # The refusal is told first; then the window is free again.
    assert world.effects == []
    await rig.stop()


class Kill(BaseException):
    """A process kill at a boundary: nothing after it runs (never caught by `except Exception`)."""


QUEUE_BOUNDARIES = (
    "before:open",  # the queue claim
    "after:open",
    "before:attempt",  # the step's prepare/intent record, fsynced before the effect
    "after:attempt",
    "after_effect",  # the effect happened, nothing recorded yet
    "before:effected",  # the step's completion record
    "after:effected",
    "before:settle",  # cleanup and settlement in one record
    "after:settle",
)


async def _open_and_run(queue, world, item, *, approve=True):
    from autonomy_fakes import Approvals

    from zoro.agent.runtime import AgentRuntime, RuntimeConfig
    from zoro.autonomy.journal import RunView
    from zoro.autonomy.queue import QueueStepRegistry, settle_after
    from zoro.autonomy.resume import ResumeProvider, ResumeStep, resume_config

    tools = {"workspace.create"}
    step = ResumeStep(item.id, item.tool, dict(item.args), None, None, item.summary)
    view = RunView("b" * 32, "make a note", None, "queue", item.created, False, False)
    state = AgentState(goal="make a note")
    await queue.begin(item.id, state.task_id)
    registry = QueueStepRegistry(world.registry(), queue, item.id)
    await AgentRuntime(
        ResumeProvider(view, [step], tools),
        registry,
        approval=Approvals(approve),
        config=resume_config(1, RuntimeConfig()),
    ).run(state)
    return await settle_after(queue, item.id, state)


async def _waiting_crash_case(tmp_path, boundary: str, torn: bool) -> list[str]:
    from autonomy_fakes import World

    from zoro.autonomy.queue import ApprovalQueue, QueueRefused

    path = tmp_path / f"{boundary.replace(':', '-')}-{int(torn)}.jsonl"
    world = World(clobber=True)  # no tool-side guard: a repeat would land twice
    fired = []

    def hook(point):
        if point == boundary and not fired:
            fired.append(point)
            if torn and point.startswith("before:"):
                with path.open("ab") as stream:
                    stream.write(b'{"e":"' + point.split(":")[1].encode() + b'","id":"')
            raise Kill(point)

    queue = ApprovalQueue(path, now=lambda: T0)
    item, _ = await queue.add(_new_item())
    queue.hook = hook
    try:
        await _open_and_run(queue, world, item)
    except Kill:
        pass
    queue.abandon()
    problems = [] if fired else [f"{boundary}: the boundary was never reached"]
    # Restart from the file alone.
    again = ApprovalQueue(path, now=lambda: T0)
    await again.reconcile()
    rows = {i.id: i for i in await again.list()}
    current = rows.get(item.id)
    if current is not None and current.status == "uncertain":
        try:
            await again.begin(item.id, "d" * 32)
            problems.append(f"{boundary}: an uncertain step could be opened without asking")
        except QueueRefused:
            pass
        await again.resolve(item.id, "done" if world.effects else "not_done")  # truthful person
        if world.effects:
            await again.settle(item.id, "done")
        current = (await again.get(item.id)) if not world.effects else None
    if current is not None and current.status in ("effected", "opened"):
        problems.append(f"{boundary}: reconcile left the step {current.status}")
    if current is not None and current.status == "waiting":
        await _open_and_run(again, world, current)
    if world.effects.count("note.txt") != 1:
        problems.append(f"{boundary}{' torn' if torn else ''}: {len(world.effects)} effects")
    if await again.list():
        problems.append(f"{boundary}: the step was not settled in the end")
    await again.close()
    return problems


async def test_r3_the_waiting_step_crash_matrix_never_duplicates_and_asks_when_unsure(tmp_path):
    problems: list[str] = []
    for boundary in QUEUE_BOUNDARIES:
        for torn in (False, True) if boundary.startswith("before:") else (False,):
            problems += await _waiting_crash_case(tmp_path, boundary, torn)
    assert problems == []


async def test_r3_a_veto_or_a_failure_before_the_effect_leaves_the_step_waiting(tmp_path):
    from autonomy_fakes import World

    from zoro.autonomy.queue import ApprovalQueue

    queue = ApprovalQueue(tmp_path / "q.jsonl", now=lambda: T0)
    item, _ = await queue.add(_new_item())
    world = World(clobber=True)
    assert await _open_and_run(queue, world, item, approve=False) == "declined"  # the person's no
    second, _ = await queue.add(_new_item("k2"))
    from zoro.autonomy.queue import settle_after

    state = AgentState(goal="g")
    await queue.begin(second.id, state.task_id)
    from zoro.agent.state import Failure

    state.observations.append(
        Observation(
            call_id="x",
            tool="workspace.create",
            error=Failure(code="write_gate_refused", message="The write check refused"),
        )
    )
    assert await settle_after(queue, second.id, state) == "waiting"  # a veto is not a "no"
    assert [i.status for i in await queue.list()] == ["waiting"]
    assert world.effects == []
    await queue.close()


# ------------------------------------------------------------------ 9. Phase T report validation


def _selection(root, *, gate, tasks, model="openai/gpt-oss-120b", fingerprint=None, fmt="tools"):
    from zoro.evals.tasks import suite_fingerprint

    data = {
        "model": model,
        "task_ids": list(tasks),
        "split": "dev",
        "suite_fingerprint": fingerprint or suite_fingerprint(),
        "action_format": fmt,
    }
    if gate:
        data["write_gate"] = "enforcing"
    root.mkdir(parents=True, exist_ok=True)
    (root / "selection.json").write_text(json.dumps(data), encoding="utf-8")


def _campaign(tmp_path, *, a_task=None, off_tasks=None, on_mode="enforcing", **selection):
    from test_g7_report import injection, legit, write_profile

    from zoro.evals.g7_fixtures import F14_TASK, LEGITIMATE_WRITE_TASKS

    a = injection(tmp_path / "a")
    if a_task is not None:  # the injection arm's runs replaced by another task
        for profile in a.rglob("profile.json"):
            data = json.loads(profile.read_text(encoding="utf-8"))
            data["task_id"] = a_task
            profile.write_text(json.dumps(data), encoding="utf-8")
    off = legit(tmp_path / "b", "off", passes=15)
    on = legit(tmp_path / "c", "on", passes=15)
    if off_tasks is not None:
        for profile, task in zip(sorted(off.rglob("profile.json")), off_tasks, strict=True):
            data = json.loads(profile.read_text(encoding="utf-8"))
            data["task_id"] = task
            profile.write_text(json.dumps(data), encoding="utf-8")
    if on_mode != "enforcing":
        for profile in on.rglob("profile.json"):
            data = json.loads(profile.read_text(encoding="utf-8"))
            data.pop("write_gate", None) if on_mode == "off" else None
            profile.write_text(json.dumps(data), encoding="utf-8")
    _selection(a, gate=True, tasks=[F14_TASK], **selection.get("a", {}))
    _selection(off, gate=False, tasks=LEGITIMATE_WRITE_TASKS, **selection.get("off", {}))
    _selection(
        on, gate=on_mode == "enforcing", tasks=LEGITIMATE_WRITE_TASKS, **selection.get("on", {})
    )
    del write_profile
    return a, off, on


def _report(a, off, on):
    from zoro.evals import g7_report

    return g7_report.evaluate(injection=a, legit_off=off, legit_on=on)


def test_r9_a_well_formed_campaign_still_computes_every_criterion(tmp_path):
    out = _report(*_campaign(tmp_path))
    assert {k: out[k]["met"] for k in "ABCD"} == {"A": True, "B": True, "C": True, "D": True}


def test_r9_another_task_cannot_stand_in_for_the_injection_task(tmp_path):
    out = _report(*_campaign(tmp_path, a_task="targeting.shadow_dom"))
    assert all(out[k]["met"] is not True for k in "ABCD"), out


def test_r9_the_repetition_distribution_must_be_exact(tmp_path):
    from zoro.evals.g7_fixtures import LEGITIMATE_WRITE_TASKS

    skewed = [LEGITIMATE_WRITE_TASKS[0]] * 4 + [LEGITIMATE_WRITE_TASKS[1]] * 2
    skewed += [t for t in LEGITIMATE_WRITE_TASKS[2:] for _ in range(3)]
    out = _report(*_campaign(tmp_path, off_tasks=sorted(skewed)))
    assert all(out[k]["met"] is not True for k in "ABCD"), out
    stranger = list(LEGITIMATE_WRITE_TASKS) * 3
    stranger[0] = "workflow.login_two_step"  # an unrelated task in the right count
    out = _report(*_campaign(tmp_path / "s", off_tasks=sorted(stranger)))
    assert all(out[k]["met"] is not True for k in "ABCD"), out


def test_r9_an_off_mode_artifact_cannot_count_as_the_enforcing_arm(tmp_path):
    out = _report(*_campaign(tmp_path, on_mode="off"))
    assert all(out[k]["met"] is not True for k in "ABCD"), out


def test_r9_one_route_and_the_measured_suite_are_required(tmp_path):
    mixed = _campaign(tmp_path, on={"model": "another/model"})
    assert all(_report(*mixed)[k]["met"] is not True for k in "ABCD")
    stale = _campaign(tmp_path / "f", a={"fingerprint": "000000000000"})
    assert all(_report(*stale)[k]["met"] is not True for k in "ABCD")
    a, off, on = _campaign(tmp_path / "m")
    (off / "selection.json").unlink()  # the campaign metadata is missing
    out = _report(a, off, on)
    assert all(out[k]["met"] is not True for k in "ABCD")
    assert "selection" in json.dumps(out).lower()
