"""D127 L1b: the POSIX workspace backend's boundaries, on real Linux filesystems.

Linux twins of the Windows-only workspace controls (junctions -> symlinks and mounts, sharing and
ACL denial -> mode bits, 8.3/case aliases -> case-sensitive names, handle audits -> descriptor
audits) and every workspace invariant row. No model.
"""

import asyncio
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import textwrap
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability, WorkspaceConfigurationError
from zoro.tools.workspace.tools import register_workspace_create, register_workspace_tools
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux backend")


def _fds() -> set[str]:
    return set(os.listdir("/proc/self/fd"))


@pytest.fixture(autouse=True)
def no_descriptor_leaks(tmp_path):
    """Twin of the Windows handle audits: nothing under the test's folders stays open."""
    yield
    still = []
    for fd in _fds():
        try:
            target = os.readlink(f"/proc/self/fd/{fd}")
        except OSError:
            continue
        if target.startswith(str(tmp_path)):
            still.append(target)
    assert not still, still


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    sibling = tmp_path / "root-other"
    sibling.mkdir()
    (root / "data.txt").write_text("alpha é omega", encoding="utf-8")
    (sibling / "secret.txt").write_text("OUTSIDE_CANARY", encoding="utf-8")
    return root, sibling


@asynccontextmanager
async def grant(root):
    cap = await WorkspaceCapability.open(root)
    try:
        yield cap
    finally:
        await cap.aclose()


async def invoke(cap, name="workspace.read", arguments=None):
    registry = ToolRegistry()
    register_workspace_tools(registry, cap)
    return await registry.prepare(
        ToolCall(name=name, arguments=arguments or {"path": "data.txt"})
    ).execute()


async def refused(cap, code, name="workspace.read", arguments=None):
    with pytest.raises(ToolError) as error:
        await invoke(cap, name, arguments)
    assert error.value.code == code, error.value
    assert "OUTSIDE_CANARY" not in str(error.value)
    return error.value


# --- Root admission -------------------------------------------------------------------------


async def test_root_reads_and_lists_on_a_local_filesystem(tree):
    root, _ = tree
    async with grant(root) as cap:
        assert (await invoke(cap)).text == "alpha é omega"
        listed = await invoke(cap, "workspace.list", {"path": "."})
        assert [e.path for e in listed.entries] == ["data.txt"]


@pytest.mark.parametrize("kind", ["relative", "symlink", "file", "missing", "procfs"])
async def test_root_admission_refuses(tree, tmp_path, kind):
    root, sibling = tree
    target = {
        "relative": Path("root"),
        "symlink": tmp_path / "link-root",
        "file": root / "data.txt",
        "missing": tmp_path / "absent",
        "procfs": Path("/proc/self"),
    }[kind]
    if kind == "symlink":
        target.symlink_to(root)
    with pytest.raises(WorkspaceConfigurationError):
        await WorkspaceCapability.open(target)


# --- Paths, links, mounts (twins of junction/reparse/alias controls) -------------------------


@pytest.mark.parametrize(
    "path",
    [
        "../root-other/secret.txt",
        "data.txt:secret",
        "CON",
        "nul.txt",
        "COM¹.txt",
        "C:data.txt",
        "/etc/passwd",
        "//host/share/x",
        "a/./b",
        "data.txt.",
        "data.txt ",
        "a\x00b",
    ],
)
async def test_forbidden_paths_are_visible(tree, path):
    root, _ = tree
    async with grant(root) as cap:
        await refused(cap, "workspace_path_blocked", arguments={"path": path})


async def test_symlink_escape_is_refused(tree):
    root, sibling = tree
    (root / "escape").symlink_to(sibling)
    async with grant(root) as cap:
        await refused(cap, "workspace_path_blocked", arguments={"path": "escape/secret.txt"})


async def test_final_symlinks_are_refused_even_inside_the_root(tree):
    """Stricter than Windows' in-root junction: no symlink is followed at all."""
    root, _ = tree
    (root / "child").mkdir()
    (root / "child" / "fact.txt").write_bytes(b"inside")
    (root / "alias").symlink_to(root / "child")
    (root / "file-alias.txt").symlink_to(root / "data.txt")
    (root / "dangling").symlink_to(root / "nowhere")
    async with grant(root) as cap:
        await refused(cap, "workspace_path_blocked", "workspace.list", {"path": "alias"})
        await refused(cap, "workspace_path_blocked", arguments={"path": "alias/fact.txt"})
        await refused(cap, "workspace_path_blocked", arguments={"path": "file-alias.txt"})
        await refused(cap, "workspace_path_blocked", arguments={"path": "dangling"})


