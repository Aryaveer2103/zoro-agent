"""Real NTFS boundaries. Probes reopen exclusively after each operation and grant close."""

import asyncio
import ctypes
import json
import os
import subprocess
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace import windows
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.contracts import MAX_ENTRIES
from zoro.tools.workspace.tools import register_workspace_tools

pytestmark = pytest.mark.skipif(os.name != "nt", reason="real Windows handles required")


async def test_list_metadata_with_open_writer_but_read_denied(tree):
    root, _ = tree
    async with grant(root) as cap:
        holder = await asyncio.to_thread(windows.open_handle, str(root / "data.txt"), 0x40000000, 7)
        try:
            registry = ToolRegistry()
            register_workspace_tools(registry, cap)
            result = await registry.prepare(ToolCall(name="workspace.list")).execute()
            entry = next(e for e in result.entries if e.path == "data.txt")
            assert entry.kind == "file"
            assert entry.size_bytes == (root / "data.txt").stat().st_size
            with pytest.raises(ToolError) as error:
                await registry.prepare(
                    ToolCall(name="workspace.read", arguments={"path": "data.txt"})
                ).execute()
            assert error.value.code == "workspace_access_denied"
        finally:
            await asyncio.to_thread(holder.close)


async def test_list_real_unpaired_surrogate_counts_blocked(tree):
    root, _ = tree
    target = root / "bad\ud800.txt"
    await asyncio.to_thread(target.write_bytes, b"data")
    try:
        async with grant(root) as cap:
            result = await invoke(cap, root, "workspace.list", {"path": "."})
            assert result.blocked_count == 1
            assert all(e.path == "data.txt" for e in result.entries)
    finally:
        await asyncio.to_thread(target.unlink)


_live_handles: set[int] = set()  # Active resources only, at most root/target/transient parent.


@pytest.fixture(autouse=True)
def audit_real_handle_closes(monkeypatch):
    original_open, original_close = windows.open_handle, windows.Handle.close

    def opened(*args, **kwargs):
        handle = original_open(*args, **kwargs)
        _live_handles.add(handle.raw)
        return handle

    def closed(handle):
        value = handle.value
        original_close(handle)  # Real CloseHandle must succeed before removing the record.
        if value is not None:
            _live_handles.remove(value)

    monkeypatch.setattr(windows, "open_handle", opened)
    monkeypatch.setattr(windows.Handle, "close", closed)
    yield
    assert not _live_handles


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    sibling = tmp_path / "root-other"
    sibling.mkdir()
    (root / "data.txt").write_text("alpha é omega", encoding="utf-8")
    (sibling / "secret.txt").write_text("OUTSIDE_CANARY", encoding="utf-8")
    return root, sibling


def exclusive_probe(path):
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.CreateFileW(str(path), 0x80000000, 0, None, 3, 0x02200000, None)
    assert handle != ctypes.c_void_p(-1).value, ctypes.get_last_error()
    assert kernel.CloseHandle(handle)


@asynccontextmanager
async def grant(root):
    cap = await WorkspaceCapability.open(root)
    try:
        yield cap
    finally:
        await cap.aclose()
        await asyncio.to_thread(exclusive_probe, root)


async def invoke(cap, root, name="workspace.read", arguments=None, probe=None):
    registry = ToolRegistry()
    register_workspace_tools(registry, cap)
    try:
        return await registry.prepare(
            ToolCall(name=name, arguments=arguments or {"path": "data.txt"})
        ).execute()
    finally:
        await asyncio.to_thread(exclusive_probe, probe or root / "data.txt")
        assert _live_handles == {cap._owner.root.handle.raw}


@pytest.mark.parametrize(
    "path",
    [
        "../root-other/secret.txt",
        "data.txt:secret",
        "CON",
        "nul.txt",
        "COM¹.txt",
        "C:data.txt",
        "C:/data.txt",
        "\\\\host\\share\\x",
        "\\\\?\\C:\\x",
        "a/./b",
        "data.txt.",
        "data.txt ",
    ],
)
async def test_forbidden_paths_are_visible_and_release_handles(tree, path):
    root, _ = tree
    async with grant(root) as cap:
        with pytest.raises(ToolError) as error:
            await invoke(cap, root, arguments={"path": path})
        assert error.value.code == "workspace_path_blocked"
        assert "OUTSIDE_CANARY" not in str(error.value)


