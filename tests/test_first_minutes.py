"""`zoro demo` and `zoro doctor` (D198, D199)."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from zoro import demo, doctor
from zoro.desktop.backend import DesktopError
from zoro.doctor import Finding

linux = pytest.mark.skipif(sys.platform != "linux", reason="Linux")


# The demo.


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    """Nothing here needs one, and an installation may be without (`--no-browser`)."""
    from zoro.tools.browser.playwright_backend import PlaywrightBackend

    async def start(_):
        raise AssertionError("a browser was started")

    monkeypatch.setattr(PlaywrightBackend, "__aenter__", start)


@linux
async def test_the_demo_really_sorts_and_really_takes_it_back(tmp_path):
    said, asked = [], []

    def ask(words):
        folder = next(tmp_path.glob("zoro-demo-*/Downloads"))
        asked.append(sorted(demo.look(folder)))
        return True

    assert await demo.demo(ask, said.append, tmp_path) == "undone"
    before, sorted_ = asked
    assert before == sorted(demo.FILES)  # Nothing had moved when Zoro asked.
    assert "Pictures/cat.jpg" in sorted_ and "Tables/budget.csv" in sorted_
    assert len(sorted_) == len(demo.FILES)
    text = "\n".join(said)
    assert '"cat.jpg -> Pictures/cat.jpg"' in text and "Moved or renamed 10 items" in text
    assert "byte for byte" in said[-1]
    assert list(tmp_path.iterdir()) == []  # Nothing is left behind.


@linux
async def test_a_no_in_the_demo_changes_nothing(tmp_path):
    said, after = [], []

    def ask(_):
        after.append(next(tmp_path.glob("zoro-demo-*/Downloads")))
        return False

    assert await demo.demo(ask, said.append, tmp_path) == "declined"
    assert "Nothing was changed" in said[-1] and len(after) == 1


@linux
async def test_the_demo_leaves_nothing_in_the_persons_undo_history(tmp_path, monkeypatch):
    home, place = tmp_path / "data", tmp_path / "tmp"
    home.mkdir()
    place.mkdir()
    monkeypatch.setenv("XDG_DATA_HOME", str(home))
    monkeypatch.setenv("LOCALAPPDATA", str(home))
    assert await demo.demo(lambda _: True, lambda _: None, place) == "undone"
    assert [p for p in home.rglob("*") if p.is_file()] == []


@linux
@pytest.mark.parametrize("breaks", ["open", "move"])
async def test_an_unusual_file_system_ends_the_demo_with_a_sentence(tmp_path, monkeypatch, breaks):
    from zoro.tools.workspace import posix_io, write_capability
    from zoro.tools.workspace.capability import WorkspaceConfigurationError

    if breaks == "open":

        async def no(_, root):
            raise WorkspaceConfigurationError("no renameat2")

        monkeypatch.setattr(write_capability.WorkspaceWriteCapability, "open", classmethod(no))
    else:

        def no_move(*_, **__):
            raise OSError(22, "Invalid argument")

        monkeypatch.setattr(posix_io.posix, "renameat2", no_move)
        monkeypatch.setattr(posix_io.os, "link", no_move)
    said = []
    assert await demo.demo(lambda _: True, said.append, tmp_path) == "failed"
    assert "Traceback" not in "".join(said) and "Error" not in said[-1]
    assert "--in FOLDER" in said[-1] and not any("Taken back" in line for line in said)
    assert list(tmp_path.iterdir()) == []


# The doctor.


async def test_a_check_that_breaks_is_a_finding_and_the_others_still_run():
    async def broken():
        raise RuntimeError("private words")

    async def fine():
        return [Finding("Voice", "ok", "there")]

    found = await doctor.examine((("Model", broken), ("Voice", fine)))
    assert [f.state for f in found] == ["fix", "ok"]
    assert "private words" not in "\n".join(found[0].lines())


@pytest.mark.parametrize("answer", ["", "y", "no", "YES please", "sure"])
def test_only_a_typed_yes_runs_a_fix(answer):
    ran = []
    wrong = [Finding("Desktop", "fix", "hidden", "Run: x", ("x", "true"))]
    doctor.offer(wrong, lambda _: answer, lambda _: None, lambda c: ran.append(c) or 0)
    assert ran == []


def test_yes_runs_exactly_the_shown_command_and_printed_fixes_are_never_run():
    ran, said = [], []
    wrong = [
        Finding("Voice", "fix", "PortAudio is missing", "Run: sudo apt install libportaudio2"),
        Finding("Desktop", "fix", "hidden", "Run: x true", ("x", "true")),
    ]
    doctor.offer(wrong, lambda _: "yes", said.append, lambda c: ran.append(c) or 0)
    assert ran == [("x", "true")] and "x true" in said[0]


def test_no_fix_that_needs_an_administrator_can_be_run():
    source = Path(doctor.__file__).read_text(encoding="utf-8")
    assert "_command(" in source
    assert all("sudo" not in line for line in source.splitlines() if "_command(" in line)
    for name in doctor._PACKAGES:
        for ids, start in (("arch", "sudo pacman"), ("ubuntu", "sudo apt"), ("fedora", "sudo dnf")):
            assert doctor.package(name, f'ID="{ids}"').startswith(f"Run: {start} ")
        assert "sudo" not in doctor.package(name, "ID=other")


async def test_no_model_and_an_unknown_model_have_one_fix_each():
    for name in ("", "nobody"):
        (found,) = await doctor.model(name)
        assert found.state == "fix" and found.fix


async def test_a_local_server_that_is_not_running_is_named(monkeypatch):
    import httpx

    def refused(request):
        raise httpx.ConnectError("no", request=request)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(refused))
    )
    (found,) = await doctor.model("ollama:qwen3")
    assert found.state == "fix" and found.fix == "Run: ollama serve"


class Desk:
    """Open windows: `trees` says how many named controls each shows; None hides everything."""

    def __init__(self, **trees):
        self.trees = trees

    def windows(self, limit):
        return [
            SimpleNamespace(hwnd=n, pid=1000 + n, process=app, app=app)
            for n, app in enumerate(self.trees)
        ]

    def tree(self, hwnd, nodes, depth):
        many = list(self.trees.values())[hwnd]
        if many is None:
            raise DesktopError("desktop_no_accessibility", "nothing")
        return SimpleNamespace(nodes=[SimpleNamespace(name="x")] * many)


def test_open_apps_that_hide_their_controls_are_named_with_their_command(monkeypatch):
    monkeypatch.setattr(doctor, "chromium_based", lambda pid: pid != 1002)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/usr/bin/{name}")
    desk = Desk(obsidian=1, chromium=30, gedit=None, slack=None)
    flag = "--force-renderer-accessibility"
    assert doctor.hiding(desk) == [("obsidian", f"obsidian {flag}"), ("slack", f"slack {flag}")]


@linux
def test_a_program_is_known_by_the_files_beside_it(monkeypatch, tmp_path):
    assert not doctor.chromium_based(os.getpid())
    assert not doctor.chromium_based(2**22 + 5)


def test_a_damaged_powers_file_is_a_finding(monkeypatch, tmp_path):
    monkeypatch.setattr(doctor.powers, "data_folder", lambda: tmp_path)
    (tmp_path / "powers.json").write_text("{broken")
    (found,) = doctor._permissions()
    assert found.state == "fix" and "powers.json" in found.words