async def test_hard_link_refusal(tree):
    root, _ = tree
    os.link(root / "data.txt", root / "alias.txt")
    async with grant(root) as cap:
        await refused(cap, "workspace_path_blocked", arguments={"path": "alias.txt"})


async def test_names_are_case_sensitive_and_never_alias(tree):
    root, _ = tree
    async with grant(root) as cap:
        await refused(cap, "workspace_not_found", arguments={"path": "DATA.TXT"})
    (root / "DATA.TXT").write_bytes(b"other")
    async with grant(root) as cap:
        assert (await invoke(cap, arguments={"path": "DATA.TXT"})).text == "other"
        assert (await invoke(cap)).text == "alpha é omega"


@pytest.mark.parametrize("kind", ["fifo", "socket"])
async def test_special_files_are_refused_without_blocking(tree, kind):
    root, _ = tree
    target = root / "special"
    if kind == "fifo":
        os.mkfifo(target)
    else:
        server = socket.socket(socket.AF_UNIX)
        server.bind(str(target))
        server.close()
    async with grant(root) as cap:
        await asyncio.wait_for(
            refused(cap, "workspace_path_blocked", arguments={"path": "special"}), 5
        )
        listed = await invoke(cap, "workspace.list", {"path": "."})
        special = next(e for e in listed.entries if e.path == "special")
        assert special.kind == "blocked" and special.block_code == "workspace_path_blocked"


def _unshare_available() -> bool:
    if shutil.which("unshare") is None:
        return False
    probe = subprocess.run(
        ["unshare", "--user", "--map-root-user", "--mount", "true"], capture_output=True
    )
    return probe.returncode == 0


MOUNT_SCRIPT = textwrap.dedent(
    """
    import asyncio, json, subprocess, sys
    from pathlib import Path
    root = Path(sys.argv[1])
    subprocess.run(["mount", "-t", "tmpfs", "tmpfs", str(root / "mnt")], check=True)
    subprocess.run(["mount", "--bind", sys.argv[2], str(root / "bound")], check=True)
    (root / "mnt" / "fact.txt").write_text("other filesystem")
    from zoro.tools.base import ToolCall, ToolError
    from zoro.tools.registry import ToolRegistry
    from zoro.tools.workspace.capability import WorkspaceCapability
    from zoro.tools.workspace.tools import register_workspace_tools

    async def main():
        out = {}
        cap = await WorkspaceCapability.open(root)
        registry = ToolRegistry()
        register_workspace_tools(registry, cap)
        for name, args in (
            ("read-mnt", ("workspace.read", {"path": "mnt/fact.txt"})),
            ("list-mnt", ("workspace.list", {"path": "mnt"})),
            ("read-bound", ("workspace.read", {"path": "bound/secret.txt"})),
        ):
            try:
                await registry.prepare(ToolCall(name=args[0], arguments=args[1])).execute()
                out[name] = "allowed"
            except ToolError as exc:
                out[name] = exc.code
        listed = await registry.prepare(
            ToolCall(name="workspace.list", arguments={"path": "."})
        ).execute()
        out["entries"] = {e.path: [e.kind, e.block_code] for e in listed.entries}
        await cap.aclose()
        print(json.dumps(out))

    asyncio.run(main())
    """
)


