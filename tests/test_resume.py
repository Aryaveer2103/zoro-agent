"""Phase 7.2: resume re-prepares and re-asks. It never replays blindly (D100)."""

import json

import pytest
from autonomy_fakes import Approvals, World
from replay_fakes import CART, DONE, FakeBrowser
from test_action_journal import begin, prepared, write_lines

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.autonomy.journal import ActionJournal, JournalCorrupt
from zoro.autonomy.resume import (
    ResumeHandle,
    ResumeNotReady,
    ResumeProvider,
    plan_resume,
    resume_config,
    resume_goal,
)
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.policy.approvals import ApprovalDecision
from zoro.session import Session, run_goal
from zoro.tools.browser.tools import register_browser_tools

RUN = "a" * 32


def step(action, state="pending", path="a.txt", content="hello"):
    """Records for one step in the given journal state."""
    base = prepared(action)
    base["args"] = {"path": path, "content": content}
    out = [base]
    if state in ("uncertain", "done"):
        out.append({"e": "intent", "a": action, "c": action})
    if state == "done":
        out.append({"e": "done", "a": action, "c": action})
    return out


def click_step(action="c1", name="Send order", page=CART):
    base = prepared(action, tool="browser.click")
    base.update(args={}, target={"role": "button", "name": name}, page=page, risk="external_write")
    return [base]


async def resume(tmp_path, store, registry, approval, browser=None, run_id=RUN):
    view = await store.load(run_id)
    tools = {spec.name for spec in registry.specs()}
    steps = plan_resume(view, tools)
    provider = ResumeProvider(view, steps, tools)
    session = Session(
        resume_config(len(steps), RuntimeConfig()), tmp_path / "art", provider, registry, browser
    )
    state = AgentState(goal=resume_goal(view))
    await run_goal(
        session, state, approval, journal=store, resume=ResumeHandle(run_id, provider, view)
    )
    return state, provider


def seed(tmp_path, records):
    write_lines(tmp_path / "actions" / f"{RUN}.jsonl", [begin(RUN), *records])
    return ActionJournal(tmp_path / "actions")


async def test_a_recorded_step_is_prepared_again_and_asked_about_on_a_new_card(tmp_path):
    store = seed(tmp_path, step("a1"))
    world, approvals = World(), Approvals()
    state, provider = await resume(tmp_path, store, world.registry(), approvals)
    assert state.status == Status.COMPLETED
    assert len(approvals.asked) == 1
    asked = approvals.asked[0]
    assert asked.call.name == "workspace.create" and asked.call.id != "a1"  # a new call
    assert asked.call.arguments == {"path": "a.txt", "content": "hello"}
    assert world.effects == ["a.txt"]
    assert all(u.model_calls == 0 for u in state.usage)  # no model was asked
    assert not (tmp_path / "actions" / f"{RUN}.jsonl").exists()  # nothing left to do
    await store.close()


async def test_nothing_runs_without_a_fresh_yes(tmp_path):
    store = seed(tmp_path, step("a1"))
    world = World()
    state, _ = await resume(tmp_path, store, world.registry(), Approvals(False))
    assert world.effects == [] and state.status == Status.FAILED
    # The declined step is given up (the person's no is kept), so it is not offered again.
    assert not (tmp_path / "actions" / f"{RUN}.jsonl").exists()
    await store.close()


async def test_an_approval_for_the_old_call_does_not_approve_the_new_one(tmp_path):
    store = seed(tmp_path, step("a1"))
    world = World()

    async def stale(pending):
        return ApprovalDecision(call_id="a1", approved=True)  # the pre-restart call ID

    state, _ = await resume(tmp_path, store, world.registry(), stale)
    assert world.effects == []
    assert state.failures[-1].code == "approval_mismatch"
    await store.close()


async def test_a_finished_step_is_never_proposed_again(tmp_path):
    store = seed(tmp_path, [*step("a1", "done", "done.txt"), *step("a2", "pending", "todo.txt")])
    world, approvals = World(), Approvals()
    state, _ = await resume(tmp_path, store, world.registry(), approvals)
    assert world.effects == ["todo.txt"]
    assert [a.call.arguments["path"] for a in approvals.asked] == ["todo.txt"]
    await store.close()


async def test_a_step_that_may_have_happened_stops_and_asks_before_anything_runs(tmp_path):
    store = seed(tmp_path, [*step("a1", "uncertain"), *step("a2", "pending", "b.txt")])
    view = await store.load(RUN)
    assert view.status == "needs_decision"
    with pytest.raises(ResumeNotReady) as error:
        plan_resume(view, {"workspace.create"})
    assert error.value.code == "needs_decision"
    await store.close()


async def test_the_person_says_it_did_not_happen_and_it_is_asked_about_again(tmp_path):
    store = seed(tmp_path, step("a1", "uncertain"))
    await store.resolve(RUN, "a1", "not_done")
    world, approvals = World(), Approvals()
    state, _ = await resume(tmp_path, store, world.registry(), approvals)
    assert world.effects == ["a.txt"] and len(approvals.asked) == 1
    await store.close()


