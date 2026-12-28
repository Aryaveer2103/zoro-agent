"""Child deliberately exits after staging is fsynced, before atomic publication."""

import asyncio
import os
import sys
from pathlib import Path

from zoro import approval_view
from zoro.policy.approvals import PendingApproval
from zoro.tools.base import ToolCall
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.mutation_tools import register_workspace_mutations
from zoro.tools.workspace.mutations import WorkspaceMutations
from zoro.tools.workspace.mutations import io as mutation_io  # D127: the in-use module
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability


async def main():
    async with await WorkspaceWriteCapability.open(Path(sys.argv[1])) as writer:
        registry = ToolRegistry()
        register_workspace_mutations(registry, WorkspaceMutations(writer, Path(sys.argv[2])))
        call = ToolCall(
            name="workspace.edit",
            arguments={"path": "a.txt", "replacements": [{"old": "old", "new": "new"}]},
        )
        prepared = registry.prepare(call)
        await approval_view.resolve(
            PendingApproval(call=call, risk=prepared.spec.risk, display=prepared.approval_display)
        )
        mutation_io._replace = lambda *args: os._exit(71)
        await prepared.execute()


if __name__ == "__main__":
    asyncio.run(main())