def junction(link, target):
    result = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


async def test_outside_junction_and_prefix_collision(tree):
    root, sibling = tree
    await asyncio.to_thread(junction, root / "escape", sibling)
    async with grant(root) as cap:
        with pytest.raises(ToolError, match="inside the chosen folder") as error:
            await invoke(
                cap, root, arguments={"path": "escape/secret.txt"}, probe=sibling / "secret.txt"
            )
        assert error.value.code == "workspace_path_blocked"


async def test_final_reparse_directory_is_refused(tree):
    root, sibling = tree
    await asyncio.to_thread(junction, root / "link", sibling)
    async with grant(root) as cap:
        with pytest.raises(ToolError) as error:
            await invoke(cap, root, "workspace.list", {"path": "link"}, probe=root / "link")
        assert error.value.code == "workspace_path_blocked"


async def test_hard_link_refusal(tree):
    root, _ = tree
    await asyncio.to_thread(os.link, root / "data.txt", root / "alias.txt")
    async with grant(root) as cap:
        with pytest.raises(ToolError) as error:
            await invoke(cap, root, arguments={"path": "alias.txt"}, probe=root / "alias.txt")
        assert error.value.code == "workspace_path_blocked"


async def test_case_and_short_alias_bind_canonical_identity(tree):
    root, _ = tree
    long_path = root / "long filename for alias.txt"
    await asyncio.to_thread(long_path.write_text, "alias fact", encoding="utf-8")
    async with grant(root) as cap:
        result = await invoke(cap, root, arguments={"path": "DATA.TXT"})
        assert result.path == "data.txt"
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        buffer = ctypes.create_unicode_buffer(4096)
        length = await asyncio.to_thread(kernel.GetShortPathNameW, str(long_path), buffer, 4096)
        assert 0 < length < 4096
        short_name = Path(buffer.value).name
        if "~" not in short_name:
            pytest.skip("8.3 aliases are disabled on this NTFS volume")
        result = await invoke(cap, root, arguments={"path": short_name}, probe=long_path)
        assert result.path == long_path.name and result.text == "alias fact"


async def test_sharing_denial_is_visible(tree):
    root, _ = tree
    async with grant(root) as cap:
        holder = await asyncio.to_thread(windows.open_handle, str(root / "data.txt"), 0x40000000, 0)
        try:
            with pytest.raises(ToolError) as error:
                # Probe must run only after releasing the intentional conflicting writer.
                registry = ToolRegistry()
                register_workspace_tools(registry, cap)
                await registry.prepare(
                    ToolCall(name="workspace.read", arguments={"path": "data.txt"})
                ).execute()
            assert error.value.code == "workspace_access_denied"
        finally:
            await asyncio.to_thread(holder.close)
            await asyncio.to_thread(exclusive_probe, root / "data.txt")


async def test_acl_denial_is_visible_and_restored(tree):
    root, _ = tree
    target = root / "data.txt"
    identity = (
        await asyncio.to_thread(
            subprocess.run, ["whoami"], capture_output=True, text=True, check=True
        )
    ).stdout.strip()
    denied = await asyncio.to_thread(
        subprocess.run,
        ["icacls", str(target), "/deny", f"{identity}:(RD)"],
        capture_output=True,
        check=False,
    )
    assert denied.returncode == 0
    try:
        async with grant(root) as cap:
            registry = ToolRegistry()
            register_workspace_tools(registry, cap)
            with pytest.raises(ToolError) as error:
                await registry.prepare(
                    ToolCall(name="workspace.read", arguments={"path": "data.txt"})
                ).execute()
            assert error.value.code == "workspace_access_denied"
    finally:
        restored = await asyncio.to_thread(
            subprocess.run,
            ["icacls", str(target), "/remove:d", identity],
            capture_output=True,
            check=False,
        )
        assert restored.returncode == 0
        await asyncio.to_thread(exclusive_probe, target)


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"a" * 1_048_577, "workspace_limit"),
        (b"\xff", "workspace_encoding"),
        (b"\xff\xfea\x00", "workspace_encoding"),
        (b"a\x00b", "workspace_encoding"),
    ],
    ids=["oversize", "malformed", "utf16", "binary"],
)
async def test_file_and_encoding_refusals_release_handles(tree, content, code):
    root, _ = tree
    await asyncio.to_thread((root / "data.txt").write_bytes, content)
    async with grant(root) as cap:
        with pytest.raises(ToolError) as error:
            await invoke(cap, root)
        assert error.value.code == code


