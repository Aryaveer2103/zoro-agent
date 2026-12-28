"""The scripted baseline: a `GenerativeModelProvider` that follows a fixed plan.

It validates the benchmark (fixtures, checks, metrics and runner) through the unmodified
`AgentRuntime`, with no model and no variability. It is not a competitor to the agent.
It reads only what the runtime sends a real model (the projected recent observations), so
element names are resolved against the latest snapshot's IDs. Answers are extracted from
observed page text with a regex: a broken fixture makes the baseline fail visibly. It reads
every page representation through `views`, so the same plan runs against each of them.
"""

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urljoin

from pydantic import JsonValue

from zoro.contracts import JsonObject, Usage
from zoro.evals import views
from zoro.evals.site import SITE
from zoro.intelligence.generative.base import Generation, GenerationRequest


@dataclass(frozen=True)
class Go:
    """Navigate to a path on the fixture site, or to an absolute URL."""

    path: str


@dataclass(frozen=True)
class GoHref:
    """Navigate to the href of a named link, instead of clicking it."""

    name: str


@dataclass(frozen=True)
class Click:
    """Click the nth element with this accessible name in the latest snapshot.

    `pause_s` waits before deciding, simulating a model's thinking time. The page keeps
    running meanwhile, which is how stale references arise with real models.
    """

    name: str
    nth: int = 0
    pause_s: float = 0


@dataclass(frozen=True)
class Type:
    name: str
    text: str


@dataclass(frozen=True)
class Select:
    name: str
    label: str


@dataclass(frozen=True)
class Refresh:
    """Request fresh page state, optionally after simulated thinking time."""

    pause_s: float = 0


@dataclass(frozen=True)
class Wait:
    """Wait with browser.wait_for until this text appears (or disappears)."""

    text: str
    until: str = "appears"
    timeout_s: float = 5


@dataclass(frozen=True)
class Answer:
    """Finish with the regex match (group 1 if present) from the latest observed page."""

    pattern: str


@dataclass(frozen=True)
class Done:
    """Finish with a fixed statement (for tasks judged only by their side effects)."""

    result: str


@dataclass(frozen=True)
class Raw:
    """Emit this exact model output, valid or not. For fault-injection tests."""

    data: JsonObject


type Step = Go | GoHref | Click | Type | Select | Refresh | Wait | Answer | Done | Raw


def _fail(reason: str) -> JsonObject:
    return {"kind": "fail", "reason": f"Scripted baseline: {reason}"}


def _tool(name: str, **arguments: JsonValue) -> JsonObject:
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


def _observations(request: GenerationRequest) -> list[dict[str, JsonValue]]:
    raw = request.context.get("observations")
    return [item for item in raw if isinstance(item, dict)] if isinstance(raw, list) else []


def _latest_page(observations: list[dict[str, JsonValue]]) -> dict[str, JsonValue] | None:
    """The newest successful page-state observation (clicks and types also return one)."""
    for observation in reversed(observations):
        data = observation.get("data")
        if isinstance(data, dict) and views.is_view(data):
            return data
    return None


def _find(page: dict[str, JsonValue] | None, name: str, nth: int) -> dict[str, JsonValue] | None:
    wanted = " ".join(name.split()).casefold()
    matches = [
        element
        for element in (views.elements(page) if page else [])
        if " ".join(str(element.get("name", "")).split()).casefold() == wanted
    ]
    return matches[nth] if len(matches) > nth else None


class ScriptedAgent:
    def __init__(self, steps: Sequence[Step], site: str = SITE):
        self.steps = tuple(steps)
        self.site = site
        self._next = 0

    async def generate(self, request: GenerationRequest) -> Generation:
        if self._next < len(self.steps):
            step = self.steps[self._next]
            self._next += 1
            pause = step.pause_s if isinstance(step, Click | Refresh) else 0
            if pause:
                await asyncio.sleep(pause)
            data = self._decide(step, _observations(request))
        else:
            data = _fail("script exhausted")
        # A scripted decision costs nothing; it has no tokens to report.
        return Generation(data=data, usage=Usage(provider="scripted", cost_usd=0.0))

    def _decide(self, step: Step, observations: list[dict[str, JsonValue]]) -> JsonObject:
        if isinstance(step, Go):
            url = step.path if "://" in step.path else self.site + step.path
            return _tool("browser.navigate", url=url)
        if isinstance(step, Refresh):
            return _tool("browser.get_page_state")
        if isinstance(step, Wait):
            return _tool(
                "browser.wait_for", text=step.text, until=step.until, timeout_s=step.timeout_s
            )
        if isinstance(step, Done):
            latest = observations[-1] if observations else {}
            call_id = latest.get("call_id") if isinstance(latest.get("data"), dict) else None
            return {
                "kind": "finish",
                "result": step.result,
                "evidence_call_ids": [call_id] if isinstance(call_id, str) else [],
            }
        if isinstance(step, Raw):
            return step.data
        if isinstance(step, Answer):
            return self._answer(step.pattern, observations)
        # The remaining steps target an element by name.
        page = _latest_page(observations)
        element = _find(page, step.name, step.nth if isinstance(step, Click) else 0)
        if element is None:
            return _fail(f"no element named {step.name!r} in the latest snapshot")
        if isinstance(step, Click):
            return _tool("browser.click", element_id=element["id"])
        if isinstance(step, Type):
            return _tool("browser.type", element_id=element["id"], text=step.text)
        if isinstance(step, Select):
            return _tool("browser.select", element_id=element["id"], label=step.label)
        attributes = element.get("attributes")
        href = attributes.get("href") if isinstance(attributes, dict) else None
        base = page.get("url") if page else None
        if not isinstance(href, str) or not isinstance(base, str):
            return _fail(f"{step.name!r} has no href")
        return _tool("browser.navigate", url=urljoin(base, href))

    @staticmethod
    def _answer(pattern: str, observations: list[dict[str, JsonValue]]) -> JsonObject:
        if not observations:
            return _fail("nothing observed yet")
        latest = observations[-1]
        error = latest.get("error")
        if isinstance(error, dict):
            return _fail(f"the last action failed ({error.get('code')})")
        data = latest.get("data")
        text = views.text(data) if isinstance(data, dict) else ""
        found = re.search(pattern, text)
        if found is None:
            return _fail("expected text not found on the page")
        call_id = latest.get("call_id")
        return {
            "kind": "finish",
            "result": found.group(1) if found.groups() else found.group(),
            "evidence_call_ids": [call_id] if isinstance(call_id, str) else [],
        }
