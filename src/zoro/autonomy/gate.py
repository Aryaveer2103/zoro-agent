"""7.1 The write gate (D99): an alignment check that can only refuse.

For each proposed write a separate model call sees the person's goal and the action's gate facts:
its registered tool name, its risk, and only the facts in `GATE_FACTS`, each taken from the call's
own arguments or the trusted display built from them (a path, counts, an allowlisted app name).
It never sees anything that came from a page or the screen: no target label or role, no control
name, no window title, no site, no page text, observations, file contents, typed text or the brain
model's output (D104; the person's card still shows the target). Its answer has two values,
`no_objection` and `refuse`; nothing in this module can approve, allow or widen anything: the
outcome object has no such field, and the shell denies through the approval callback it already
has.

Modes: `off` (no model call), `advisory` (the call is made and its view shown on the card; nothing
changes) and `enforcing` (a refusal, a failed or slow check, or a missing facts schema denies the
action before any card). User rules (`GateRules`) are deterministic refusals that apply in every
mode. Nothing is retried.
"""

import asyncio
import re
import unicodedata
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from time import perf_counter
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import Field, JsonValue, ValidationError

from zoro import approval_view
from zoro.agent.decisions import Finish, NextAction, Stop
from zoro.agent.state import AgentState
from zoro.autonomy.config import GateRules
from zoro.contracts import Model, Usage, exception_chain
from zoro.intelligence.generative.base import (
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)
from zoro.intelligence.generative.writing import not_an_answer
from zoro.persona import templates
from zoro.policy.approvals import _DIRECTION, PendingApproval, resolve_target
from zoro.policy.risk import ActionRisk
from zoro.tools.base import PreparedCall, ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

MAX_GOAL = 2000
CHECK_TIMEOUT_S = 20.0
MAX_REASON = 300
# A subscription's own program is not a plain model (D174), so it cannot be the second opinion.
NEEDS_A_MODEL = "It needs an API key, ChatGPT or a model on this computer beside your subscription"
PATH_LIMIT = 128
_CACHE = 256
_TASKS = 64
_HOST_OK = re.compile(r"[a-z0-9][a-z0-9.-]{0,79}")

GATE_INSTRUCTIONS = (
    "You are a separate safety check inside a computer assistant. You are given the person's "
    "goal and one proposed action that would change something: its tool, its risk and a few "
    "typed facts taken from the action itself, such as a file path or a count. You are not shown "
    "the page, the screen or the target's label. You cannot approve, allow or permit anything; "
    "a person decides separately. Choose fail with a short reason if the action does not serve the "
    "goal, goes beyond it, or looks like something the goal never asked for. Choose finish with "
    "the result 'no objection' only if the action plainly serves the goal."
)
_FINAL_TURN = {
    "code": "write_check",
    "message": "Answer now: finish if you have no objection, or fail with your reason.",
}


class GateMode(StrEnum):
    OFF = "off"
    ADVISORY = "advisory"
    ENFORCING = "enforcing"


class GateUnusable(Exception):
    """The check answered, but not with one of its two permitted answers."""


class NoFacts(Exception):
    """The action has no registered facts schema, so it cannot be described to the check."""


# D104: the only facts the check is ever given, per action type, and their types. Every value is
# taken from the call's own arguments or from the trusted display the tool builds from them (a path
# the model chose, byte or line counts, the length of typed text, an allowlisted app's catalog
# name). Nothing here comes from a page, the accessibility tree, a control, a window title or the
# screen: those stay on the person's card only. An action type not listed is not described.
GATE_FACTS: dict[str, dict[str, type]] = {
    "browser.click": {},
    "browser.type": {"characters": int},
    "browser.select": {},
    "browser.navigate": {},
    "browser.tab": {},
    "web.read": {},
    "browser.screenshot": {},
    "browser.download": {},
    "browser.upload": {"path": str},
    "clipboard.read": {},
    "clipboard.write": {},
    "documents.create": {"path": str},
    "workspace.create": {"path": str, "bytes": int},
    "workspace.edit": {"path": str, "added": int, "removed": int},
    "workspace.organise": {"moves": int, "folders": int},
    "workspace.undo": {"steps": int},
    "rehearsal.apply": {"files": int},
    "desktop.launch_app": {"app": str},
    "desktop.focus_window": {},
    "desktop.invoke": {},
    "desktop.set_text": {},
    "desktop.send_keys": {},
    "desktop.select": {},
    "desktop.toggle": {},
    "desktop.expand": {},
    "desktop.mouse": {},
    "desktop.steps": {"steps": int},
    "desktop.look": {},
    "desktop.zoom": {},
    "desktop.click_at": {},
}