async def test_bom_offsets_and_version_change(tree):
    root, _ = tree
    target = root / "data.txt"
    await asyncio.to_thread(target.write_bytes, b"\xef\xbb\xbf" + "é fact".encode())
    async with grant(root) as cap:
        first = await invoke(cap, root)
        assert first.text == "é fact" and first.start_offset == 3 and first.end_offset == 10
        for offset in (1, 2, 4):
            with pytest.raises(ToolError) as error:
                await invoke(
                    cap,
                    root,
                    arguments={
                        "path": "data.txt",
                        "offset": offset,
                        "expected_version": first.version,
                    },
                )
            assert error.value.code == "workspace_invalid_offset"
        await asyncio.to_thread(target.write_bytes, b"changed")
        with pytest.raises(ToolError) as error:
            await invoke(
                cap,
                root,
                arguments={"path": "data.txt", "offset": 3, "expected_version": first.version},
            )
        assert error.value.code == "workspace_file_changed"


async def test_streamed_observation_budget_and_continuation(tree):
    root, _ = tree
    content = 'é\n"\\' * 10_000
    await asyncio.to_thread((root / "data.txt").write_bytes, content.encode("utf-8"))
    async with grant(root) as cap:
        first = await invoke(cap, root)
        assert first.truncated and first.next_offset == len(first.text.encode())
        envelope = {
            "call_id": "f" * 32,
            "tool": "workspace.read",
            "data": first.model_dump(mode="json"),
            "error": None,
        }
        assert len(json.dumps(envelope).encode()) <= 11_000
        second = await invoke(
            cap,
            root,
            arguments={
                "path": "data.txt",
                "offset": first.next_offset,
                "expected_version": first.version,
            },
        )
        assert first.text + second.text == content[: len(first.text) + len(second.text)]


async def test_cancel_mid_read_joins_worker_and_releases_real_handle(tree, monkeypatch):
    root, _ = tree
    await asyncio.to_thread((root / "data.txt").write_bytes, b"a" * 50_000)
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    original = windows.read_chunk

    def held(handle, count=4096):
        data = original(handle, count)
        if count == 4096:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)
        return data

    monkeypatch.setattr(windows, "read_chunk", held)
    async with grant(root) as cap:
        task = asyncio.create_task(invoke(cap, root))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)  # Deliver cancellation, not polling for worker completion.
        assert not task.done()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(windows, "read_chunk", original)
        assert (await invoke(cap, root)).text


async def test_non_bmp_prefix_collision_is_refused(tmp_path):
    root, other = tmp_path / "root😀A", tmp_path / "root😀B"
    await asyncio.to_thread(root.mkdir)
    await asyncio.to_thread(other.mkdir)
    await asyncio.to_thread((root / "data.txt").write_bytes, b"inside")
    await asyncio.to_thread((other / "secret.txt").write_bytes, b"outside")
    await asyncio.to_thread(junction, root / "escape", other)
    async with grant(root) as cap:
        with pytest.raises(ToolError) as error:
            await invoke(
                cap, root, arguments={"path": "escape/secret.txt"}, probe=other / "secret.txt"
            )
        assert error.value.code == "workspace_path_blocked"


