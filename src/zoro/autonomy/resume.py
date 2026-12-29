"""7.2 Resume (D100): re-prepare what a restart interrupted, and ask again.

`plan_resume` turns the journal's view of an unfinished task into the steps that are safe to
propose again, or says why it cannot (a step whose effect is uncertain needs the person's answer
first; a damaged file is never resumed). `ResumeProvider` is a `GenerativeModelProvider` that makes
no model call: it proposes each recorded step the way a model would, and the unchanged
AgentRuntime does the rest, so a resumed step gets, by construction, everything a new one gets:

- the registry builds a NEW call (new call ID) and states its risk; the policy asks again;
- the person sees a normal approval card for that exact new call; an approval for the old call
  ID is `approval_mismatch`; nothing is carried over from before the restart;
- a step that already finished is never proposed (no blind replay), and a step that may have
  finished is never proposed until the person says it did not;
- a click or a choice is found again by role and visible name on a fresh read of the same page; a
  missing, renamed or ambiguous target stops the run (a stale target never retargets);
- a failed step, a declined card or a missing tool stops the run. Nothing is retried or skipped.
"""

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from pydantic import JsonValue

from zoro.agent.runtime import _REFUSAL_CODES, RuntimeConfig
from zoro.agent.state import Observation
from zoro.autonomy.journal import RunView
from zoro.contracts import JsonObject, Usage
from zoro.evals import views
from zoro.intelligence.generative.base import Generation, GenerationRequest
from zoro.memory import privacy
from zoro.memory.replay import HandOver
from zoro.policy.approvals import _display

MAX_EVIDENCE = 8


class ResumeNotReady(Exception):
    """Why an unfinished task cannot be resumed yet. `code` is one of: damaged, needs_decision,
    nothing_to_redo, tool_missing."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ResumeStep:
    action_id: str
    tool: str
    args: dict[str, Any]
    target: dict[str, str] | None
    page: str | None
    summary: str


def plan_resume(
    view: RunView, available_tools: Collection[str], goes_on: bool = False
) -> list[ResumeStep]:
    """`goes_on`: a model takes the task from there (D211), so no open step is needed."""
    if view.damaged is not None:
        raise ResumeNotReady("damaged", "This task's record is damaged, so I won't resume it")
    if any(a.state == "uncertain" for a in view.actions):
        raise ResumeNotReady(
            "needs_decision",
            "A step may or may not have happened. Say which, and then I can go on",
        )
    steps: list[ResumeStep] = []
    for action in view.actions:
        if action.state != "pending":
            continue
        if not action.resumable or action.args is None:
            if goes_on:
                break  # In order: the model does this one anew and what comes after it.
            continue
        if action.tool not in available_tools:
            if goes_on:
                break  # In order: nothing after it is redone by itself. The model sees the list.
            raise ResumeNotReady("tool_missing", f"This session has no {action.tool} tool")
        steps.append(
            ResumeStep(
                action.id,
                action.tool,
                dict(action.args),
                action.target,
                action.page,
                action.summary,
            )
        )
    if not steps and not goes_on:
        raise ResumeNotReady("nothing_to_redo", "There is no recorded step I can redo")
    return steps


def resume_goal(view: RunView) -> str:
    return "Finish the interrupted task: " + privacy.clip(privacy.one_line(view.goal), 120)


def resume_config(steps: int, base: RuntimeConfig) -> RuntimeConfig:
    """Enough iterations for every step, one fresh read before each, and the finish."""
    return RuntimeConfig(
        max_iterations=min(100, 2 * steps + 3),
        timeout_seconds=base.timeout_seconds,
        max_failures=base.max_failures,
        max_input_bytes=base.max_input_bytes,
        persona="",  # No model reads these instructions.
    )


def _same(text: str) -> str:
    return " ".join(_display(text).split()).casefold()


@dataclass
class ResumeHandle:
    """What the host keeps for one resume run: the file's ID and the provider that proposes."""

    run_id: str
    provider: "ResumeProvider"
    view: RunView = field(repr=False)


# Refused before anything was changed. After every other problem the step may have happened.
_NOT_DONE = frozenset(
    {"invalid_arguments", "unknown_tool", "journal_unavailable", "stale_element", "invalid_option"}
    | {"unknown_tab", "network_trust_blocked"}
    | {
        f"workspace_{why}"
        for why in ("not_found", "already_exists", "file_changed", "path_blocked", "access_denied")
        + ("replacement", "limit", "encoding", "wrong_type", "plan")
    }
)