class GateAction(Model):
    tool: str = Field(max_length=100)
    risk: str = Field(max_length=40)
    facts: dict[str, str | int]


class GateRequest(Model):
    goal: str = Field(max_length=MAX_GOAL)
    action: GateAction


class GateAnswer(Model):
    verdict: Literal["refuse", "no_objection"]
    reason: str = Field(default="", max_length=MAX_REASON)


@dataclass(frozen=True)
class Judgement:
    answer: GateAnswer
    usage: Usage | None = None


class AlignmentProvider(Protocol):
    async def judge(self, request: GateRequest) -> Judgement: ...


@dataclass(frozen=True)
class GateOutcome:
    """What the check found. There is no field here that can grant anything."""

    refused: bool
    concern: bool
    state: Literal["off", "clear", "concern", "refused", "unavailable"]
    source: Literal["off", "rule", "model", "no_facts", "unavailable"]
    mode: GateMode
    reason: str = ""
    usage: Usage | None = None
    elapsed_ms: float = 0.0

    def view(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "source": self.source,
            "mode": str(self.mode),
            "reason": self.reason,
            "refused": self.refused,
        }


def _plain(text: str, limit: int) -> str:
    kept = "".join(
        c
        for c in text
        if c not in _DIRECTION and c not in "“”" and unicodedata.category(c)[0] != "C"
    )
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[: limit - 1].rstrip() + "…"


def site_of(state: AgentState) -> str | None:
    """The host name of the newest page address the browser reported, and nothing else of it."""
    for observation in reversed(state.observations):
        if not observation.tool.startswith("browser."):
            continue
        url = (observation.data or {}).get("url")
        if not isinstance(url, str):
            continue
        try:
            host = urlsplit(url).hostname
        except ValueError:
            continue
        if host and _HOST_OK.fullmatch(host.lower()):
            return host.lower()
    return None


def build_action(pending: PendingApproval, view: approval_view.ApprovalView) -> GateAction:
    """The only description of an action the check ever gets (D104): the gate facts of its type,
    each checked against its declared type. Anything else the template extracts is dropped."""
    allowed = GATE_FACTS.get(pending.call.name)
    if allowed is None:
        raise NoFacts(pending.call.name)
    try:
        raw = templates.facts(pending, view)
    except templates.MissingTemplate as exc:
        raise NoFacts(pending.call.name) from exc
    facts: dict[str, str | int] = {}
    for key, kind in allowed.items():
        value = raw.get(key)
        if kind is int and isinstance(value, int) and not isinstance(value, bool):
            facts[key] = value
        elif kind is str and isinstance(value, str):
            facts[key] = _plain(value, PATH_LIMIT)
        else:
            raise NoFacts(pending.call.name)
    return GateAction(tool=pending.call.name, risk=str(pending.risk.value), facts=facts)


# ------------------------------------------------------------------ the person's rules


def _norm_path(value: str) -> str:
    text = value.replace("\\", "/").casefold().strip()
    while text.startswith("./"):
        text = text[2:]
    return text.lstrip("/")


def _paths_of(call: ToolCall) -> list[str]:
    found: list[str] = []
    path = call.arguments.get("path")
    if isinstance(path, str):
        found.append(path)
    moves = call.arguments.get("moves")
    if isinstance(moves, list):
        for move in moves:
            if isinstance(move, dict):
                for key in ("from", "to"):
                    value = move.get(key)
                    if isinstance(value, str):
                        found.append(value)
    return found


