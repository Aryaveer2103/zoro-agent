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
- an error, a declined card or a missing tool stops the run: nothing is retried or skipped.
"""

from collections.abc import Collection
from typing import Any

from pydantic import JsonValue

from zoro.agent.runtime import RuntimeConfig
from zoro.contracts import JsonObject, Usage
from zoro.evals import views
from zoro.intelligence.generative.base import Generation, GenerationRequest
from zoro.memory import privacy
from zoro.memory.errors import MemoryRefused
from zoro.memory.skills import Replay, Step, render
from zoro.policy.approvals import _display

MAX_EVIDENCE = 8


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


class SkillReplayProvider:
    def __init__(self, ready: Replay, available_tools: Collection[str]):
        self._ready = ready
        self._steps = ready.plan.steps
        self._params = ready.params
        self._tools = set(available_tools)
        self._index = 0
        self._expect: str | None = None  # The tool whose result we are waiting to read.
        self._advance = False  # Whether that result completes a saved step.
        self._view: dict[str, JsonValue] | None = None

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
            return self._stop(
                f"This session has no {step.tool} tool, so I stopped before step {number}"
            )
        try:
            args: dict[str, Any] = {k: _render(v, self._params) for k, v in step.args.items()}
        except MemoryRefused as exc:
            return self._stop(f"Step {number} would be too large, so I stopped: {exc}")
        if step.target is not None:
            if self._view is None:
                if "browser.get_page_state" not in self._tools:
                    return self._stop("I can't look at the page again here, so I stopped")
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
            return self._stop(f"Step {number} ({self._expect}) did not work ({code}); I stopped")
        data = last.get("data")
        self._view = data if isinstance(data, dict) and views.is_view(data) else None
        if self._advance:
            self._index += 1
        self._expect = None
        return None

    def _resolve(self, step: Step, number: int) -> tuple[JsonObject | None, str]:
        assert step.target is not None and self._view is not None
        page = self._view
        if (
            step.expect_url is not None
            and _origin_path(str(page.get("url", ""))) != step.expect_url
        ):
            return self._stop(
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
            return self._stop(
                f"I can't find the {label} on this page any more, so I stopped before step "
                f"{number}. Nothing from that step ran"
            ), ""
        if len(found) > 1:
            return self._stop(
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
            "result": f"{replay_goal(self._ready)}: {steps} steps followed.",
            "evidence_call_ids": list[JsonValue](ids[-MAX_EVIDENCE:]),
        }

    @staticmethod
    def _stop(reason: str) -> JsonObject:
        return {"kind": "fail", "reason": privacy.clip(reason, 400)}