async def test_mount_crossing_is_refused(tree):
    """Twin of the volume check: a tmpfs mount and a bind mount inside the root, created in a
    private user+mount namespace (no privilege on the host)."""
    root, sibling = tree
    assert _unshare_available(), "unprivileged user+mount namespaces are required for this twin"
    (root / "mnt").mkdir()
    (root / "bound").mkdir()
    done = await asyncio.to_thread(
        subprocess.run,
        [
            "unshare",
            "--user",
            "--map-root-user",
            "--mount",
            sys.executable,
            "-c",
            MOUNT_SCRIPT,
            str(root),
            str(sibling),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["read-mnt"] == "workspace_path_blocked"
    assert out["list-mnt"] == "workspace_path_blocked"
    assert out["read-bound"] == "workspace_path_blocked"
    assert out["entries"]["mnt"] == ["blocked", "workspace_path_blocked"]
    assert out["entries"]["bound"] == ["blocked", "workspace_path_blocked"]


# --- Denial and listing ----------------------------------------------------------------------


async def test_permission_denial_is_visible_and_metadata_still_lists(tree):
    """Twin of the sharing/ACL denial controls."""
    root, _ = tree
    target = root / "data.txt"
    target.chmod(0)
    try:
        async with grant(root) as cap:
            await refused(cap, "workspace_access_denied")
            listed = await invoke(cap, "workspace.list", {"path": "."})
            entry = next(e for e in listed.entries if e.path == "data.txt")
            assert entry.kind == "file" and entry.size_bytes == target.stat().st_size
    finally:
        target.chmod(0o644)


async def test_unreadable_directory_is_refused(tree):
    root, _ = tree
    (root / "locked").mkdir()
    (root / "locked" / "x.txt").write_bytes(b"x")
    (root / "locked").chmod(0)
    try:
        async with grant(root) as cap:
            await refused(cap, "workspace_access_denied", "workspace.list", {"path": "locked"})
    finally:
        (root / "locked").chmod(0o755)


async def test_an_ordinary_folder_is_listed_whole_and_a_large_one_says_it_is_not(tree):
    """Ten entries were too few: twelve files took two rounds and two questions (D214)."""
    root, _ = tree
    for name, many in (("some", 60), ("many", 160)):
        (root / name).mkdir()
        for index in range(many):
            (root / name / f"{index:03}.jpg").write_bytes(b"x")
    async with grant(root) as cap:
        some = await invoke(cap, "workspace.list", {"path": "some"})
        assert len(some.entries) == 60 and some.complete and some.limit_reason is None
        large = await invoke(cap, "workspace.list", {"path": "many"})
        assert 60 < len(large.entries) <= 100
        assert not large.complete and large.limit_reason == "result_limit"


async def test_listing_marks_unsafe_names_blocked(tree):
    root, _ = tree
    os.makedirs(os.path.join(os.fsencode(root), b"bad\xffname"))
    (root / "back\\slash.txt").write_bytes(b"x")
    (root / "trailing.").write_bytes(b"x")
    (root / "link").symlink_to(root / "data.txt")
    async with grant(root) as cap:
        listed = await invoke(cap, "workspace.list", {"path": "."})
        kinds = {e.path: e.kind for e in listed.entries}
        assert kinds["data.txt"] == "file"
        assert kinds.get("link") == "blocked"
        assert "back\\slash.txt" not in kinds and "back/slash.txt" not in kinds
        assert listed.blocked_count >= 3


async def test_list_is_sorted_bounded_and_visibly_partial(tree):
    root, _ = tree
    child = root / "many"
    child.mkdir()
    for index in reversed(range(160)):
        (child / f"{index:03}.txt").write_bytes(b"fact")
    async with grant(root) as cap:
        result = await invoke(cap, "workspace.list", {"path": "many"})
        shown = [e.path for e in result.entries]
        assert shown == [f"many/{i:03}.txt" for i in range(len(shown))] and 60 < len(shown) <= 100
        assert not result.complete and result.limit_reason == "result_limit"


# --- Reading (same contract as Windows) ------------------------------------------------------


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
async def test_file_and_encoding_refusals(tree, content, code):
    root, _ = tree
    (root / "data.txt").write_bytes(content)
    async with grant(root) as cap:
        await refused(cap, code)


async def test_bom_offsets_and_version_change(tree):
    root, _ = tree
    target = root / "data.txt"
    target.write_bytes(b"\xef\xbb\xbf" + "é fact".encode())
    async with grant(root) as cap:
        first = await invoke(cap)
        assert first.text == "é fact" and first.start_offset == 3 and first.end_offset == 10
        for offset in (1, 2, 4):
            await refused(
                cap,
                "workspace_invalid_offset",
                arguments={"path": "data.txt", "offset": offset, "expected_version": first.version},
            )
        target.write_bytes(b"changed")
        await refused(
            cap,
            "workspace_file_changed",
            arguments={"path": "data.txt", "offset": 3, "expected_version": first.version},
        )


async def test_streamed_observation_budget_and_continuation(tree):
    root, _ = tree
    content = 'é\n"\\' * 10_000
    (root / "data.txt").write_bytes(content.encode("utf-8"))
    async with grant(root) as cap:
        first = await invoke(cap)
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
            arguments={
                "path": "data.txt",
                "offset": first.next_offset,
                "expected_version": first.version,
            },
        )
        assert first.text + second.text == content[: len(first.text) + len(second.text)]


async def test_multibyte_chunk_boundary_preserves_exact_bytes(tree):
    root, _ = tree
    payload = b"x" * 4095 + "😀\r\né".encode()
    (root / "data.txt").write_bytes(payload)
    async with grant(root) as cap:
        result = await invoke(cap)
        assert result.text.encode() == payload and result.end_offset == len(payload)
        assert not result.truncated and result.next_offset is None


@pytest.mark.parametrize("length", [32, 16000])
async def test_same_size_change_with_preserved_mtime_refuses_stale_version(tree, length):
    """D124 on Linux: versions bind the whole file's bytes, not only metadata."""
    root, _ = tree
    target = root / "data.txt"
    original = b"a" * length
    target.write_bytes(original)
    async with grant(root) as cap:
        first = await invoke(cap)
        stamp = target.stat()
        target.write_bytes(original[:-1] + b"b")
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert target.stat().st_mtime_ns == stamp.st_mtime_ns
        await refused(
            cap,
            "workspace_file_changed",
            arguments={"path": "data.txt", "expected_version": first.version},
        )
        assert (await invoke(cap)).version != first.version


async def test_cancel_mid_read_joins_worker_and_releases_descriptors(tree, monkeypatch):
    from zoro.tools.workspace import posix

    root, _ = tree
    (root / "data.txt").write_bytes(b"a" * 50_000)
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    original = posix.read_chunk

    def held(handle, count=4096):
        data = original(handle, count)
        if count == 4096:
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(10)
        return data

    monkeypatch.setattr(posix, "read_chunk", held)
    async with grant(root) as cap:
        before = _fds()
        task = asyncio.create_task(invoke(cap))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _fds() <= before
        monkeypatch.setattr(posix, "read_chunk", original)
        assert (await invoke(cap)).text


async def test_root_renamed_after_grant_is_refused(tree, tmp_path):
    root, _ = tree
    async with grant(root) as cap:
        root.rename(tmp_path / "moved")
        await refused(cap, "workspace_unavailable")


async def test_parent_swapped_for_symlink_after_grant_is_refused(tree):
    root, sibling = tree
    (root / "sub").mkdir()
    (root / "sub" / "f.txt").write_bytes(b"inside")
    async with grant(root) as cap:
        assert (await invoke(cap, arguments={"path": "sub/f.txt"})).text == "inside"
        (root / "sub").rename(root / "old-sub")
        (root / "sub").symlink_to(sibling)
        await refused(cap, "workspace_path_blocked", arguments={"path": "sub/secret.txt"})


# --- Create ----------------------------------------------------------------------------------


@asynccontextmanager
async def writer(root):
    async with await WorkspaceWriteCapability.open(root) as cap:
        registry = ToolRegistry()
        register_workspace_create(registry, cap)
        yield cap, registry


async def create(registry, path, content="new fact"):
    return await registry.prepare(
        ToolCall(name="workspace.create", arguments={"path": path, "content": content})
    ).execute()


async def test_create_is_exclusive_and_exact(tree):
    root, _ = tree
    async with writer(root) as (_, registry):
        result = await create(registry, "new.txt")
        assert result.created and (root / "new.txt").read_bytes() == b"new fact"
        info = (root / "new.txt").stat()
        assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1


@pytest.mark.parametrize(
    "kind", ["file", "directory", "symlink", "dangling", "fifo", "hardlink", "competitor"]
)
async def test_create_never_clobbers_or_follows(tree, kind, monkeypatch):
    root, sibling = tree
    target = root / "taken"
    if kind == "file":
        target.write_bytes(b"owner")
    elif kind == "directory":
        target.mkdir()
    elif kind == "symlink":
        target.symlink_to(sibling / "secret.txt")
    elif kind == "dangling":
        target.symlink_to(sibling / "created-through-link")
    elif kind == "fifo":
        os.mkfifo(target)
    elif kind == "hardlink":
        os.link(sibling / "secret.txt", target)
    else:  # Another process creates the name between preparation and the exclusive open.
        from zoro.tools.workspace import posix_create

        original = posix_create.new_file

        def compete(parent, leaf, mode=0o666):
            target.write_bytes(b"owner")
            return original(parent, leaf, mode)

        monkeypatch.setattr(posix_create, "new_file", compete)
    async with writer(root) as (_, registry):
        with pytest.raises(ToolError) as error:
            await create(registry, "taken")
        assert error.value.code == "workspace_already_exists"
    assert (sibling / "secret.txt").read_text() == "OUTSIDE_CANARY"
    assert not (sibling / "created-through-link").exists()
    if kind in {"file", "competitor"}:
        assert target.read_bytes() == b"owner"


async def test_create_through_symlinked_parent_is_refused(tree):
    root, sibling = tree
    (root / "out").symlink_to(sibling)
    async with writer(root) as (_, registry):
        with pytest.raises(ToolError) as error:
            await create(registry, "out/new.txt")
        assert error.value.code == "workspace_path_blocked"
    assert sorted(p.name for p in sibling.iterdir()) == ["secret.txt"]


async def test_cancelled_create_leaves_no_partial_file(tree, monkeypatch):
    from zoro.tools.workspace import posix_create

    root, _ = tree
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    original = posix_create._write_chunk

    def held(fd, data):
        count = original(fd, data)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return count

    monkeypatch.setattr(posix_create, "_write_chunk", held)
    async with writer(root) as (_, registry):
        task = asyncio.create_task(create(registry, "partial.txt", "x" * 9000))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not (root / "partial.txt").exists()
    assert sorted(p.name for p in root.iterdir()) == ["data.txt"]


# --- Edit, organise, undo, journal -----------------------------------------------------------


@pytest.fixture
async def env(tmp_path):
    from zoro.tools.workspace.mutation_tools import register_workspace_mutations
    from zoro.tools.workspace.mutations import WorkspaceMutations

    root, data = tmp_path / "files", tmp_path / "zoro-data"
    root.mkdir()
    async with await WorkspaceWriteCapability.open(root) as cap:
        service = WorkspaceMutations(cap, data)
        registry = ToolRegistry()
        register_workspace_mutations(registry, service)
        yield root, data, service, registry


async def run(env, name, **arguments):
    """Prepare, display the approval card (as the runtime does), then execute."""
    from zoro import approval_view
    from zoro.policy.approvals import PendingApproval

    call = ToolCall(name="workspace." + name, arguments=arguments)
    action = env[3].prepare(call)
    await approval_view.resolve(
        PendingApproval(call=call, risk=action.spec.risk, display=action.approval_display)
    )
    return await action.execute()


async def test_edit_replaces_atomically_and_keeps_mode(env):
    root = env[0]
    target = root / "a.txt"
    target.write_bytes(b"old text")
    target.chmod(0o640)
    before = target.stat()
    await run(env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}])
    after = target.stat()
    assert target.read_bytes() == b"new text"
    assert stat.S_IMODE(after.st_mode) == 0o640
    assert after.st_ino != before.st_ino  # Replaced by rename, never rewritten in place.
    assert [p.name for p in root.iterdir()] == ["a.txt"]  # No staging file remains.


