"""An exact command that needs a tool: one ordinary call through the unchanged runtime (D176)."""

from collections.abc import Collection
from typing import Any

from pydantic import JsonValue

from zoro.contracts import JsonObject
from zoro.quick import Quick
from zoro.routing.fast_path import FastMatch, FastPathProvider

_TOOLS = {
    "open_app": "desktop.launch_app",
    "open_site": "browser.navigate",
    "list": "workspace.list",
    "find": "workspace.find",
    "undo": "workspace.undo",
    "windows": "desktop.list_windows",
    "focus": "desktop.focus_window",
}


def _arguments(asked: Quick) -> dict[str, JsonValue]:
    key = {"open_app": "app", "open_site": "url", "list": "path", "find": "words"}.get(asked.kind)
    return {key: asked.value} if key else {}


def provider(asked: Quick, tools: Collection[str], processes: dict[str, str]) -> Any | None:
    """None: this session does not have the tool, so the command goes to the model."""
    tool = _TOOLS.get(asked.kind)
    if tool is None or tool not in tools:
        return None
    if asked.kind == "focus":
        if asked.value not in processes or "desktop.list_windows" not in tools:
            return None
        return FocusProvider(processes[asked.value])
    return FastPathProvider(FastMatch(asked.kind, "tool", tool, _arguments(asked)))


class FocusProvider(FastPathProvider):
    """Two calls: see the windows, then bring the only one of that program to the front."""

    def __init__(self, process: str):
        super().__init__(FastMatch("focus", "tool", "desktop.list_windows", {}))
        self._process, self._looked = process.casefold(), False

    def _decide(self, request: Any) -> JsonObject:
        if not self._proposed or self._looked:
            return super()._decide(request)
        self._looked = True
        seen = request.context.get("observations")
        last = seen[-1] if isinstance(seen, list) and seen else {}
        data = last.get("data") if isinstance(last, dict) else None
        if not isinstance(data, dict):
            return super()._decide(request)  # Says which step did not work.
        rows = data.get("windows")
        ours = [
            w["id"]
            for w in (rows if isinstance(rows, list) else [])
            if isinstance(w, dict) and str(w.get("process", "")).casefold() == self._process
        ]
        if len(ours) != 1:
            self._done = True
            what = "is not open" if not ours else f"has {len(ours)} windows, so I did not choose"
            return self._fail(f"That app {what}")
        self.match = FastMatch("focus", "tool", "desktop.focus_window", {"window_id": str(ours[0])})
        self._proposed = False
        return super()._decide(request)
