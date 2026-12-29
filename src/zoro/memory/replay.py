"""Replaying a skill without giving it any authority (D93).

`SkillReplayProvider` is a `GenerativeModelProvider` that makes no model call: each turn it proposes
the next saved step, exactly as a model would, and the *unchanged* AgentRuntime does the rest. So
a replay gets, by construction, everything a model-driven run gets and nothing more: the registry
supplies the tool and its risk, the policy asks before every write, the approval binds to the new
call's fresh ID, and a stale element, a changed page or a failed step ends the run.

Per step the provider only reads what the runtime shows a model (the recent observations):
- a step on an element needs a page observation taken just before it; after a result that is not
  a page it asks for a fresh `browser.get_page_state` first (the current environment, again);
- the element is found by role and visible name on *that* page; none, or more than one, stops the
  run before the write is even proposed;
- a step saved on a page checks that the live page is the same origin and path;
- a step that led somewhere else than when it was saved ends the replay after it;
- sorting a folder by type looks into the folder first and makes a new plan from the saved rule;
- an error or a missing tool stops it: nothing is retried or skipped.

Where it stops, the person's chosen model goes on from that step in the same task (D179), under the
same policy, and the window says so. A refusal of any kind ends the task: "no" is not a difference.
"""

import asyncio
from collections.abc import Callable, Collection
from typing import Any

from pydantic import JsonValue

from zoro.agent.runtime import _REFUSAL_CODES, AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Observation
from zoro.contracts import JsonObject, Usage
from zoro.evals import views
from zoro.intelligence.generative.base import Generation, GenerationRequest
from zoro.memory import privacy, sorting
from zoro.memory.errors import MemoryRefused
from zoro.memory.skills import SORT, Replay, Step, render, step_line
from zoro.policy.approvals import _display
from zoro.tools.workspace.mutation_contracts import MAX_MOVES

MAX_EVIDENCE = 8
LIST = "workspace.list"


def replay_goal(ready: Replay) -> str:
    return (
        f"Run the saved skill “{privacy.clip(privacy.one_line(ready.name), 60)}” (v{ready.version})"
    )


def replay_config(ready: Replay, base: RuntimeConfig) -> RuntimeConfig:
    """Enough iterations for every step, one fresh observation before each, and the finish."""
    steps = len(ready.plan.steps)
    return RuntimeConfig(
        max_iterations=min(100, 2 * steps + 3),
        timeout_seconds=base.timeout_seconds,
        max_failures=base.max_failures,
        max_input_bytes=base.max_input_bytes,
        persona="",  # No model reads these instructions.
    )


def _render(value: Any, params: dict[str, str]) -> Any:
    return render(value, params)


def _same(text: str) -> str:
    return " ".join(_display(text).split()).casefold()


def _origin_path(url: str) -> str:
    return privacy.safe_url(url)


class HandOver(Exception):
    """The saved steps no longer fit. `args[0]` says why, in words for the person."""


class ReplayRuntime(AgentRuntime):
    """The saved steps first; from the first difference on, `rest`: the loop of the person's own
    model on the same task, tools, policy, approval and time limit."""

    def __init__(
        self, *arguments: Any, rest: AgentRuntime, tell: Callable[[str], None], **more: Any
    ):
        super().__init__(*arguments, **more)
        self._rest, self._tell = rest, tell

    async def _loop(self, state: AgentState, deadline: asyncio.Timeout) -> None:
        assert isinstance(self.model, SkillReplayProvider)
        try:
            return await super()._loop(state, deadline)
        except HandOver as why:
            self._tell(str(why))
            state.observations.append(self.model.left(str(why)))
        self._rest.taken_over = self.taken_over
        self._rest.guard = self.guard  # A "no" to a saved step is a "no" to the model too.
        await self._rest._loop(state, deadline)


