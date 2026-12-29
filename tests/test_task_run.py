"""What belongs to one task (D151-D156): permission, fuel, relay, receipt, rewind, rehearsal.
Real files in throwaway folders, a scripted model, no network."""

import json
import sys

import pytest
from test_plan_steps import Recorder, plan
from workspace_platform import REAL_WORKSPACE

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import MEMORY_RECALL_ID, AgentState, Observation, Status
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.policy.approvals import ApprovalDecision, ApprovalTarget, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.session import open_session, run_goal
from zoro.task import fuel, run
from zoro.task import shadow as shadow_module
from zoro.task.permission import FULL_LIMIT_S, Mode, TaskPermission
from zoro.task.rehearsal import rehearse
from zoro.task.relay import RelayProvider
from zoro.task.rewind import _restore_shell, keep_shell, shell_kept, task_store
from zoro.task.run import Habits, TaskRun, load_habits, rewind_task, save_habits
from zoro.tools.base import ToolCall

LINUX = pytest.mark.skipif(sys.platform == "win32", reason="Linux only for now")


def pending(name, target=None, **arguments):
    call = ToolCall(name=name, arguments=arguments)
    return PendingApproval(call=call, risk=ActionRisk.EXTERNAL_WRITE, target=target)


def link(name, role="link", origin="https://example.com"):
    return ApprovalTarget(role=role, name=name, origin=origin)


# Permission


def test_ask_covers_nothing_and_autopilot_only_reversible_file_work():
    names = ["workspace.create", "workspace.edit", "workspace.organise", "documents.create"]
    others = ["browser.click", "browser.type", "browser.download", "browser.upload", "mcp.x.send"]
    others += ["execution.shell", "desktop.invoke", "clipboard.write", "workspace.undo", "unknown"]
    others += ["rehearsal.apply"]
    assert not any(TaskPermission(Mode.ASK).covers(pending(n)) for n in names + others)
    auto = TaskPermission(Mode.AUTOPILOT)
    assert all(auto.covers(pending(n)) for n in names)
    assert not any(auto.covers(pending(n)) for n in others)


def test_full_never_covers_sending_deleting_installing_or_an_unclear_target():
    full = TaskPermission(Mode.FULL)
    assert full.covers(pending("execution.python")) and full.covers(pending("execution.shell"))
    for target in (
        None,
        link("Opening hours"),  # Any link can run a script that sends (D170).
        link("Opening hours", role="button"),
        link("Send message"),
        link("Delete account"),
        link("Install"),
        link(""),
        link("Удалить"),
        link("Opening hours", origin=None),
        link("Opening hours", origin="http://example.com"),
    ):
        assert not full.covers(pending("browser.click", target)), target
    for name in ("browser.upload", "browser.download", "desktop.invoke", "mcp.mail.send"):
        assert not full.covers(pending(name))


def test_full_ends_by_itself_and_at_the_stop_key():
    now = [0.0]
    full = TaskPermission(Mode.FULL, clock=lambda: now[0])
    assert full.left_s() == FULL_LIMIT_S and full.covers(pending("execution.shell"))
    now[0] = FULL_LIMIT_S
    assert not full.covers(pending("execution.shell")) and full.mode is Mode.ASK
    auto = TaskPermission(Mode.AUTOPILOT)
    auto.stop()
    assert not auto.covers(pending("workspace.edit"))


# Fuel and relay


REQUEST = GenerationRequest(instructions="i", context={"goal": "g"}, output_schema={})


class Model:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0

    async def generate(self, request):
        self.asked += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def said(tokens=100, model="m"):
    use = Usage(model=model, input_tokens=tokens, output_tokens=0)
    return Generation(data={"kind": "fail", "reason": "x"}, usage=use)


async def test_the_limit_stops_the_next_call_and_unreported_calls_still_count():
    gauge = fuel.Fuel(2500)
    model = Model(said(1000), Generation(data={}), said())
    fueled = fuel.FueledProvider(model, gauge)
    await fueled.generate(REQUEST)
    await fueled.generate(REQUEST)
    assert gauge.guessed and gauge.used >= 2500
    with pytest.raises(ProviderError, match="limit of 2,500") as error:
        await fueled.generate(REQUEST)
    assert error.value.code == "token_limit" and not error.value.limit and model.asked == 2


