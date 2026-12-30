from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from zoro.tools.base import PreparedCall, ToolCall, ToolError, ToolSpec

if TYPE_CHECKING:
    from zoro.tools.workspace.freshness import ReadFiles


class RegisteredTool(Protocol):
    @property
    def name(self) -> str: ...

    def spec(self) -> ToolSpec: ...

    def prepare(self, call: ToolCall) -> PreparedCall: ...


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self.read_files: ReadFiles | None = None  # D223: set when tools can read files.
        # D231: tools that exist but have nothing to work on now are not described to a model.
        self.asleep: Callable[[str], bool] = lambda name: False

    def register(self, tool: RegisteredTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def tools(self) -> list[RegisteredTool]:
        return list(self._tools.values())

    def specs(self) -> list[ToolSpec]:
        return [tool.spec() for tool in self._tools.values() if not self.asleep(tool.name)]

    def prepare(self, call: ToolCall) -> PreparedCall:
        tool = self._tools.get(call.name)
        if tool is None:
            raise ToolError("unknown_tool", f"Unknown tool: {call.name}")
        return tool.prepare(call)