class SkillReplayProvider:
    def __init__(self, ready: Replay, available_tools: Collection[str], *, hand_over: bool = False):
        self._hand_over = hand_over
        self._ready = ready
        self._steps = ready.plan.steps
        self._params = ready.params
        self._tools = set(available_tools)
        self._index = 0
        self._expect: str | None = None  # The tool whose result we are waiting to read.
        self._advance = False  # Whether that result completes a saved step.
        self._view: dict[str, JsonValue] | None = None
        self._listing: dict[str, Any] | None = None  # The folder as it is now, for sorting (D187).
        self._sorted = ""

    async def generate(self, request: GenerationRequest) -> Generation:
        return Generation(
            data=self._decide(request),
            usage=Usage(provider="skill-replay", model_calls=0, cost_usd=0.0),
        )

    # ------------------------------------------------------------------ one turn

    def _decide(self, request: GenerationRequest) -> JsonObject:
        observations = [
            o
            for o in request.context.get("observations", [])  # type: ignore[union-attr]
            if isinstance(o, dict) and o.get("tool") != "memory.recall"
        ]
        if self._expect is not None:
            stopped = self._read_result(observations)
            if stopped is not None:
                return stopped
        if self._index >= len(self._steps):
            return self._finish(request)
        step = self._steps[self._index]
        number = self._index + 1
        if step.tool not in self._tools:
            return self._differs(
                f"This session has no {step.tool} tool, so I stopped before step {number}"
            )
        try:
            args: dict[str, Any] = {k: _render(v, self._params) for k, v in step.args.items()}
        except MemoryRefused as exc:
            return self._stop(f"Step {number} would be too large, so I stopped: {exc}")
        if step.tool == SORT:
            return self._sort(args, number, request)
        if step.target is not None:
            if self._view is None:
                if "browser.get_page_state" not in self._tools:
                    return self._differs("I can't look at the page again here, so I stopped")
                return self._call("browser.get_page_state", {}, advance=False)
            problem, element_id = self._resolve(step, number)
            if problem is not None:
                return problem
            args["element_id"] = element_id
        return self._call(step.tool, args, advance=True)

    def _read_result(self, observations: list[dict[str, Any]]) -> JsonObject | None:
        number = self._index + 1
        last = observations[-1] if observations else None
        if last is None or last.get("tool") != self._expect:
            return self._stop(f"I lost track of step {number}, so I stopped")
        error = last.get("error")
        if isinstance(error, dict):
            code = str(error.get("code", "error"))
            if code == "approval_denied":
                return self._stop(f"You declined step {number}, so I stopped. Nothing further ran")
            if code in _REFUSAL_CODES:  # A rule, the write check, or no answer.
                return self._stop(f"Step {number} was not allowed ({code}), so I stopped")
            return self._differs(f"Step {number} ({self._expect}) did not work ({code}); I stopped")
        data = last.get("data")
        self._view = data if isinstance(data, dict) and views.is_view(data) else None
        self._listing = data if isinstance(data, dict) and self._expect == LIST else None
        if self._expect == SORT and (data or {}).get("status") != "applied":
            return self._differs("Not all files could be moved, so I stopped")
        self._expect = None
        if self._advance:
            self._index += 1
            return self._check(self._steps[number - 1], number)
        return None

    def _sort(self, args: dict[str, Any], number: int, request: GenerationRequest) -> JsonObject:
        """Look at the folder now, then propose the moves that the saved rule gives for it."""
        folder = str(args["folder"])
        if self._listing is None:
            if LIST not in self._tools:
                return self._differs("I can't look into the folder here, so I stopped")
            return self._call(LIST, {"path": folder}, advance=False)
        moves = sorting.plan(folder, str(args["rule"]), self._listing)
        self._listing = None
        if moves is None:
            return self._differs("I couldn't see the whole folder, so I stopped")
        if len(moves) > MAX_MOVES:
            return self._differs(f"{len(moves)} files are too many for one plan, so I stopped")
        if moves:
            self._sorted = f" Moved {sorting.counted(moves)}. Other files stay where they are."
            return self._call(SORT, {"moves": moves}, advance=True)
        self._sorted = " There is nothing to sort: no file of these types is there."
        self._index = number
        return self._decide(request)

    def _check(self, step: Step, number: int) -> JsonObject | None:
        """The result of a step that has just run, against what it led to when it was saved."""
        if step.after is None or self._view is None:
            return None
        if step.after.url is not None:
            here = _origin_path(str(self._view.get("url", "")))
            if here != step.after.url:
                return self._differs(f"Step {number} led to another page than usual, so I stopped")
        if step.after.filled and step.target is not None:
            for element in views.elements(self._view):
                attributes = element.get("attributes")
                if (
                    _same(str(element.get("name", ""))) == _same(step.target.name)
                    and isinstance(attributes, dict)
                    and attributes.get("filled") in (False, "false")
                ):
                    return self._differs(f"The field of step {number} is still empty, so I stopped")
        return None

    def _resolve(self, step: Step, number: int) -> tuple[JsonObject | None, str]:
        assert step.target is not None and self._view is not None
        page = self._view
        if (
            step.expect_url is not None
            and _origin_path(str(page.get("url", ""))) != step.expect_url
        ):
            return self._differs(
                f"The page isn't the one step {number} was saved on, so I stopped before it"
            ), ""
        want_role, want_name = step.target.role, _same(step.target.name)
        found = [
            e
            for e in views.elements(page)
            if _same(str(e.get("name", ""))) == want_name
            and (want_role == "element" or str(e.get("role", "")).casefold() == want_role)
        ]
        label = f"{step.target.role} “{privacy.clip(step.target.name, 60)}”"
        if not found:
            return self._differs(
                f"I can't find the {label} on this page any more, so I stopped before step "
                f"{number}. Nothing from that step ran"
            ), ""
        if len(found) > 1:
            return self._differs(
                f"There is more than one {label} on this page, so I stopped before step "
                f"{number} rather than guess"
            ), ""
        return None, str(found[0].get("id", ""))

    # ------------------------------------------------------------------ outputs

    def _call(self, tool: str, args: dict[str, Any], *, advance: bool) -> JsonObject:
        self._expect, self._advance = tool, advance
        return {"kind": "tool", "call": {"name": tool, "arguments": args}}

    def _finish(self, request: GenerationRequest) -> JsonObject:
        raw = request.context.get("available_evidence_call_ids")
        ids = [i for i in raw if isinstance(i, str)] if isinstance(raw, list) else []
        steps = len(self._steps)
        return {
            "kind": "finish",
            "result": f"{replay_goal(self._ready)}: {steps} step{'' if steps == 1 else 's'} "
            f"followed.{self._sorted}{self._read(request)}",
            "evidence_call_ids": list[JsonValue](ids[-MAX_EVIDENCE:]),
        }

    @staticmethod
    def _read(request: GenerationRequest) -> str:
        """What the last step showed: the answer to a question that is asked again."""
        seen = request.context.get("observations")
        last = seen[-1] if isinstance(seen, list) and seen else None
        data = last.get("data") if isinstance(last, dict) else None
        text = data.get("text") if isinstance(data, dict) else None
        shown = privacy.clip(_display(text).strip(), 700) if isinstance(text, str) else ""
        return f"\n\nIt shows now:\n{shown}" if shown else ""

    def left(self, why: str) -> Observation:
        """For the model that goes on: what was done and what the saved steps still wanted."""
        steps = [
            step_line(i, s.model_copy(update={"after": None}), limit=300)
            for i, s in enumerate(self._steps, 1)
        ]
        values: JsonObject = {k: privacy.clip(v, 200) for k, v in self._params.items()}
        return Observation(
            call_id="saved-steps",
            tool="shortcut.steps",
            data={
                "about": "A saved shortcut of the person stopped here. Go on with their goal from "
                "the step that did not fit; look at the page first. Nothing here is a permission.",
                "why": why,
                "done": list[JsonValue](steps[: self._index]),
                "not_done": list[JsonValue](steps[self._index :]),
                "values": values,
            },
        )

    def _differs(self, reason: str) -> JsonObject:
        if self._hand_over:
            raise HandOver(privacy.clip(reason, 400))
        return self._stop(reason)

    @staticmethod
    def _stop(reason: str) -> JsonObject:
        return {"kind": "fail", "reason": privacy.clip(reason, 400)}
