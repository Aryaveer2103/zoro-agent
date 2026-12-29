"""Knights (D212): two or three readers at the same time, for a task whose parts do not depend on
each other. Off unless it was switched on; see docs/BENCHMARKS.md for why.

Zoro stays the only one who talks to the person and who changes anything. A knight gets one
question, the sources of its part, already read by Zoro's own code, and no tool. It is the same kind
of run as any task, with a small context and a token limit of its own, so it works with Claude
Code, ChatGPT and keys alike. What it answers is untrusted; each fact must come with the exact words
that show it, and code looks whether those words stand in the source."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from pydantic import Field

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Observation, Status
from zoro.contracts import JsonObject, Model
from zoro.engines.base import engine_of
from zoro.policy.approvals import ApprovalDecision, PendingApproval
from zoro.policy.risk import ActionRisk
from zoro.task.fuel import Fuel, FueledProvider
from zoro.tools.base import Tool, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

if TYPE_CHECKING:
    from zoro.session import Session

NAME = "knights.read"
NAMES = ("Percival", "Gawain", "Bors")
TOKENS_EACH = 40_000
SECONDS = 90
_SOURCES, _TEXT = 12, 20_000
_QUOTE = re.compile(r"«([^«»]{3,400})»")
# Reading is the easy part: a quicker model of the same plan does it.
_LIGHTER = {"claude-code": "claude-haiku-5-5"}


class Part(Model):
    about: str = Field(min_length=1, max_length=80, description="Which part, such as a folder")
    sources: list[str] = Field(
        min_length=1, max_length=_SOURCES, description="File paths, or web addresses"
    )


class ReadArgs(Model):
    question: str = Field(min_length=3, max_length=1000, description="The same for each part")
    parts: list[Part] = Field(min_length=2, max_length=3)


class Told(Model):
    knight: str
    about: str
    answer: str = ""
    problem: str | None = None
    unread: list[str] = Field(default_factory=list)
    # Words that the knight gave as proof and that do not stand in its sources.
    not_found: list[str] = Field(default_factory=list)


class ReadResult(Model):
    knights: list[Told]
    untrusted: bool = True


@dataclass
class Knight:
    name: str
    about: str
    line: str = "Reading"
    task: "asyncio.Task[Told] | None" = None


async def _no(pending: PendingApproval) -> ApprovalDecision:
    return ApprovalDecision(call_id=pending.call.id, approved=False)


def _flat(text: str) -> str:
    return " ".join(text.split()).casefold()


class Knights:
    def __init__(
        self,
        session: "Session",
        state: AgentState,
        tell: Callable[[list[Knight]], None] = lambda _: None,
    ):
        self._session, self._state, self._tell = session, state, tell
        self.now: list[Knight] = []

    def stop(self, name: str | None = None) -> None:
        """One, or all."""
        for knight in self.now:
            if knight.task is not None and name in (None, knight.name):
                knight.task.cancel()

    async def read(self, args: ReadArgs) -> ReadResult:
        self.now = [Knight(n, p.about) for n, p in zip(NAMES, args.parts, strict=False)]
        for knight, part in zip(self.now, args.parts, strict=True):
            knight.task = asyncio.create_task(self._one(knight, part, args.question))
        self._tell(self.now)
        try:
            tasks = [k.task for k in self.now if k.task is not None]
            told = await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self.stop()
            self._tell(self.now)
        out = []
        for knight, result in zip(self.now, told, strict=True):
            if isinstance(result, Told):
                out.append(result)
            else:
                why = "stopped" if isinstance(result, asyncio.CancelledError) else "did not finish"
                out.append(Told(knight=knight.name, about=knight.about, problem=why))
        if all(t.problem for t in out):
            raise ToolError("knights_failed", "No knight brought an answer; read it yourself")
        return ReadResult(knights=out)

    async def _source(self, source: str) -> str:
        """Read by Zoro's own tool and under its rules."""
        web = source.startswith(("http://", "https://"))
        name, given = (
            ("web.read", {"urls": [source]}) if web else ("workspace.read", {"path": source})
        )
        text, more = "", dict[str, Any](given)
        for _ in range(4):
            call = ToolCall(name=name, arguments=more)
            prepared = self._session.registry.prepare(call)
            if prepared.spec.risk != ActionRisk.READ:
                raise ToolError("tool_not_in_scope", "Knights only read")
            data = (await prepared.execute()).model_dump(mode="json")
            page = data["sources"][0] if web else data
            if page.get("error"):
                raise ToolError("page_not_read", str(page["error"]))
            text += str(page.get("text") or page.get("content") or "")
            if page.get("next_offset") is None or len(text) >= _TEXT:
                break
            more = {**given, "offset": page["next_offset"]}
        return text[:_TEXT]

    async def _one(self, knight: Knight, part: Part, question: str) -> Told:
        got = await asyncio.gather(*map(self._source, part.sources), return_exceptions=True)
        texts = {s: t for s, t in zip(part.sources, got, strict=True) if isinstance(t, str)}
        unread = [s for s in part.sources if s not in texts]
        if not texts:
            return Told(knight=knight.name, about=knight.about, problem="unreadable", unread=unread)
        knight.line = "Thinking"
        self._tell(self.now)
        goal = (
            f"{question}\n\nThis is about: {part.about}. Use only the texts below. Write short "
            "lines, one for each fact, and after each fact the exact words from the text that show "
            "it, inside « and ». Say so when the texts do not tell something."
        )
        state = AgentState(goal=goal)
        for number, (source, text) in enumerate(texts.items(), 1):
            data: JsonObject = {"source": source, "text": text}
            state.observations.append(Observation(call_id=f"s{number}", tool="read", data=data))
        await self._run(state)
        self._state.usage.extend(state.usage)
        self._state.model_calls += state.model_calls
        if state.status != Status.COMPLETED:
            why = state.failures[-1].code if state.failures else "did not finish"
            return Told(knight=knight.name, about=knight.about, problem=why, unread=unread)
        answer, everything = state.final_result or "", _flat(" ".join(texts.values()))
        missing = [q for q in _QUOTE.findall(answer) if _flat(q) not in everything]
        knight.line = "Done"
        self._tell(self.now)
        return Told(
            knight=knight.name,
            about=knight.about,
            answer=answer[:6000],
            unread=unread,
            not_found=missing[:10],
        )

    async def _run(self, state: AgentState) -> None:
        from zoro.session import _model_runtime

        chosen, model = engine_of(self._session.model), self._session.model
        if chosen is not None and chosen.engine.id in _LIGHTER:
            model = replace(chosen, model=_LIGHTER[chosen.engine.id])
        config = RuntimeConfig(max_iterations=2, timeout_seconds=SECONDS, persona="")
        session = replace(
            self._session, model=FueledProvider(model, Fuel(TOKENS_EACH)), config=config
        )
        await _model_runtime(session, ToolRegistry(), _no, None).run(state)


def tool(knights: Knights) -> Tool[ReadArgs, ReadResult]:
    return Tool(
        NAME,
        "Let 2 or 3 helpers read at the same time, when a task has parts that do not depend on "
        "each other, such as many files, several folders or web pages. Each reads its sources and "
        "answers the question with proof. Give all sources at once and do not read them yourself. "
        "Then you check, join and write",
        ReadArgs,
        ReadResult,
        ActionRisk.READ,
        knights.read,
    )