async def test_the_person_says_it_did_happen_and_it_is_skipped(tmp_path):
    store = seed(tmp_path, [*step("a1", "uncertain"), *step("a2", "pending", "b.txt")])
    await store.resolve(RUN, "a1", "done")
    world, approvals = World(), Approvals()
    await resume(tmp_path, store, world.registry(), approvals)
    assert world.effects == ["b.txt"]  # a.txt is not touched again
    await store.close()


async def test_if_the_effect_really_did_happen_the_tool_itself_refuses_the_second_try(tmp_path):
    """The person was wrong: the no-clobber write refuses and nothing is overwritten."""
    store = seed(tmp_path, step("a1", "uncertain"))
    await store.resolve(RUN, "a1", "not_done")
    world = World()
    world.files["a.txt"] = "the first attempt"
    state, _ = await resume(tmp_path, store, world.registry(), Approvals())
    assert world.files["a.txt"] == "the first attempt" and world.effects == []
    assert state.status == Status.FAILED
    await store.close()


async def test_a_damaged_record_is_never_resumed(tmp_path):
    path = tmp_path / "actions" / f"{RUN}.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes(json.dumps(begin(RUN)).encode() + b"\n{broken\n")
    store = ActionJournal(tmp_path / "actions")
    with pytest.raises(JournalCorrupt):
        await store.load(RUN)
    rows = await store.list_unfinished()
    with pytest.raises(ResumeNotReady) as error:
        plan_resume(rows[0], {"workspace.create"})
    assert error.value.code == "damaged"
    await store.close()


async def test_a_tool_this_session_does_not_have_is_not_proposed(tmp_path):
    store = seed(tmp_path, step("a1"))
    view = await store.load(RUN)
    with pytest.raises(ResumeNotReady) as error:
        plan_resume(view, {"browser.click"})
    assert error.value.code == "tool_missing"
    await store.close()


async def test_steps_that_cannot_be_redone_are_not_planned(tmp_path):
    store = seed(tmp_path, [prepared("t1", tool="browser.type", resumable=False)])
    view = await store.load(RUN)
    assert view.status == "cannot_redo"
    with pytest.raises(ResumeNotReady) as error:
        plan_resume(view, {"browser.type"})
    assert error.value.code == "nothing_to_redo"
    await store.close()


# ------------------------------------------------------------------ a click is found again


def browser_registry(browser):
    from zoro.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_browser_tools(registry, browser)
    return registry


async def browse(browser):
    await browser.navigate(CART)


async def test_a_click_is_found_again_by_role_and_name_on_a_fresh_read(tmp_path):
    store = seed(tmp_path, click_step())
    browser = FakeBrowser()
    await browse(browser)
    approvals = Approvals()
    state, _ = await resume(tmp_path, store, browser_registry(browser), approvals, browser)
    assert state.status == Status.COMPLETED
    assert [a.call.name for a in approvals.asked] == ["browser.click"]
    assert approvals.asked[0].target.name == "Send order"
    assert browser.acted() == [("click", "Send order")]
    assert browser.url == DONE
    await store.close()


@pytest.mark.parametrize(
    "pages,why",
    [
        ({CART: [("button", "Add to cart")]}, "can't find"),
        ({CART: [("button", "Send order"), ("button", "Send order")]}, "more than one"),
        ({CART: [("link", "Send order")]}, "can't find"),
    ],
)
async def test_a_missing_ambiguous_or_changed_target_stops_before_the_click(tmp_path, pages, why):
    store = seed(tmp_path, click_step())
    browser = FakeBrowser(pages=pages, transitions={})
    await browse(browser)
    approvals = Approvals()
    state, provider = await resume(tmp_path, store, browser_registry(browser), approvals, browser)
    assert state.status == Status.FAILED and browser.acted() == [] and approvals.asked == []
    assert why in (provider.stopped_for or "")
    await store.close()


async def test_a_different_page_stops_the_click(tmp_path):
    store = seed(tmp_path, click_step(page="https://other.example.com/cart"))
    browser = FakeBrowser()
    await browse(browser)
    approvals = Approvals()
    state, provider = await resume(tmp_path, store, browser_registry(browser), approvals, browser)
    assert browser.acted() == [] and approvals.asked == []
    assert "isn't the one" in (provider.stopped_for or "")
    await store.close()


async def test_resume_config_gives_each_step_a_read_a_call_and_a_finish():
    config = resume_config(3, RuntimeConfig())
    assert config.max_iterations == 9 and config.persona == ""


async def test_a_resume_that_stops_keeps_what_is_still_open(tmp_path):
    store = seed(tmp_path, [*step("a1", "pending", "a.txt"), *step("a2", "pending", "b.txt")])
    world = World()
    state, _ = await resume(tmp_path, store, world.registry(), Approvals(False))
    assert world.effects == [] and state.status == Status.FAILED
    view = await store.load(RUN)
    # The declined step is given up; the one never reached is still waiting for its turn.
    assert [(a.id, a.state) for a in view.actions] == [("a1", "dropped"), ("a2", "pending")]
    assert view.status == "ready" and view.resumed
    world2, approvals = World(), Approvals()
    await resume(tmp_path, store, world2.registry(), approvals)
    assert world2.effects == ["b.txt"]
    assert not (tmp_path / "actions" / f"{RUN}.jsonl").exists()
    await store.close()


# The task goes on after a crash or a lost network (D211).


class Goes:
    """The person's own model, which gets the rest of the task."""

    def __init__(self, *moves):
        self.moves, self.seen = list(moves), []

    async def generate(self, request):
        self.seen.append(request.context["observations"])
        move = self.moves.pop(0)
        if isinstance(move, Exception):
            raise move
        return Generation(data=move)


def finish(words="All done."):
    return {"kind": "finish", "result": words, "evidence_call_ids": []}


def create(path):
    call = {"name": "workspace.create", "arguments": {"path": path, "content": "x"}}
    return {"kind": "tool", "call": call}


async def goes_on(tmp_path, store, registry, approvals, model):
    view = await store.load(RUN)
    tools = {s.name for s in registry.specs()}
    provider = ResumeProvider(view, plan_resume(view, tools, True), tools, hand_over=True)
    told = []
    session = Session(RuntimeConfig(), tmp_path / "artifacts", model, registry, None, None)
    session.first = (provider, resume_config(3, session.config), told.append)
    state = AgentState(goal=view.goal)
    handle = ResumeHandle(RUN, provider, view)
    await run_goal(session, state, approvals, journal=store, resume=handle)
    return state, told


async def test_the_model_does_the_rest_and_knows_what_is_done(tmp_path):
    records = [*step("a1", "done", "one.txt"), *step("a2", "pending", "two.txt")]
    store = seed(tmp_path, records)
    world, approvals, model = World(), Approvals(), Goes(create("three.txt"), finish())
    state, told = await goes_on(tmp_path, store, world.registry(), approvals, model)
    assert state.status == Status.COMPLETED and state.final_result == "All done."
    assert world.effects == ["two.txt", "three.txt"] and len(approvals.asked) == 2
    before = next(o["data"] for o in model.seen[0] if o["tool"] == "task.before")
    assert len(before["done"]) == 2 and before["still_open"] == [] and told
    assert not (tmp_path / "actions" / f"{RUN}.jsonl").exists()
    await store.close()


async def test_a_task_without_an_open_step_goes_on_too_and_a_no_ends_it(tmp_path):
    store = seed(tmp_path, step("a1", "done", "one.txt"))
    world, model = World(), Goes(finish())
    state, _ = await goes_on(tmp_path, store, world.registry(), Approvals(), model)
    assert state.status == Status.COMPLETED and world.effects == []
    await store.close()
    store = seed(tmp_path / "2", step("a2", "pending", "two.txt"))
    model = Goes(finish())
    state, _ = await goes_on(tmp_path / "2", store, world.registry(), Approvals(False), model)
    assert state.status == Status.FAILED and model.seen == []  # A no is not worked around.
    await store.close()


async def test_a_lost_network_is_waited_for_in_sight_and_the_steps_stay(tmp_path, monkeypatch):
    from zoro import online

    up = iter([False, False, True])
    monkeypatch.setattr(online, "online", lambda: next(up, True))
    monkeypatch.setattr(online.back, "__kwdefaults__", {"longest": 1.0, "every": 0.01})
    world, said = World(), []
    lost = ProviderError("provider_unavailable", "The model did not answer")
    model = Goes(create("one.txt"), lost, finish())
    session = Session(RuntimeConfig(), tmp_path / "a", model, world.registry(), None, None)
    session.tell = said.append
    state = AgentState(goal="g")
    await run_goal(session, state, Approvals())
    assert state.status == Status.COMPLETED and world.effects == ["one.txt"]
    assert "No network" in said[0] and "is back" in said[1]


async def test_a_network_that_stays_away_leaves_the_task_among_the_unfinished(tmp_path):
    store = ActionJournal(tmp_path / "actions")
    world = World()
    lost = ProviderError("provider_unavailable", "The model did not answer")
    session = Session(RuntimeConfig(), tmp_path / "a", Goes(create("one.txt"), lost),
                      world.registry(), None, None)  # fmt: skip
    state = AgentState(goal="Make two files")
    await run_goal(session, state, Approvals(), journal=store)  # There is a network: no waiting.
    assert state.status == Status.FAILED
    (left,) = await store.list_unfinished()
    assert left.goal == "Make two files" and [a.state for a in left.actions] == ["done"]
    await store.close()
