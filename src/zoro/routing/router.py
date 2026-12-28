"""Route decisions (D119.2-3). The router reads only the owner's settings, the command's fixed-rule
classification, the session's registered tool names and the hub's availability. It never picks
the strong tier by itself and never picks a model named in a command, a page, memory or model
output. An unavailable route model is decided before the run (the normal path, with the reason);
there is no fallback after a failure.
"""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any, Literal

from zoro.agent.runtime import RuntimeConfig
from zoro.intelligence.generative.base import GenerativeModelProvider
from zoro.routing.escalation import next_tier
from zoro.routing.fast_path import FastMatch, FastPathProvider, classify
from zoro.routing.settings import RoutingSettings

Route = Literal["fast_path", "fast_model", "default", "escalated"]


@dataclass(frozen=True)
class RouteDecision:
    route: Route
    tier: str  # none (fast path), fast, default or strong
    model_id: str | None  # None: the person's own selected model (or no model at all).
    reason: str
    match: FastMatch | None = None

    @property
    def label(self) -> str:
        if self.route == "fast_path" and self.match is not None:
            return f"Fast path: {self.match.tool} (no model)"
        model = self.model_id or "your selected model"
        if self.route == "fast_model":
            return f"Fast model {model}"
        if self.route == "escalated":
            return f"Escalated to {model}"
        return "Your selected model"


class Router:
    def __init__(self, settings: RoutingSettings, hub: Callable[[], Any]):
        self.settings = settings
        self._hub = hub

    @property
    def enabled(self) -> bool:
        return self.settings.enabled

    def _available(self, choice: str | None) -> bool:
        hub = self._hub()
        return choice is not None and hub is not None and bool(hub.available(choice))

    def decide(self, command: str, tools: Collection[str]) -> RouteDecision:
        if not self.settings.fast_path:
            return RouteDecision("default", "default", None, "fast_path_off")
        found = classify(command, tools)
        match = found.match
        if match is None:
            return RouteDecision("default", "default", None, found.reason)
        if match.kind == "tool":
            return RouteDecision("fast_path", "none", None, f"rule:{match.rule}", match)
        fast = self.settings.fast_model
        if not self._available(fast):
            return RouteDecision("default", "default", None, "fast_model_unavailable")
        return RouteDecision("fast_model", "fast", fast, f"rule:{match.rule}", match)

    def escalated(self, decision: RouteDecision) -> RouteDecision | None:
        step = next_tier(self.settings, decision.tier)
        if step is None:
            return None
        return RouteDecision("escalated", step[0], step[1], f"escalated_from:{decision.tier}")

    async def provider(
        self,
        decision: RouteDecision,
        selected: GenerativeModelProvider,
        config: RuntimeConfig,
    ) -> GenerativeModelProvider:
        """The provider for one attempt. The person's own model keeps the session's wrappers;
        another hub choice gets the same workspace admission check when the session has one."""
        if decision.route == "fast_path":
            assert decision.match is not None
            return FastPathProvider(decision.match)
        if decision.model_id is None:
            return selected
        hub = self._hub()
        if hub is None:
            raise ValueError("No model hub")
        provider: GenerativeModelProvider = await hub.provider_for(decision.model_id)
        from zoro.tools.workspace.tools import WorkspaceAdmissionProvider

        if isinstance(selected, WorkspaceAdmissionProvider):
            provider = WorkspaceAdmissionProvider(provider, config)
        return provider