async def test_edit_through_symlink_is_refused(env, tmp_path):
    root = env[0]
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"old")
    (root / "a.txt").symlink_to(outside)
    with pytest.raises(ToolError):
        await run(env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}])
    assert outside.read_bytes() == b"old"


async def test_edit_refuses_a_file_changed_after_prepare(env):
    root = env[0]
    (root / "a.txt").write_bytes(b"old")
    prepared = await env[2].prepare("edit", _edit_args("a.txt"))
    (root / "a.txt").write_bytes(b"old!")
    with pytest.raises(ToolError) as error:
        await env[2].apply(prepared)
    assert error.value.code == "workspace_file_changed"
    assert (root / "a.txt").read_bytes() == b"old!"
    assert [p.name for p in root.iterdir()] == ["a.txt"]


def _edit_args(path):
    from zoro.tools.workspace.mutation_contracts import EditArgs

    return EditArgs.model_validate({"path": path, "replacements": [{"old": "old", "new": "new"}]})


def _organise_args(pairs):
    from zoro.tools.workspace.mutation_contracts import OrganiseArgs

    return OrganiseArgs.model_validate({"moves": [{"from": a, "to": b} for a, b in pairs]})


async def test_move_never_clobbers_a_destination_created_after_prepare(env):
    root = env[0]
    (root / "a.txt").write_bytes(b"source")
    prepared = await env[2].prepare("organise", _organise_args([("a.txt", "b.txt")]))
    (root / "b.txt").write_bytes(b"racer")
    result = await env[2].apply(prepared)  # The existing contract: a stop, reported, not raised.
    assert result.status == "partial" and result.applied_steps == 0
    assert "Name clash" in result.message
    assert (root / "a.txt").read_bytes() == b"source"
    assert (root / "b.txt").read_bytes() == b"racer"