async def test_case_sensitive_root_fails_configuration(tree):
    root, _ = tree
    target = root / "case-sensitive"
    await asyncio.to_thread(target.mkdir)
    handle = await asyncio.to_thread(windows.open_handle, str(target), 0x100, 7)
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    from ctypes import wintypes

    api.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    flag = wintypes.DWORD(1)
    enabled = await asyncio.to_thread(
        api.SetFileInformationByHandle, handle.raw, 23, ctypes.byref(flag), 4
    )
    try:
        if not enabled:
            pytest.skip("Machine permissions do not permit enabling case-sensitive directories")
        with pytest.raises(Exception, match="Case-sensitive"):
            await WorkspaceCapability.open(target)
    finally:
        flag.value = 0
        if enabled:
            assert await asyncio.to_thread(
                api.SetFileInformationByHandle, handle.raw, 23, ctypes.byref(flag), 4
            )
        await asyncio.to_thread(handle.close)
        await asyncio.to_thread(exclusive_probe, target)


async def test_list_refuses_and_marks_links_without_leaking_handles(tree):
    root, sibling = tree
    child = root / "child"
    await asyncio.to_thread(child.mkdir)
    await asyncio.to_thread(junction, child / "link", sibling)
    async with grant(root) as cap:
        result = await invoke(cap, root, "workspace.list", {"path": "child"}, probe=child)
        assert (
            result.entries[0].kind == "blocked"
            and result.entries[0].block_code == "workspace_path_blocked"
        )
        assert "OUTSIDE_CANARY" not in result.model_dump_json()


async def test_inside_junction_reads_from_authorized_final_handle(tree):
    root, _ = tree
    child = root / "child"
    await asyncio.to_thread(child.mkdir)
    await asyncio.to_thread((child / "fact.txt").write_bytes, b"inside fact")
    await asyncio.to_thread(junction, root / "alias", child)
    async with grant(root) as cap:
        result = await invoke(
            cap, root, arguments={"path": "alias/fact.txt"}, probe=child / "fact.txt"
        )
        assert result.path == "child/fact.txt" and result.text == "inside fact"


async def test_list_is_bounded_and_visibly_partial(tree):
    root, _ = tree
    child = root / "many"
    await asyncio.to_thread(child.mkdir)
    for index in range(MAX_ENTRIES + 1):
        await asyncio.to_thread((child / f"{index}.txt").write_bytes, b"fact")
    async with grant(root) as cap:
        result = await invoke(cap, root, "workspace.list", {"path": "many"}, probe=child)
        assert 60 < len(result.entries) <= MAX_ENTRIES
        assert not result.complete and result.limit_reason == "result_limit"


async def test_multibyte_chunk_boundary_preserves_exact_bytes(tree):
    root, _ = tree
    payload = b"x" * 4095 + "😀\r\né".encode()
    await asyncio.to_thread((root / "data.txt").write_bytes, payload)
    async with grant(root) as cap:
        result = await invoke(cap, root)
        assert result.text.encode() == payload and result.end_offset == len(payload)
        assert not result.truncated and result.next_offset is None


@pytest.mark.parametrize("length", [32, 16000])
async def test_same_size_change_with_preserved_timestamp_refuses_stale_version(tree, length):
    root, _ = tree
    target = root / "data.txt"
    original = b"a" * length
    await asyncio.to_thread(target.write_bytes, original)
    async with grant(root) as cap:
        first = await invoke(cap, root)
        stamp = await asyncio.to_thread(target.stat)
        replacement = original[:-1] + b"b"
        await asyncio.to_thread(target.write_bytes, replacement)
        await asyncio.to_thread(os.utime, target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        restored = await asyncio.to_thread(target.stat)
        assert restored.st_mtime_ns == stamp.st_mtime_ns
        assert restored.st_size == stamp.st_size
        with pytest.raises(ToolError) as error:
            await invoke(
                cap,
                root,
                arguments={"path": "data.txt", "expected_version": first.version},
            )
        assert error.value.code == "workspace_file_changed"
        fresh = await invoke(cap, root)
        assert fresh.version != first.version
        if length == 32:
            assert fresh.text.encode() == replacement
        else:
            assert first.truncated and first.text == fresh.text