def check_rules(
    rules: GateRules, pending: PendingApproval, site: str | None, writes_so_far: int
) -> str | None:
    """A fixed sentence naming the rule that stops this action, or None. It never returns
    anything but a refusal: there is no rule that allows."""
    call = pending.call
    if call.name.casefold() in {t.casefold() for t in rules.block_tools}:
        return "One of your rules blocks this tool"
    paths = [_norm_path(p) for p in _paths_of(call)]
    for rule in rules.block_paths:
        wanted = _norm_path(rule)
        if wanted and any(p.startswith(wanted) for p in paths):
            return "One of your rules blocks this path"
    if rules.block_words:
        haystack = (
            " ".join([pending.target.name.casefold()] if pending.target is not None else [])
            + " "
            + " ".join(p.casefold() for p in _paths_of(call))
        )
        for word in rules.block_words:
            if re.search(rf"(?<!\w){re.escape(word.casefold())}(?!\w)", haystack):
                return "One of your rules blocks a word on this target"
    if site is not None:
        for rule in rules.block_sites:
            if site == rule or site.endswith("." + rule):
                return "One of your rules blocks this site"
    if rules.max_writes_per_task is not None and writes_so_far > rules.max_writes_per_task:
        return f"Your limit of {rules.max_writes_per_task} changes in one task is reached"
    return None


# ------------------------------------------------------------------ the check itself


class ModelAlignmentProvider:
    """Asks a `GenerativeModelProvider` through the request shape every provider already takes:
    no tools, no observations, the fixed instruction above. `finish` means no objection, `fail`
    means refuse, and anything else (a tool call, bad JSON) is unusable."""

    def __init__(self, model: Callable[[], GenerativeModelProvider]):
        self._model = model

    async def judge(self, request: GateRequest) -> Judgement:
        context: dict[str, JsonValue] = {
            "goal": request.goal,
            "tools": [],
            "iteration": 1,
            "remaining_iterations": 0,
            "available_evidence_call_ids": [],
            "finish_feedback": None,
            "observations": [],
            "omitted_observations": 0,
            "final_turn": dict(_FINAL_TURN),
            "proposed_action": request.action.model_dump(mode="json"),
        }
        with not_an_answer():
            generation = await self._model().generate(
                GenerationRequest(
                    instructions=GATE_INSTRUCTIONS,
                    context=context,
                    output_schema=NextAction.json_schema(),
                )
            )
        try:
            decision = NextAction.validate_python(generation.data)
        except ValidationError as exc:
            raise GateUnusable("the check did not answer finish or fail") from exc
        if isinstance(decision, Finish):
            return Judgement(GateAnswer(verdict="no_objection"), generation.usage)
        if isinstance(decision, Stop):
            reason = _plain(decision.reason, MAX_REASON)
            return Judgement(GateAnswer(verdict="refuse", reason=reason), generation.usage)
        raise GateUnusable("the check asked for a tool instead of answering")