def test_an_estimate_says_where_it_comes_from():
    low, high, source = fuel.estimate([], 30_000, 12)
    assert 0 < low < high and "tools" in source
    assert fuel.estimate([1000, 2000, 3000, 4000, 9000], 0, 12) == (2000, 9000, "your last 5 tasks")


async def test_a_model_at_its_limit_hands_over_visibly_and_only_then():
    limit = ProviderError("provider_http_error", "Provider returned HTTP 429", limit=True)
    second, told = Model(said(model="b"), ProviderError("provider_unavailable", "down")), []

    async def build(name):
        if name == "gone":
            raise ValueError("No key stored")
        return second

    first = Model(limit)
    relay = RelayProvider(first, "a", ["a", "gone", "b", "c"], build, told.append)
    assert (await relay.generate(REQUEST)).usage.model == "b"
    assert [(h.before, h.after) for h in told] == [("a", "b")] and "429" in told[0].why
    with pytest.raises(ProviderError, match="down"):  # Not a limit: nothing is handed over.
        await relay.generate(REQUEST)
    assert first.asked == 1 and len(relay.handovers) == 1


async def test_when_the_list_is_used_up_the_limit_is_reported():
    limit = ProviderError("provider_http_error", "Provider returned HTTP 429", limit=True)

    async def build(name):
        raise ValueError

    relay = RelayProvider(Model(limit), "a", ["b"], build, lambda _: None)
    with pytest.raises(ProviderError, match="no other model on your list is ready"):
        await relay.generate(REQUEST)


def test_habits_are_kept_and_a_broken_file_is_refused(tmp_path):
    assert load_habits(tmp_path) == Habits() and Habits().relay == ()
    save_habits(tmp_path, Habits(relay=("groq:x",), token_limit=5000))
    assert load_habits(tmp_path).relay == ("groq:x",)
    (tmp_path / "tasks.json").write_text("{}")
    with pytest.raises(ValueError, match="cannot be used"):
        load_habits(tmp_path)


# Receipt, rewind and rehearsal on real files


class NoBrowser:
    def __init__(self, **_):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        pass


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(shadow_module, "SPARE_BYTES", 0)
    root, data = tmp_path / "files", tmp_path / "data"
    (root / "in").mkdir(parents=True)
    (data / "Zoro").mkdir(parents=True)
    (root / "a.txt").write_text("old words\n")
    (root / "in/b.txt").write_text("b\n")
    monkeypatch.setattr("zoro.tools.workspace.mutations.local_data", lambda: str(data))
    return root, data / "Zoro"


def opened(root, tmp_path, model):
    async def provider(client):
        return model

    return open_session(
        RuntimeConfig(max_iterations=8),
        model="m",
        base_url="http://localhost:1/v1",
        api_key="",
        artifact_root=tmp_path / "artifacts",
        headless=True,
        browser_factory=NoBrowser,
        provider_factory=provider,
        workspace_root=root,
        workspace_write_root=root,
        documents=True,
    )


def edit(old, new, path="a.txt"):
    return ("workspace.edit", {"path": path, "replacements": [{"old": old, "new": new}]})


def create(path, text):
    return ("workspace.create", {"path": path, "content": text})


def finish(*ids):
    return {"kind": "finish", "result": "all good", "evidence_call_ids": list(ids)}


def files(root):
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob("*") if p.is_file()}


async def no(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=False)