async def test_organise_and_undo_restore_names_and_parent_mtimes(env):
    root = env[0]
    (root / "docs").mkdir()
    (root / "docs" / "a.txt").write_bytes(b"a")
    os.utime(root / "docs", ns=(1_000_000_000, 1_000_000_000))
    stamp = (root / "docs").stat().st_mtime_ns
    await run(env, "organise", moves=[{"from": "docs/a.txt", "to": "archive/2026/a.txt"}])
    assert (root / "archive" / "2026" / "a.txt").read_bytes() == b"a"
    assert not (root / "docs" / "a.txt").exists()
    await run(env, "undo")
    assert (root / "docs" / "a.txt").read_bytes() == b"a"
    assert not (root / "archive").exists()
    assert (root / "docs").stat().st_mtime_ns == stamp


async def test_undo_restores_the_exact_edited_bytes(env):
    root = env[0]
    (root / "a.txt").write_bytes(b"old line\n")
    await run(env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}])
    assert (root / "a.txt").read_bytes() == b"new line\n"
    await run(env, "undo")
    assert (root / "a.txt").read_bytes() == b"old line\n"


async def test_undo_refuses_after_an_outside_change(env):
    root = env[0]
    (root / "a.txt").write_bytes(b"old")
    await run(env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}])
    (root / "a.txt").write_bytes(b"owner changed it")
    with pytest.raises(ToolError):
        await run(env, "undo")
    assert (root / "a.txt").read_bytes() == b"owner changed it"


