"""D169: reading on in a long file without copying its 64-character version code."""

import pytest

from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.tools import register_workspace_tools


async def read(registry, call_id, **arguments):
    call = ToolCall(id=call_id, name="workspace.read", arguments=arguments)
    return await registry.prepare(call).execute()


async def test_reading_on_uses_the_version_that_was_shown_and_refuses_a_changed_file(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    long = root / "long.txt"
    long.write_text("First: amber\n" + "x" * 12_000 + "\nLast: violet\n", encoding="utf-8")
    (root / "other.txt").write_text("y" * 50, encoding="utf-8")
    async with await WorkspaceCapability.open(root) as capability:
        registry = ToolRegistry()
        register_workspace_tools(registry, capability)
        with pytest.raises(ToolError) as error:  # Nothing was shown yet.
            await read(registry, "a" * 32, path="long.txt", offset=10)
        assert error.value.code == "workspace_invalid_offset"
        first = await read(registry, "b" * 32, path="long.txt")
        second = await read(registry, "c" * 32, path="long.txt", offset=first.next_offset)
        assert second.version == first.version and "Last: violet" in second.text
        with pytest.raises(ToolError):  # Another file's version is never used.
            await read(registry, "d" * 32, path="other.txt", offset=10)
        long.write_text("changed " * 2_000, encoding="utf-8")
        with pytest.raises(ToolError) as error:
            await read(registry, "e" * 32, path="long.txt", offset=first.next_offset)
        assert error.value.code == "workspace_file_changed"