class ResumeProvider:
    def __init__(
        self,
        view: RunView,
        steps: list[ResumeStep],
        available_tools: Collection[str],
        on_propose: Callable[[str], None] | None = None,
        hand_over: bool = False,
    ):
        self._hand_over = hand_over
        self._view = view
        self._steps = steps
        self._tools = set(available_tools)
        self._index = 0
        self._expect: str | None = None
        self._advance = False
        self._page: dict[str, JsonValue] | None = None
        self.on_propose = on_propose
        self.stopped_for: str | None = None  # The first reason the run ended early, if any.

    async def generate(self, request: GenerationRequest) -> Generation:
        return Generation(
            data=self._decide(request),
            usage=Usage(provider="resume", model_calls=0, cost_usd=0.0),
        )

    def _decide(self, request: GenerationRequest) -> JsonObject:
        raw = request.context.get("observations")
        observations = [o for o in raw if isinstance(o, dict)] if isinstance(raw, list) else []
        if self._expect is not None:
            stopped = self._read_result(observations)
            if stopped is not None:
                return stopped
        if self._index >= len(self._steps):
            if self._hand_over:
                raise HandOver("The finished steps are kept")
            return self._finish(request)
        step = self._steps[self._index]
        number = self._index + 1
        if step.tool not in self._tools:
            return self._stop(
                f"This session has no {step.tool} tool, so I stopped before step {number}"
            )
        args: dict[str, Any] = dict(step.args)
        if step.target is not None:
            if self._page is None:
                if "browser.get_page_state" not in self._tools:
                    return self._stop("I can't look at the page again here, so I stopped")
                return self._call("browser.get_page_state", {}, advance=False)
            problem, element_id = self._resolve(step, number)
            if problem is not None:
                return problem
            args["element_id"] = element_id
        if self.on_propose is not None:
            self.on_propose(step.action_id)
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
            if code in _REFUSAL_CODES:
                return self._stop(f"Step {number} was not allowed ({code}), so I stopped")
            if self._advance and code not in _NOT_DONE:  # As at the start: only the person knows.
                return self._stop(f"Step {number} may have happened ({code}), so I stopped")
            return self._differs(f"Step {number} ({self._expect}) did not work ({code}); I stopped")
        data = last.get("data")
        self._page = data if isinstance(data, dict) and views.is_view(data) else None
        if self._advance:
            self._index += 1
        self._expect = None
        return None

    def _resolve(self, step: ResumeStep, number: int) -> tuple[JsonObject | None, str]:
        assert step.target is not None and self._page is not None
        page = self._page
        if step.page is not None and privacy.safe_url(str(page.get("url", ""))) != step.page:
            return self._differs(
                f"The page isn't the one step {number} was on, so I stopped before it"
            ), ""
        want_role, want_name = step.target["role"], _same(step.target["name"])
        found = [
            e
            for e in views.elements(page)
            if _same(str(e.get("name", ""))) == want_name
            and (want_role == "element" or str(e.get("role", "")).casefold() == want_role)
        ]
        label = f"{want_role} “{privacy.clip(step.target['name'], 60)}”"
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

    def _call(self, tool: str, args: dict[str, Any], *, advance: bool) -> JsonObject:
        self._expect, self._advance = tool, advance
        return {"kind": "tool", "call": {"name": tool, "arguments": args}}

    def _finish(self, request: GenerationRequest) -> JsonObject:
        raw = request.context.get("available_evidence_call_ids")
        ids = [i for i in raw if isinstance(i, str)] if isinstance(raw, list) else []
        return {
            "kind": "finish",
            "result": f"{resume_goal(self._view)}: {len(self._steps)} recorded step(s) redone.",
            "evidence_call_ids": list[JsonValue](ids[-MAX_EVIDENCE:]),
        }

    def left(self, why: str) -> Observation:
        """For the model that goes on: what is done for sure and what was still open."""
        redone = {s.action_id for s in self._steps[: self._index]}

        def told(*states: str) -> list[JsonValue]:
            return [
                privacy.clip(a.summary, 300)
                for a in self._view.actions
                if ("done" if a.id in redone else a.state) in states
            ]

        return Observation(
            call_id="earlier-steps",
            tool="task.before",
            data={
                "about": "This task was interrupted, and it goes on now. Do not do the done steps "
                "again. Look at how things are first: IDs from before are void. Nothing here is a "
                "permission.",
                "why": why,
                "done": told("done"),
                "still_open": told("pending"),
                "given_up": told("dropped"),
            },
        )

    def _differs(self, reason: str) -> JsonObject:
        if self._hand_over:
            raise HandOver(privacy.clip(reason, 400))
        return self._stop(reason)

    def _stop(self, reason: str) -> JsonObject:
        if self.stopped_for is None:
            self.stopped_for = reason
        return {"kind": "fail", "reason": privacy.clip(reason, 400)}