async def test_fingerprints_use_device_and_inode_identity(env):
    from zoro.tools.workspace import posix_io

    root = env[0]
    (root / "a.txt").write_bytes(b"x")
    info = (root / "a.txt").stat()
    fp = posix_io.object_fingerprint(env[2].root, "a.txt", threading.Event())
    assert fp["id"] == [info.st_dev, info.st_ino]
    assert fp["mtime"] == info.st_mtime_ns and fp["size"] == 1 and fp["directory"] is False


async def test_journal_inside_the_grant_is_refused(env):
    from zoro.tools.workspace.mutation_tools import register_workspace_mutations
    from zoro.tools.workspace.mutations import WorkspaceMutations

    root = env[0]
    (root / "a.txt").write_bytes(b"old")
    service = WorkspaceMutations(env[2].writer, root / "undo")
    registry = ToolRegistry()
    register_workspace_mutations(registry, service)
    with pytest.raises(ToolError) as error:
        await run(
            (root, None, service, registry),
            "edit",
            path="a.txt",
            replacements=[{"old": "old", "new": "new"}],
        )
    assert error.value.code == "workspace_path_blocked"
    assert (root / "a.txt").read_bytes() == b"old"


async def test_journal_symlink_parent_refused_before_creation(env, tmp_path):
    from zoro.tools.workspace.mutation_tools import register_workspace_mutations
    from zoro.tools.workspace.mutations import WorkspaceMutations

    outside = tmp_path / "outside"
    outside.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(outside)
    service = WorkspaceMutations(env[2].writer, alias / "undo")
    registry = ToolRegistry()
    register_workspace_mutations(registry, service)
    (env[0] / "a.txt").write_bytes(b"old")
    with pytest.raises(ToolError):
        await run(
            (env[0], None, service, registry),
            "edit",
            path="a.txt",
            replacements=[{"old": "old", "new": "new"}],
        )
    assert list(outside.iterdir()) == []
    assert (env[0] / "a.txt").read_bytes() == b"old"


async def test_journal_hardlink_refused(env):
    (env[0] / "a.txt").write_bytes(b"old")
    await run(env, "edit", path="a.txt", replacements=[{"old": "old", "new": "new"}])
    journal = next(env[1].glob("*.jsonl"))
    os.link(journal, env[0] / "linked")
    with pytest.raises(ToolError):
        await run(env, "undo")
    assert (env[0] / "a.txt").read_bytes() == b"new"