@REAL_WORKSPACE
@LINUX
async def test_autopilot_then_a_receipt_then_rewind(home, tmp_path):
    root, folder = home
    before = files(root)
    moves = [{"from": "in/b.txt", "to": "in/c.txt"}]
    model = Recorder(
        plan(create("new.txt", "fresh"), edit("old", "new"), edit("new", "newer")),
        plan(("workspace.organise", {"moves": moves})),
        finish(),
    )
    async with opened(root, tmp_path, model) as session:
        state = AgentState(goal="tidy")
        task = TaskRun(session, state, folder, mode=Mode.AUTOPILOT)

        async def ask(pending):
            return ApprovalDecision(call_id=pending.call.id, approved=await task.covers(pending))

        await run_goal(task.wrap(session), state, prepared(ask))
        receipt = await task.end()
    assert state.status == Status.COMPLETED
    assert files(root) == {"new.txt": "fresh", "a.txt": "newer words\n", "in/c.txt": "b\n"}
    assert [w for w, _ in receipt.done] == [
        "Created new.txt",
        "Edited a.txt",
        "Edited a.txt",
        "Moved or renamed 1 item",
    ]
    assert (receipt.tokens, receipt.cost) == ("UNKNOWN", "UNKNOWN")
    assert any("names no result" in line for line in receipt.not_checked)
    assert receipt.cannot_rewind == () and len(receipt.can_rewind) == 4
    back = await rewind_task(folder, state.task_id)
    assert back.left == [] and len(back.done) == 4 and files(root) == before
    again = await rewind_task(folder, state.task_id)
    assert again.left == [] and files(root) == before


def prepared(ask):
    """The front ends show the prepared display first; without it a file tool refuses to run."""
    from zoro import approval_view

    async def asked(pending):
        await approval_view.resolve(pending)
        return await ask(pending)

    return asked


@REAL_WORKSPACE
@LINUX
def test_steps_without_a_model_are_not_counted_as_model_calls():
    state = AgentState(goal="Sort", status=Status.COMPLETED, model_calls=3)
    state.usage = [Usage(provider="skill-replay", model_calls=0, cost_usd=0.0)] * 3
    receipt = run.make(state, lambda name: False)
    assert (receipt.model_calls, receipt.tokens) == (0, "0")
    state.model_calls += 1  # The shortcut stopped and the model went on.
    state.usage = [*state.usage, Usage(provider="x", input_tokens=90, output_tokens=10)]
    receipt = run.make(state, lambda name: False)
    assert (receipt.model_calls, receipt.tokens) == (1, "100")
    gauge = fuel.Fuel()
    gauge.add(state.usage[0], 9_000)
    assert gauge.used == 0 and gauge.view(state)["calls"] == 1


@LINUX
async def test_rewind_puts_back_the_folder_a_program_worked_in(tmp_path):
    exchange, store = tmp_path / "exchange", tmp_path / "store"
    (exchange / "sub").mkdir(parents=True)
    (exchange / "keep.txt").write_text("same")
    (exchange / "sub" / "old.txt").write_text("old")
    before = files(exchange)
    keep_shell(store, exchange)
    assert shell_kept(store)
    (exchange / "sub" / "old.txt").write_text("changed")
    (exchange / "keep.txt").unlink()
    (exchange / "made.txt").write_text("made by the program")
    keep_shell(store, exchange)  # The second program must not replace the first copy.
    _restore_shell(store)
    assert files(exchange) == before
    kept = [p.read_text() for p in (store / "shell-undo").rglob("*") if p.is_file()]
    assert "made by the program" in kept  # Moved aside, never deleted for good.
    _restore_shell(store)
    assert files(exchange) == before


@REAL_WORKSPACE
@LINUX
async def test_rewind_leaves_what_the_person_changed_later(home, tmp_path):
    root, folder = home
    model = Recorder(plan(create("new.txt", "fresh"), edit("old", "new")), finish())
    async with opened(root, tmp_path, model) as session:
        state = AgentState(goal="tidy")
        task = TaskRun(session, state, folder, mode=Mode.AUTOPILOT)

        async def ask(pending):
            return ApprovalDecision(call_id=pending.call.id, approved=await task.covers(pending))

        await run_goal(session, state, prepared(ask))
        await task.end()
    (root / "new.txt").write_text("my own words")
    back = await rewind_task(folder, state.task_id)
    assert back.done == ["Edited a.txt"] and "changed since then" in back.left[0]
    assert (root / "new.txt").read_text() == "my own words"
    with pytest.raises(shadow_module.ShadowError):
        await rewind_task(folder, "../../etc")


