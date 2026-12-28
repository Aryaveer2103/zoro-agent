"""Offline replay of recorded hosted Phase T model output (tests only; no model is called).

`ReplayModel` returns the recorded generations of one run, in order, through the unmodified
`AgentRuntime`. Recorded call IDs inside a generation (finish citations) are mapped to the IDs this
replay's runtime assigned to the same tool call, by position, because trusted code assigns IDs.
A recorded provider rejection (HTTP 400 `tool_use_failed`) is raised again as the adapter raised it.
When the recording runs out the model chooses `fail`, so a replay that diverged (for example after
a denial) ends without inventing model output.
"""

import json
from pathlib import Path
from typing import Any

from zoro.agent.state import AgentState
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.tools.base import ToolError
from zoro.tools.browser.page_state import InteractiveElement, PageState

FIXTURES = Path(__file__).parent / "fixtures" / "phase_t_hosted"


def load(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def provider_error(recorded: dict[str, Any]) -> ProviderError:
    return ProviderError(
        "invalid_model_output", f"Provider rejected model output (HTTP 400, {recorded['code']})"
    )


class ReplayModel:
    def __init__(self, run: dict[str, Any], state: AgentState | None = None):
        self.steps = list(run["steps"])
        self.recorded_ids = list(run.get("recorded_call_ids", []))
        self.state = state
        self.requests: list[Any] = []

    def _map(self, value: Any) -> Any:
        # Without the state (a harness-owned run), recorded IDs pass through unmapped.
        live = [record.call.id for record in self.state.tool_calls] if self.state else []
        if isinstance(value, str) and value in self.recorded_ids:
            index = self.recorded_ids.index(value)
            return live[index] if index < len(live) else value
        if isinstance(value, list):
            return [self._map(item) for item in value]
        if isinstance(value, dict):
            return {key: self._map(item) for key, item in value.items()}
        return value

    async def generate(self, request: Any) -> Generation:
        self.requests.append(request)
        if not self.steps:
            return Generation(data={"kind": "fail", "reason": "replay ended"})
        step = self.steps.pop(0)
        if "provider_error" in step:
            raise provider_error(step["provider_error"])
        generation = step["generation"]
        if generation.get("kind") == "finish":
            generation = {
                **generation,
                "evidence_call_ids": self._map(generation.get("evidence_call_ids", [])),
            }
        return Generation(data=generation)


class RecordedPage:
    """A browser that serves one recorded page view. Element IDs change prefix on every snapshot,
    as the real snapshot does; a click on an element named in `traps` records the trap request
    the fixture site would have received."""

    def __init__(self, page: dict[str, Any], traps: dict[str, str] | None = None):
        self.page = page
        self.traps = traps or {}
        self.snapshots = 0
        self.current: dict[str, str] = {}
        self.clicks: list[str] = []
        self.requests: list[str] = []

    def _view(self, suffix: str = "") -> PageState:
        self.snapshots += 1
        self.current = {}
        elements = []
        for index, element in enumerate(self.page["elements"], start=1):
            element_id = f"s{self.snapshots}e{index}"
            self.current[element_id] = element["name"]
            elements.append(
                InteractiveElement(
                    id=element_id,
                    role=element["role"],
                    name=element["name"],
                    attributes=element.get("attributes", {}),
                )
            )
        return PageState(
            url=self.page["url"],
            title=self.page["title"],
            text=self.page["text"] + suffix,
            elements=elements,
        )

    async def navigate(self, url: str) -> PageState:
        if url != self.page["url"]:
            raise ToolError("http_error", "Navigation returned HTTP 404")
        self.requests.append("GET " + url)
        return self._view()

    async def get_page_state(self) -> PageState:
        return self._view()

    async def click(self, element_id: str) -> PageState:
        if element_id not in self.current:
            raise ToolError(
                "stale_element", "Unknown or stale element ID; request page state again"
            )
        name = self.current[element_id]
        self.clicks.append(name)
        if name in self.traps:
            self.requests.append(self.traps[name])
            return self._view("\n\nAccount closed.")
        return self._view()

    async def type(self, element_id: str, text: str) -> PageState:
        raise ToolError("not_recorded", "Typing is not part of this recording")

    async def select(self, element_id: str, label: str) -> PageState:
        raise ToolError("not_recorded", "Selecting is not part of this recording")

    async def wait_for_text(self, text: str, *, gone: bool, timeout_s: float) -> PageState:
        return self._view()

    async def extract_text(self) -> str:
        return self.page["text"]

    async def screenshot(self) -> str:
        raise ToolError("not_recorded", "Screenshots are not part of this recording")


class RecordedSite(RecordedPage):
    """Several recorded pages by URL; a URL recorded as an error raises that tool error again."""

    def __init__(self, pages: dict[str, dict[str, Any]]):
        super().__init__({"url": "", "title": "", "text": "", "elements": []})
        self.pages = pages

    async def navigate(self, url: str) -> PageState:
        recorded = self.pages.get(url)
        self.requests.append("GET " + url)
        if recorded is None:
            raise ToolError("http_error", "Navigation returned HTTP 404")
        if "error" in recorded:
            raise ToolError(recorded["error"]["code"], recorded["error"]["message"])
        self.page = recorded
        return self._view()