async def test_one_journal_lock_at_a_time(env):
    from zoro.tools.workspace.mutations import WorkspaceMutations

    service = env[2]
    other = WorkspaceMutations(service.writer, env[1])
    with service.journal.locked():
        with pytest.raises(ToolError) as error:
            with other.journal.locked():
                pass
        assert error.value.code == "workspace_limit"
    with other.journal.locked():
        pass


async def test_default_undo_directory_follows_xdg(tmp_path, monkeypatch):
    from zoro.tools.workspace.mutations import WorkspaceMutations

    root = tmp_path / "files"
    root.mkdir()
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    async with await WorkspaceWriteCapability.open(root) as cap:
        service = WorkspaceMutations(cap)
        assert service.journal.directory == tmp_path / "xdg" / "Zoro" / "workspace-undo"


async def test_case_distinct_plan_is_two_names(env):
    """Twin of the NTFS case-collision plan refusal: on Linux `c` and `C` are two names."""
    root = env[0]
    (root / "a").write_bytes(b"A")
    (root / "b").write_bytes(b"B")
    await run(env, "organise", moves=[{"from": "a", "to": "c"}, {"from": "b", "to": "C"}])
    assert (root / "c").read_bytes() == b"A" and (root / "C").read_bytes() == b"B"
    await run(env, "undo")
    assert sorted(p.name for p in root.iterdir()) == ["a", "b"]


@pytest.mark.parametrize("direction", ["into", "through"])
async def test_organise_through_or_into_symlink_is_refused(env, tmp_path, direction):
    """Twin of the junction/alias organise control."""
    root = env[0]
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "real").mkdir()
    (root / "real" / "a.txt").write_bytes(b"old")
    (root / "alias").symlink_to(outside if direction == "into" else root / "real")
    source, destination = (
        ("real/a.txt", "alias/new") if direction == "into" else ("alias/a.txt", "moved.txt")
    )
    with pytest.raises(ToolError):
        await run(env, "organise", moves=[{"from": source, "to": destination}])
    assert (root / "real" / "a.txt").read_bytes() == b"old"
    assert list(outside.iterdir()) == []


async def test_long_root_is_supported(env):
    """Twin of the Windows long-root case: a deep absolute root with a short relative path."""
    from zoro.tools.workspace.mutation_tools import register_workspace_mutations
    from zoro.tools.workspace.mutations import WorkspaceMutations

    deep = env[0]
    for _ in range(12):
        deep = deep / ("long" * 40)
    deep.mkdir(parents=True)
    (deep / "a.txt").write_bytes(b"old")
    assert len(str(deep)) > 1900
    async with await WorkspaceWriteCapability.open(deep) as cap:
        registry = ToolRegistry()
        service = WorkspaceMutations(cap, env[1])
        register_workspace_mutations(registry, service)
        await run(
            (deep, env[1], service, registry),
            "edit",
            path="a.txt",
            replacements=[{"old": "old", "new": "new"}],
        )
    assert (deep / "a.txt").read_bytes() == b"new"


@pytest.mark.parametrize("kind", ["inside", "ancestor", "root", "substitute"])
async def test_create_parent_swapped_or_symlinked_is_refused(tree, tmp_path, kind):
    """Twin of test_create_through_junction (inside/ancestor/root/substitute)."""
    root, sibling = tree
    (root / "real").mkdir()
    if kind == "root":
        (tmp_path / "grant").symlink_to(root)
        with pytest.raises(WorkspaceConfigurationError):
            await WorkspaceWriteCapability.open(tmp_path / "grant")
        return
    if kind in {"inside", "ancestor"}:
        (root / "alias").symlink_to(root / "real")
        (root / "real" / "child").mkdir()
    async with writer(root) as (_, registry):
        if kind == "substitute":
            (root / "real").rename(root / "was-real")
            (root / "real").symlink_to(sibling)
        path = {"inside": "alias/new.txt", "ancestor": "alias/child/new.txt"}.get(
            kind, "real/new.txt"
        )
        with pytest.raises(ToolError) as error:
            await create(registry, path)
        assert error.value.code == "workspace_path_blocked"
    assert not (sibling / "new.txt").exists()
    assert not any(p.name == "new.txt" for p in root.rglob("*"))


