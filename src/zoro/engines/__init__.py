"""The person's own agent program does the thinking; Zoro supplies the tools (D173)."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from zoro.engines.base import Engine


def offered() -> "dict[str, Engine]":
    """The programs that Zoro may offer (docs/ENGINES.md), by their name in a model choice."""
    from zoro.engines.acp import Antigravity, GrokBuild
    from zoro.engines.claude_code import ClaudeCode

    found: list[Engine] = [ClaudeCode(), GrokBuild(), Antigravity()]
    return {engine.id: engine for engine in found}
