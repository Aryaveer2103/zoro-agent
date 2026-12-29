"""The shadow copy behind Rehearsal and Rewind (D154), on real files in a throwaway folder."""

import os
import sys

import pytest

from zoro.task import shadow as shadow_module
from zoro.task.shadow import Shadow, ShadowError, Tree, take_back

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux only for now")


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(shadow_module, "SPARE_BYTES", 0)
    real = tmp_path / "real"
    (real / "notes").mkdir(parents=True)
    (real / "notes/a.txt").write_text("one\ntwo\n")
    (real / "old.txt").write_text("to remove\n")
    (real / "photo.bin").write_bytes(bytes(range(256)))
    os.chmod(real / "photo.bin", 0o640)
    return real


def everything(root):
    return {
        str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mode & 0o777)
        for p in root.rglob("*")
        if p.is_file()
    }


def edit(copy):
    (copy / "notes/a.txt").write_text("one\nTWO\n")
    (copy / "old.txt").unlink()
    (copy / "photo.bin").rename(copy / "notes/photo.bin")
    (copy / "new/deep").mkdir(parents=True)
    (copy / "new/deep/b.txt").write_text("fresh\n")


def test_nothing_real_changes_until_applied_and_everything_can_be_taken_back(folder, tmp_path):
    before = everything(folder)
    shadow = Shadow.make(folder, tmp_path / "copy")
    assert everything(tmp_path / "copy") == before and shadow.changes() == []
    edit(tmp_path / "copy")
    changes = shadow.changes()
    assert everything(folder) == before
    shown = shadow.describe(changes)
    assert "MOVE photo.bin -> notes/photo.bin" in shown
    assert {"CHANGE notes/a.txt (8 bytes)", "REMOVE old.txt (10 bytes)", "  +TWO"} <= set(shown)
    assert "NEW new/deep/b.txt (6 bytes)" in shown
    shadow.apply(changes, tmp_path / "store")
    assert everything(folder) == everything(tmp_path / "copy")
    done, left = take_back(tmp_path / "store")
    assert everything(folder) == before and left == [] and len(done) == len(changes)
    assert not (folder / "new").exists()
    assert take_back(tmp_path / "store")[1] == []  # A second time changes nothing.
    assert everything(folder) == before


def test_a_real_file_that_changed_meanwhile_stops_everything(folder, tmp_path):
    shadow = Shadow.make(folder, tmp_path / "copy")
    edit(tmp_path / "copy")
    (folder / "old.txt").write_text("the person wrote this\n")
    now = everything(folder)
    with pytest.raises(ShadowError, match=r"changed in the meantime.*old\.txt"):
        shadow.apply(shadow.changes(), tmp_path / "store")
    assert everything(folder) == now


def test_a_new_file_never_replaces_one_the_person_made(folder, tmp_path):
    shadow = Shadow.make(folder, tmp_path / "copy")
    (tmp_path / "copy/b.txt").write_text("mine")
    (folder / "b.txt").write_text("theirs")
    with pytest.raises(ShadowError):
        shadow.apply(shadow.changes(), tmp_path / "store")
    assert (folder / "b.txt").read_text() == "theirs"


def test_links_are_never_followed(folder, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    (folder / "door").symlink_to(outside)
    (folder / "file-door").symlink_to(outside / "secret.txt")
    (folder / ".git").mkdir()
    shadow = Shadow.make(folder, tmp_path / "copy")
    assert sorted(shadow.start.left_alone) == [".git", "door", "file-door"]
    assert "secret" not in str(everything(tmp_path / "copy"))
    (tmp_path / "copy/door").mkdir()
    (tmp_path / "copy/door/planted.txt").write_text("x")
    with pytest.raises(ShadowError, match="leaves alone"):
        shadow.changes()
    with Tree(folder) as tree, pytest.raises(ShadowError):
        tree.look("door/secret.txt")


def test_a_folder_swapped_for_a_link_during_the_apply_is_refused(folder, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("one\ntwo\n")
    shadow = Shadow.make(folder, tmp_path / "copy")
    (tmp_path / "copy/notes/a.txt").write_text("changed")
    changes = shadow.changes()
    (folder / "notes/a.txt").unlink()
    (folder / "notes").rmdir()
    (folder / "notes").symlink_to(outside)
    with pytest.raises(ShadowError):
        shadow.apply(changes, tmp_path / "store")
    assert (outside / "a.txt").read_text() == "one\ntwo\n"


def test_links_made_in_the_rehearsal_are_never_applied(folder, tmp_path):
    shadow = Shadow.make(folder, tmp_path / "copy")
    (tmp_path / "copy/evil").symlink_to("/etc/passwd")
    with pytest.raises(ShadowError, match="links or special files"):
        shadow.changes()


def test_taking_back_leaves_a_file_the_person_changed_later(folder, tmp_path):
    shadow = Shadow.make(folder, tmp_path / "copy")
    edit(tmp_path / "copy")
    shadow.apply(shadow.changes(), tmp_path / "store")
    (folder / "notes/a.txt").write_text("my later words")
    done, left = take_back(tmp_path / "store")
    assert left == ["notes/a.txt: changed since then"]
    assert (folder / "notes/a.txt").read_text() == "my later words"
    assert (folder / "old.txt").exists() and "old.txt" in done


def test_size_limits_and_a_long_difference(folder, tmp_path, monkeypatch):
    shadow = Shadow.make(folder, tmp_path / "copy")
    (tmp_path / "copy/notes/a.txt").write_text("".join(f"{i}\n" for i in range(1000)))
    shown = shadow.describe(shadow.changes(), lines=50)
    assert shown[1].startswith("CHANGE") and "left out" in shown[0] and len(shown) == 2
    monkeypatch.setattr(shadow_module, "MAX_FILES", 2)
    with pytest.raises(ShadowError, match="too large"):
        Shadow.make(folder, tmp_path / "again")


@pytest.mark.parametrize("after", [b"a\rb\n", b"a\nb", "a\u2028b\n".encode()])
def test_text_difference_keeps_line_boundaries_visible(after):
    rows = shadow_module._difference(b"a\nb\n", after)
    assert rows and all(row.isprintable() for row in rows)


def test_a_permission_only_change_names_both_modes(folder, tmp_path):
    tree = Shadow.make(folder, tmp_path / "staged")
    (tree.copy / "photo.bin").chmod(0o750)
    assert "0640 to 0750" in " ".join(tree.describe(tree.changes()))