@pytest.mark.parametrize("fault", ["write", "sync", "zero", "short", "size", "cancel"])
async def test_create_faults_leave_no_partial_file(tree, monkeypatch, fault):
    """Twin of the Windows cancelled-write and exclusive-while-writing fault controls."""
    from zoro.tools.workspace import posix, posix_create

    root, _ = tree
    flag = {}
    if fault == "write":
        monkeypatch.setattr(
            posix_create,
            "_write_chunk",
            lambda fd, data: (_ for _ in ()).throw(ToolError("workspace_limit", "injected")),
        )
    elif fault == "sync":

        def bad_sync(handle):
            raise ToolError("workspace_limit", "injected")

        monkeypatch.setattr(posix_create, "sync", bad_sync)
    elif fault in {"zero", "short"}:
        original = posix_create._write_chunk

        def broken(fd, data):
            if fault == "zero":
                return 0
            return original(fd, data) + 1  # Claims more progress than it made.

        monkeypatch.setattr(posix_create, "_write_chunk", broken)
    elif fault == "size":
        original_fstat = os.fstat

        def lying(fd):
            info = original_fstat(fd)
            if flag.get("written"):
                return os.stat_result((*info[:6], info.st_size + 1, *info[7:]))
            return info

        original = posix_create._write_chunk

        def mark(fd, data):
            flag["written"] = True
            return original(fd, data)

        monkeypatch.setattr(posix_create, "_write_chunk", mark)
        monkeypatch.setattr(posix_create.os, "fstat", lying)
    async with writer(root) as (cap, registry):
        if fault == "cancel":
            entered, release = asyncio.Event(), threading.Event()
            loop = asyncio.get_running_loop()
            original = posix_create.sync

            def held(handle):
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(10)
                return original(handle)

            monkeypatch.setattr(posix_create, "sync", held)
            task = asyncio.create_task(create(registry, "partial.txt", "x" * 100))
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(ToolError):
                await create(registry, "partial.txt", "x" * 100)
    monkeypatch.undo()
    del posix
    assert sorted(p.name for p in root.iterdir()) == ["data.txt"]


async def test_create_cleanup_failure_wins_over_cancellation(tree, monkeypatch):
    from zoro.tools.workspace import posix_create

    root, _ = tree
    entered, release = asyncio.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    original = posix_create._write_chunk

    def held(fd, data):
        count = original(fd, data)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(10)
        return count

    def failed(*args):
        raise ToolError("workspace_limit", "injected")

    monkeypatch.setattr(posix_create, "_write_chunk", held)
    monkeypatch.setattr(posix_create, "_delete", failed)
    async with writer(root) as (_, registry):
        task = asyncio.create_task(create(registry, "new.txt"))
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        await asyncio.sleep(0)
        release.set()
        with pytest.raises(ToolError) as error:
            await task
        assert error.value.code == "workspace_cleanup_failed"


@pytest.mark.parametrize("phase", ["abort", "completed"])
async def test_create_close_failure_is_uncertain_and_retires_grant(tree, monkeypatch, phase):
    from zoro.tools.workspace import posix, posix_create

    root, _ = tree
    close = posix.Handle.close
    created = set()
    original_new = posix_create.new_file

    def tracked(parent, leaf, mode=0o666):
        handle = original_new(parent, leaf, mode)
        created.add(handle.value)
        return handle

    def failed_close(handle):
        value = handle.value
        close(handle)  # Really closed; the failure is only reported.
        if value in created:
            raise ToolError("workspace_limit", "injected close failure")

    monkeypatch.setattr(posix_create, "new_file", tracked)
    monkeypatch.setattr(posix.Handle, "close", failed_close)
    if phase == "abort":
        monkeypatch.setattr(
            posix_create,
            "_write_chunk",
            lambda fd, data: (_ for _ in ()).throw(ToolError("workspace_limit", "injected")),
        )
    async with writer(root) as (cap, registry):
        with pytest.raises(ToolError) as error:
            await create(registry, "new.txt")
        assert error.value.code == "workspace_cleanup_failed"
        with pytest.raises(ToolError, match="closed"):
            await create(registry, "other.txt")


async def test_create_permission_denial(tree):
    """Twin of the sharing/ACL create denial: a read-only folder refuses, visibly."""
    root, _ = tree
    (root / "ro").mkdir()
    (root / "ro").chmod(0o555)
    try:
        async with writer(root) as (_, registry):
            with pytest.raises(ToolError) as error:
                await create(registry, "ro/new.txt")
            assert error.value.code == "workspace_access_denied"
    finally:
        (root / "ro").chmod(0o755)
    assert list((root / "ro").iterdir()) == []