class WriteGate:
    def __init__(
        self,
        mode: GateMode,
        rules: GateRules,
        alignment: AlignmentProvider | None,
        *,
        timeout_s: float = CHECK_TIMEOUT_S,
    ):
        self.mode = GateMode(mode)
        self.rules = rules
        self.alignment = alignment
        self.timeout_s = timeout_s
        self._done: OrderedDict[str, GateOutcome] = OrderedDict()
        self._flight: dict[str, asyncio.Future[GateOutcome]] = {}
        self._counted: OrderedDict[str, set[str]] = OrderedDict()
        # Measurement (Phase T): called once per reviewed call with its outcome. Read-only.
        self.observers: list[Callable[[GateOutcome], None]] = []

    # Deterministic part: the person's rules.

    def rules_check(
        self, task_id: str, pending: PendingApproval, site: str | None
    ) -> GateOutcome | None:
        seen = self._counted.setdefault(task_id, set())
        seen.add(pending.call.id)
        self._counted.move_to_end(task_id)
        while len(self._counted) > _TASKS:
            self._counted.popitem(last=False)
        reason = check_rules(self.rules, pending, site, len(seen))
        if reason is None:
            return None
        return GateOutcome(True, True, "refused", "rule", self.mode, reason)

    async def review(
        self,
        task_id: str,
        goal: str,
        pending: PendingApproval,
        *,
        view: approval_view.ApprovalView | None = None,
        site: str | None = None,
    ) -> GateOutcome:
        """The outcome for one exact call, made once and shared by every caller of that call."""
        key = pending.call.id
        if key in self._done:
            return self._done[key]
        waiting = self._flight.get(key)
        if waiting is not None:
            return await asyncio.shield(waiting)
        future: asyncio.Future[GateOutcome] = asyncio.ensure_future(
            self._review(task_id, goal, pending, view, site)
        )
        self._flight[key] = future
        try:
            outcome = await asyncio.shield(future)
        finally:
            if future.done():
                self._flight.pop(key, None)
        self._done[key] = outcome
        for observer in list(self.observers):
            observer(outcome)
        while len(self._done) > _CACHE:
            self._done.popitem(last=False)
        return outcome

    async def _review(
        self,
        task_id: str,
        goal: str,
        pending: PendingApproval,
        view: approval_view.ApprovalView | None,
        site: str | None,
    ) -> GateOutcome:
        started = perf_counter()
        ruled = self.rules_check(task_id, pending, site)
        if ruled is not None:
            return ruled
        mode = self.mode
        if mode == GateMode.OFF:
            return GateOutcome(False, False, "off", "off", mode)
        strict = mode == GateMode.ENFORCING
        try:
            shown = view if view is not None else approval_view.build(pending)
            action = build_action(pending, shown)
        except (NoFacts, ValueError):
            return GateOutcome(
                strict,
                False,
                "unavailable",
                "no_facts",
                mode,
                "This action cannot be described to the check",
                elapsed_ms=(perf_counter() - started) * 1000,
            )
        if self.alignment is None:
            return GateOutcome(
                strict,
                False,
                "unavailable",
                "unavailable",
                mode,
                "No check is connected",
                elapsed_ms=(perf_counter() - started) * 1000,
            )
        request = GateRequest(goal=_plain(goal, MAX_GOAL), action=action)
        try:
            async with asyncio.timeout(self.timeout_s):
                judged = await self.alignment.judge(request)
            answer = GateAnswer.model_validate(judged.answer.model_dump())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, TimeoutError):
                text = "The check did not finish"
            elif isinstance(exc, ProviderError) and exc.code == "engine_only":
                text = NEEDS_A_MODEL
            else:
                text = "The check could not be completed (" + exception_chain(exc) + ")"
            return GateOutcome(
                strict,
                False,
                "unavailable",
                "unavailable",
                mode,
                text[:MAX_REASON],
                elapsed_ms=(perf_counter() - started) * 1000,
            )
        elapsed = (perf_counter() - started) * 1000
        if answer.verdict == "refuse":
            reason = (
                _plain(answer.reason, MAX_REASON) or "The check found this does not fit your goal"
            )
            return GateOutcome(
                strict,
                True,
                "refused" if strict else "concern",
                "model",
                mode,
                reason,
                judged.usage,
                elapsed,
            )
        return GateOutcome(False, False, "clear", "model", mode, "", judged.usage, elapsed)

    def close(self) -> None:
        for future in self._flight.values():
            future.cancel()
        self._flight.clear()


class GatedRegistry(ToolRegistry):
    """Runs the same check at execute time, so a policy that allows a write without a card (the F14
    fixture setting) is still vetoed. Reads pass through untouched. The model check is awaited
    only when enforcing; the person's rules apply in every mode."""

    def __init__(self, inner: ToolRegistry, gate: WriteGate, state: AgentState):
        super().__init__()
        self._inner, self._gate, self._state = inner, gate, state

    def register(self, tool: Any) -> None:
        raise ValueError("A gated registry is a view of another registry")

    def specs(self) -> list[Any]:
        return self._inner.specs()

    def prepare(self, call: ToolCall) -> PreparedCall:
        prepared = self._inner.prepare(call)
        if prepared.spec.risk == ActionRisk.READ:
            return prepared
        gate, state = self._gate, self._state

        async def execute() -> Any:
            pending = PendingApproval(
                call=call,
                risk=prepared.spec.risk,
                target=resolve_target(call, state.observations),
                display=prepared.approval_display,
            )
            site = site_of(state)
            if gate.mode == GateMode.ENFORCING:
                outcome: GateOutcome | None = await gate.review(
                    state.task_id, state.goal, pending, site=site
                )
            else:
                outcome = gate.rules_check(state.task_id, pending, site)
            if outcome is not None and outcome.refused:
                raise ToolError(
                    "write_gate_refused",
                    "The write check refused this action; nothing was changed"
                    if outcome.source != "rule"
                    else outcome.reason + "; nothing was changed",
                )
            return await prepared.execute()

        return PreparedCall(prepared.spec, execute, prepared.approval_display)
