"""workspace.find: by name or text, inside the folder only, never through a link."""

import sys

import pytest

from zoro.tools.base import ToolCall
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.tools import register_workspace_tools

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux file layer")


async def test_names_and_text_but_no_links_or_hidden_folders(tmp_path):
    root = tmp_path / "root"
    (root / "sub").mkdir(parents=True)
    (root / ".hidden").mkdir()
    (root / "Invoice-1.txt").write_text("a")
    (root / "sub" / "note.txt").write_text("first\nthe INVOICE is late\n")
    (root / ".hidden" / "invoice.txt").write_text("x")
    (root / "photo.bin").write_bytes(b"\xff\x00invoice")
    outside = tmp_path / "secret.txt"
    outside.write_text("invoice secret")
    (root / "link.txt").symlink_to(outside)
    registry = ToolRegistry()
    async with await WorkspaceCapability.open(root) as capability:
        register_workspace_tools(registry, capability)
        call = ToolCall(name="workspace.find", arguments={"words": "invoice"})
        result = await registry.prepare(call).execute()
    assert [(f.path, f.line or f.starts) for f in result.found] == [
        ("Invoice-1.txt", "a"),
        ("sub/note.txt", "the INVOICE is late"),
    ]
    assert result.complete


@pytest.mark.parametrize("which", ["large", "long", "unreadable"])
async def test_it_says_so_when_something_could_not_be_searched(tmp_path, which):
    """Review before alpha.3: "No file here has ..." was said about files that were skipped."""
    root = tmp_path / "root"
    root.mkdir()
    if which == "large":
        (root / "big.log").write_text("x" * 1_100_000 + "invoice")
    elif which == "long":
        folder = root / ("a" * 70) / ("b" * 70)
        folder.mkdir(parents=True)
        (folder / "note.txt").write_text("invoice")
    else:
        (root / "locked").mkdir(mode=0)
    registry = ToolRegistry()
    async with await WorkspaceCapability.open(root) as capability:
        register_workspace_tools(registry, capability)
        call = ToolCall(name="workspace.find", arguments={"words": "invoice"})
        result = await registry.prepare(call).execute()
    if which == "unreadable":
        (root / "locked").chmod(0o700)
    assert result.found == [] and not result.complete
