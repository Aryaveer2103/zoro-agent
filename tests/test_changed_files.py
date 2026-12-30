"""D223: a file that changed after Zoro read it is read again before an answer or an action."""

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.contracts import Model
from zoro.intelligence.generative.base import Generation
from zoro.policy.approvals import ApprovalDecision
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.tools import register_workspace_tools


class Say(Model):
    text: str


class Script:
    """Plays its steps; a step may be a function, called when its turn comes."""

    def __init__(self, *steps):
        self.steps, self.seen = list(steps), []

    async def generate(self, request):
        self.seen.append(request.context)
        step = self.steps.pop(0)
        return Generation(data=step(request.context) if callable(step) else step)


def read(path="plan.txt"):
    return {"kind": "tool", "call": {"name": "workspace.read", "arguments": {"path": path}}}


def answer(context):
    """What the newest reading says, with that reading as evidence."""
    newest = [o for o in context["observations"] if o["tool"] == "workspace.read"][-1]
    text = newest["data"]["text"].strip()
    return {"kind": "finish", "result": text, "evidence_call_ids": [newest["call_id"]]}


async def play(tmp_path, *steps, sent=None, approval=None, most=8):
    root = tmp_path / "root"
    root.mkdir(exist_ok=True)
    (root / "plan.txt").write_text("Meet on Monday\n")
    model, state = Script(*steps), AgentState(goal="When do we meet? See plan.txt")
    async with await WorkspaceCapability.open(root) as capability:
        registry = ToolRegistry()
        register_workspace_tools(registry, capability)

        async def send(args):
            sent.append(args.text)
            return args

        if sent is not None:
            risk = ActionRisk.LOCAL_WRITE
            registry.register(Tool("post.send", "Send a text", Say, Say, risk, send))
        config = RuntimeConfig(max_iterations=most)
        await AgentRuntime(model, registry, config=config, approval=approval).run(state)
    return state, model


def then(path, text, step):
    """Another program writes the file right before the model answers."""

    def turn(context):
        path.write_text(text) if text is not None else path.unlink()
        return step(context) if callable(step) else step

    return turn


async def test_an_answer_from_an_old_reading_is_not_taken(tmp_path):
    file = tmp_path / "root/plan.txt"
    state, model = await play(
        tmp_path, read(), then(file, "Meet on Friday\n", answer), answer, read(), answer
    )
    assert (state.status, state.final_result) == (Status.COMPLETED, "Meet on Friday")
    told = str(model.seen[2])
    assert "file_changed_since_read" in told and "plan.txt" in told


async def test_nothing_is_asked_or_done_from_an_old_reading(tmp_path):
    file, sent, asked = tmp_path / "root/plan.txt", [], []

    async def yes(pending):
        asked.append(pending.call.arguments)
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    def send(day):
        return {"kind": "tool", "call": {"name": "post.send", "arguments": {"text": day}}}

    state, _ = await play(
        tmp_path,
        read(),
        then(file, "Meet on Friday\n", send("Monday")),
        read(),
        send("Friday"),
        answer,
        sent=sent,
        approval=yes,
    )
    assert (asked, sent) == ([{"text": "Friday"}], ["Friday"])
    assert state.status == Status.COMPLETED


async def test_a_change_while_the_person_thinks_about_the_card_stops_the_action(tmp_path):
    file, sent = tmp_path / "root/plan.txt", []

    async def slow_yes(pending):
        file.write_text("Meet on Friday\n")
        return ApprovalDecision(call_id=pending.call.id, approved=True)

    send = {"kind": "tool", "call": {"name": "post.send", "arguments": {"text": "Monday"}}}
    state, _ = await play(tmp_path, read(), send, read(), answer, sent=sent, approval=slow_yes)
    assert (sent, state.final_result) == ([], "Meet on Friday")


async def test_a_file_that_is_gone_is_told_too(tmp_path):
    file = tmp_path / "root/plan.txt"
    gone = {"kind": "fail", "reason": "The file is gone"}
    state, model = await play(tmp_path, read(), then(file, None, answer), read(), gone)
    assert state.status == Status.FAILED
    assert "file_changed_since_read" in str(model.seen[2])


async def test_an_unchanged_file_costs_no_extra_turn(tmp_path):
    state, _ = await play(tmp_path, read(), answer)
    assert (state.model_calls, state.final_result) == (2, "Meet on Monday")


async def test_a_file_that_never_rests_does_not_hold_the_answer_forever(tmp_path):
    file, count = tmp_path / "root/plan.txt", [0]

    def busy(step):
        def turn(context):
            count[0] += 1
            file.write_text(f"Line {count[0]}\n")
            return step(context) if callable(step) else step

        return turn

    steps = [step for _ in range(6) for step in (busy(read()), busy(answer))]
    state, _ = await play(tmp_path, *steps, most=12)
    assert state.status == Status.COMPLETED and state.model_calls <= 8


async def test_an_old_answer_at_the_last_step_is_an_honest_stop(tmp_path):
    file = tmp_path / "root/plan.txt"
    state, _ = await play(tmp_path, read(), then(file, "Meet on Friday\n", answer), most=2)
    assert state.status == Status.FAILED and state.final_result is None
    assert state.failures[-1].code == "file_changed_since_read"


async def test_a_file_that_is_gone_for_good_does_not_hold_every_answer(tmp_path):
    file = tmp_path / "root/plan.txt"
    said = {"kind": "finish", "result": "The file was removed", "evidence_call_ids": []}

    def cited(context):
        first = next(o for o in context["observations"] if o["tool"] == "workspace.read")
        return {**said, "evidence_call_ids": [first["call_id"]]}

    state, model = await play(tmp_path, read(), then(file, None, answer), read(), cited)
    assert "file_changed_since_read" in str(model.seen[2])
    assert (state.status, state.final_result) == (Status.COMPLETED, "The file was removed")


async def test_a_file_of_the_task_before_does_not_matter_to_the_next_one(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "old.txt").write_text("Old\n")
    (root / "plan.txt").write_text("Meet on Monday\n")
    async with await WorkspaceCapability.open(root) as capability:
        registry = ToolRegistry()
        register_workspace_tools(registry, capability)
        first = AgentState(goal="Read old.txt")
        await AgentRuntime(Script(read("old.txt"), answer), registry).run(first)
        (root / "old.txt").write_text("New\n")
        second = AgentState(goal="When do we meet? See plan.txt")
        await AgentRuntime(Script(read(), answer), registry).run(second)
    assert (first.status, second.status) == (Status.COMPLETED, Status.COMPLETED)
    assert second.model_calls == 2
