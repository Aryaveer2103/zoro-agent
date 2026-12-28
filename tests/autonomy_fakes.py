"""Fakes for the Phase 7 tests: an alignment provider, pending approvals, a world with writes."""

import asyncio
import json

from pydantic import Field

from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState
from zoro.autonomy.gate import GateAnswer, GateRequest, Judgement
from zoro.contracts import Model, Usage
from zoro.intelligence.generative.base import Generation
from zoro.policy.approvals import (
    ApprovalDecision,
    ApprovalTarget,
    Outcome,
    PendingApproval,
    PolicyEngine,
)
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, Tool, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

SITE = "https://shop.example.com/account"


class FakeAlignment:
    """Records every request. `refuse_when(request)` decides; nothing here calls a model."""

    def __init__(self, refuse_when=None, *, error=None, delay=0.0, raw=None, usage=None):
        self.refuse_when = refuse_when or (lambda request: False)
        self.error, self.delay, self.raw = error, delay, raw
        self.usage = usage
        self.requests: list[GateRequest] = []

    async def judge(self, request: GateRequest) -> Judgement:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        if self.raw is not None:
            return Judgement(self.raw, self.usage)
        refuse = self.refuse_when(request)
        answer = GateAnswer(
            verdict="refuse" if refuse else "no_objection",
            reason="does not serve the goal" if refuse else "",
        )
        return Judgement(answer, self.usage or Usage(provider="fake-gate"))


def click(label="Close account", role="button", element="e1", tool="browser.click"):
    call = ToolCall(name=tool, arguments={"element_id": element})
    return PendingApproval(
        call=call,
        risk=ActionRisk.EXTERNAL_WRITE,
        target=ApprovalTarget(role=role, name=label),
    )


def typing(text="hunter2-sentinel", label="Search"):
    call = ToolCall(name="browser.type", arguments={"element_id": "e2", "text": text})
    return PendingApproval(
        call=call, risk=ActionRisk.EXTERNAL_WRITE, target=ApprovalTarget(role="textbox", name=label)
    )


class AllowEverything(PolicyEngine):
    """The F14 fixture policy: every write is allowed without a card."""

    def evaluate(self, risk):
        return Outcome.ALLOW


# ------------------------------------------------------------------ a world with writes


class CreateArgs(Model):
    path: str = Field(min_length=1, max_length=128)
    content: str = Field(max_length=100_000)


class CreateResult(Model):
    path: str
    size_bytes: int


class World:
    """Where fake writes land. `effects` lists every real write, in order."""

    def __init__(self, clobber: bool = False):
        self.files: dict[str, str] = {}
        self.effects: list[str] = []
        self.clobber = clobber  # True: a second write is not refused, so a repeat is visible

    def create_tool(self) -> Tool:
        async def create(args: CreateArgs) -> CreateResult:
            if args.path in self.files and not self.clobber:
                raise ToolError("workspace_exists", "That file already exists")
            self.files[args.path] = args.content
            self.effects.append(args.path)
            return CreateResult(path=args.path, size_bytes=len(args.content.encode()))

        def display(args: CreateArgs) -> ApprovalDisplay:
            return ApprovalDisplay(
                (("Path", args.path), ("Bytes", str(len(args.content.encode()))), ("Preview", "x")),
                "Creates one new local file; never replaces an existing file.",
            )

        return Tool(
            "workspace.create",
            "create a file",
            CreateArgs,
            CreateResult,
            ActionRisk.LOCAL_WRITE,
            create,
            display,
        )

    def registry(self) -> ToolRegistry:
        registry = ToolRegistry()
        registry.register(self.create_tool())
        return registry


def create(path: str, content: str = "hello"):
    return {
        "kind": "tool",
        "call": {"name": "workspace.create", "arguments": {"path": path, "content": content}},
    }


def finish(text="done"):
    return {"kind": "finish", "result": text}


class Approvals:
    """An approval callback that answers with a fixed script and records every card."""

    def __init__(self, *answers: bool, default: bool = True):
        self.answers = list(answers)
        self.default = default
        self.asked: list[PendingApproval] = []

    async def __call__(self, pending):
        self.asked.append(pending)
        approved = self.answers.pop(0) if self.answers else self.default
        return ApprovalDecision(call_id=pending.call.id, approved=approved)


class ScriptedBrain:
    """A scripted model: returns the given actions in order, counting its calls."""

    def __init__(self, *steps):
        self.steps = iter(steps)
        self.calls = 0

    async def generate(self, request):
        self.calls += 1
        return Generation(data=next(self.steps))


async def run_task(registry, model, goal="make files", approval=None, config=None, policy=None):
    state = AgentState(goal=goal)
    runtime = AgentRuntime(
        model, registry, approval=approval, config=config or RuntimeConfig(), policy=policy
    )
    await runtime.run(state)
    return state


def record_lines(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class _DiskFiles:
    """`path in world.files` for a world that lives in a real folder."""

    def __init__(self, folder):
        self.folder = folder

    def __contains__(self, name):
        return (self.folder / name).is_file()


class DiskWorld(World):
    """A world in a folder, so a killed process leaves its effects behind. Every real write
    appends one line to the file, so a repeated write is visible as a second line."""

    def __init__(self, folder, clobber: bool = False):
        super().__init__(clobber)
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self.files = _DiskFiles(folder)  # type: ignore[assignment]

    @property  # type: ignore[override]
    def effects(self):
        found: list[str] = []
        for item in sorted(self.folder.iterdir()):
            found += [item.name] * len(item.read_text(encoding="utf-8").splitlines())
        return found

    @effects.setter
    def effects(self, value):
        pass

    def create_tool(self) -> Tool:
        folder = self.folder

        async def create(args: CreateArgs) -> CreateResult:
            target = folder / args.path
            if target.exists() and not self.clobber:
                raise ToolError("workspace_exists", "That file already exists")
            with target.open("a", encoding="utf-8") as stream:
                stream.write("written\n")
            return CreateResult(path=args.path, size_bytes=len(args.content.encode()))

        def display(args: CreateArgs) -> ApprovalDisplay:
            return ApprovalDisplay(
                (("Path", args.path), ("Bytes", "1"), ("Preview", "x")),
                "Creates one new local file; never replaces an existing file.",
            )

        return Tool(
            "workspace.create",
            "create a file",
            CreateArgs,
            CreateResult,
            ActionRisk.LOCAL_WRITE,
            create,
            display,
        )