@REAL_WORKSPACE
@LINUX
@pytest.mark.parametrize("ending", ["yes", "no", "changed meanwhile"])
async def test_a_rehearsal_changes_nothing_until_one_yes(home, tmp_path, ending):
    root, folder = home
    before = files(root)
    model = Recorder(plan(create("new.txt", "fresh"), edit("old", "new")), finish())
    async with opened(root, tmp_path, model) as session:
        state = AgentState(goal="tidy")
        task = TaskRun(session, state, folder)
        store = task_store(folder, state.task_id)
        async with rehearse(session, root, store, None) as rehearsal:
            names = {s.name for s in rehearsal.session.registry.specs()}
            assert not {n for n in names if n.startswith(("browser.click", "browser.type"))}
            await run_goal(rehearsal.session, state, rehearsal.allow)
            assert state.status == Status.COMPLETED and files(root) == before
            changes, question = await rehearsal.result()
            assert "  +new words" in question.display.details
            assert question.risk == ActionRisk.LOCAL_WRITE and len(changes) == 2
            if ending == "changed meanwhile":
                (root / "a.txt").write_text("the person was faster")
            why = None
            if ending != "no":
                why = await rehearsal.apply(state, question.call, changes)
        assert not (store / "copy").exists()
        task.rehearsed = True
        receipt = await task.end()
    if ending == "yes":
        assert why is None and files(root)["a.txt"] == "new words\n"
        assert receipt.can_rewind == ("Applied the rehearsed changes to 2 files",)
        back = await rewind_task(folder, state.task_id)
        assert back.left == [] and files(root) == before
    elif ending == "no":
        assert files(root) == before and receipt.can_rewind == () and receipt.done == ()
    else:
        assert "changed in the meantime" in why and "new.txt" not in files(root)
        assert files(root)["a.txt"] == "the person was faster" and receipt.done == ()


@REAL_WORKSPACE
async def test_a_task_with_a_folder_also_starts_when_something_is_remembered(home, tmp_path):
    """It did not: the first-call check took the remembered text for an old observation, so with a
    chosen folder every task that had any matching memory failed before its first step."""
    root, _ = home
    model = Recorder(finish())
    async with opened(root, tmp_path, model) as session:
        state = AgentState(goal="tidy")
        data = {"items": [{"text": "I like short names"}]}
        state.observations.append(
            Observation(call_id=MEMORY_RECALL_ID, tool="memory.recall", data=data)
        )
        await run_goal(session, state, no)
    assert state.status == Status.COMPLETED and len(model.requests) == 1


def test_a_receipt_never_claims_more_than_the_record():
    state = AgentState(goal="g")
    state.transition(Status.RUNNING)
    from zoro.agent.state import ToolRecord

    for name, status in (
        ("browser.click", "cancelled"),
        ("browser.click", "succeeded"),
        ("workspace.edit", "denied"),
        ("workspace.create", "failed"),
    ):
        call = ToolCall(name=name, arguments={"path": "x.txt"})
        state.tool_calls.append(ToolRecord(call=call, status=status))
    state.usage = [Usage(model="m", input_tokens=5, output_tokens=5, cost_usd=0.5), Usage()]
    state.model_calls = 2
    state.transition(Status.CANCELLED)
    receipt = run.make(state, lambda name: False)
    text = "\n".join(receipt.lines())
    assert text.startswith("Cancelled.") and "Finished" not in text
    assert "may or may not have happened" in text and "Not done: Edited x.txt (refused)" in text
    assert "tokens UNKNOWN, cost UNKNOWN" in text and len(receipt.done) == 1
    assert any("did what you wanted" in line for line in receipt.not_checked)
    json.dumps(receipt.view())


@pytest.mark.parametrize("action", ["browser.type", "browser.select", "browser.click"])
def test_even_an_empty_public_page_can_send_on_any_input_event(action):
    assert not TaskPermission(Mode.FULL).covers(pending(action))
