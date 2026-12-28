"""Nested coding-agent allowance (Phase K review finding 7; D117).

A coding agent run inside isolation makes its own model turns and mediated tool calls. When a
knight starts that run, the knight's remaining budget flows into it: trusted knight code fixes an
exact allowance when the call is prepared (so the card shows the exact capped argv), charges it to
the knight's budget when the call executes, and the guest enforces it (the controller's
`--max-turns` and the mediator's tool-call count). Outside a knight nothing is set and the D111
controller keeps its fixed ceiling. The allowance only ever narrows: it cannot raise the ceiling,
and no model, worker or project text can set it.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

from zoro.isolation.models import AgentLimits
from zoro.tools.base import ToolError


class Grant(Protocol):
    """Set by trusted knight code around one prepared call."""

    def limits(self) -> AgentLimits:
        """The exact allowance for this call; raises ToolError when nothing is left."""
        ...

    def charge(self) -> None:
        """Charge exactly `limits()` to the knight's budget; raises ToolError if it cannot."""
        ...


_current: ContextVar[Grant | None] = ContextVar("zoro_nested_agent_grant", default=None)


@contextmanager
def granted(grant: Grant) -> Iterator[None]:
    token = _current.set(grant)
    try:
        yield
    finally:
        _current.reset(token)


def current() -> AgentLimits | None:
    """The allowance a nested agent request must carry, or None outside a knight."""
    grant = _current.get()
    return None if grant is None else grant.limits()


def charge() -> None:
    """Charge the allowance before the nested run starts. Nothing to do outside a knight."""
    grant = _current.get()
    if grant is not None:
        grant.charge()


def exhausted() -> ToolError:
    return ToolError(
        "knight_budget_exhausted",
        "The knight's budget has no model turns or tool calls left for a coding agent",
    )
