"""A folder sorted by type becomes a rule (D187): learned only when the listing proves it, repeated
without a model on the files of that day, with the same card, and taken back like any change."""

import json
import sys

import pytest
import pytest_asyncio
from test_memory_shell import Rig
from test_task_run import home, opened  # noqa: F401
from workspace_platform import REAL_WORKSPACE

from zoro.intelligence.generative.base import Generation
from zoro.memory import sorting
from zoro.memory.skills import Step

NAMES = ("a.pdf", "b.PDF", "c.jpg", "note", "d.xyz")


def listing(*names, folder=".", complete=True, folders=()):
    before = "" if folder == "." else folder + "/"
    entries = [{"path": before + n, "kind": "file"} for n in names]
    entries += [{"path": before + n, "kind": "directory"} for n in folders]
    return {"path": folder, "entries": entries, "complete": complete}


def moves(*pairs):
    return [{"from": a, "to": b} for a, b in pairs]


GOOD = moves(("a.pdf", "Docs/a.pdf"), ("b.PDF", "Docs/b.PDF"), ("c.jpg", "Pictures/c.jpg"))


def test_the_rule_is_learned_and_makes_a_new_plan_for_new_files():
    folder, rule = sorting.learn("Sort by type", listing(*NAMES), GOOD)
    assert (folder, rule) == (".", "pdf: Docs; jpg: Pictures")
    assert sorting.plan(folder, rule, listing("z.jpg", "old.zip", folders=["x.pdf"])) == moves(
        ("z.jpg", "Pictures/z.jpg")
    )
    inside = listing("a.pdf", "b.pdf", folder="in")
    pair = moves(("in/a.pdf", "in/Docs/a.pdf"), ("in/b.pdf", "in/Docs/b.pdf"))
    assert sorting.learn("Sort in", inside, pair) == ("in", "pdf: Docs")
    assert sorting.plan("in", "pdf: Docs", inside) == pair


@pytest.mark.parametrize(
    ("goal", "seen", "made"),
    [
        ("Sort", None, GOOD),
        ("Sort", listing(*NAMES, complete=False), GOOD),
        ("Sort", listing(*NAMES, "left.pdf"), GOOD),  # One pdf stayed: not by type.
        ("Move a.pdf and the others away", listing(*NAMES), GOOD),
        ("Sort", listing(*NAMES), [*GOOD, {"from": "note", "to": "Docs/note"}]),
        ("Sort", listing(*NAMES), moves(("a.pdf", "Docs/a.pdf"), ("b.PDF", "Pictures/b.PDF"))),
        ("Sort", listing(*NAMES), moves(("a.pdf", "Docs/new.pdf"), ("b.PDF", "Docs/b.PDF"))),
        ("Sort", listing(*NAMES), moves(("a.pdf", "D/x/a.pdf"), ("b.PDF", "D/x/b.PDF"))),
        ("Sort", listing(*NAMES), moves(("a.pdf", "D; e: f/a.pdf"), ("b.PDF", "D; e: f/b.PDF"))),
        ("Sort", listing(*NAMES), moves(("c.jpg", "Pictures/c.jpg"))),
        ("Sort", listing(*NAMES), "moves"),
    ],
)
def test_anything_that_type_alone_does_not_explain_is_not_learned(goal, seen, made):
    assert sorting.learn(goal, seen, made) is None


def test_a_folder_that_was_not_seen_whole_makes_no_plan():
    assert sorting.plan(".", "pdf: Docs", listing("a.pdf", complete=False)) is None
    assert sorting.plan(".", "pdf: Docs", listing("a.pdf", folder="other")) is None


@pytest.mark.parametrize(
    "rule", ["", "pdf", "pdf: ../x", "pdf: a/b", "PDF: Docs", "pdf: Docs; pdf: Else", "pdf:  D", 7]
)
def test_a_step_takes_only_a_plain_rule(rule):
    with pytest.raises(ValueError):
        Step(tool="workspace.organise", args={"folder": ".", "rule": rule})
    with pytest.raises(ValueError):
        Step(tool="workspace.organise", args={"folder": ".", "rule": "pdf: Docs", "moves": "x"})
    with pytest.raises(ValueError):
        Step(tool="workspace.organise", args={"folder": "../up", "rule": "pdf: Docs"})


def test_two_rules_become_one_and_the_newer_wins():
    assert sorting.join("pdf: Docs; jpg: Pictures", "mp3: Music; pdf: Papers") == (
        "mp3: Music; pdf: Papers; jpg: Pictures"
    )


# ------------------------------------------------------------------ in the window


def WINDOW(test):
    linux = pytest.mark.skipif(sys.platform == "win32", reason="Linux only for now")
    return REAL_WORKSPACE(linux(test))


class Sorter:
    """Lists the folder, moves what it is told, and says so."""

    def __init__(self, made):
        self.calls, self.made = 0, made

    async def generate(self, request):
        self.calls += 1
        step = [
            {"kind": "tool", "call": {"name": "workspace.list", "arguments": {"path": "."}}},
            {
                "kind": "tool",
                "call": {"name": "workspace.organise", "arguments": {"moves": self.made}},
            },
        ]
        if self.calls <= 2:
            return Generation(data=step[self.calls - 1])
        return Generation(data={"kind": "finish", "result": "Sorted.", "evidence_call_ids": []})


class NoModel:
    calls = 0

    async def generate(self, request):
        self.calls += 1
        return Generation(data={"kind": "finish", "result": "The model went on."})


@pytest_asyncio.fixture
async def sorted_once(home, tmp_path):  # noqa: F811
    root = tmp_path / "Downloads"
    root.mkdir()
    for name in NAMES:
        (root / name).write_text(name)
    async with opened(root, tmp_path, Sorter(GOOD)) as session:
        r = Rig(tmp_path)
        r.h.session = session
        await r.start()
        r.h.core.submit("Sort my downloads by type")
        card = await r.h.pending()
        r.h.core.approve(card["call_id"])
        await r.h.finished()
        assert r.h.view()["result"]["status"] == "completed", r.h.view()["result"]
        yield r, root
        await r.stop()


async def saved(rig):
    assert (await rig.ask("skill.propose")) == {"ok": True, "decision": True}
    shown = dict(rig.decision()["facts"])
    await rig.decided(True)
    return shown


@WINDOW
async def test_the_same_words_sort_new_files_without_a_model_after_the_same_card(sorted_once):
    rig, root = sorted_once
    shown = await saved(rig)
    assert "pdf to Docs" in shown["Steps"] and "a.pdf" not in json.dumps(shown)
    rig.h.session.model = model = NoModel()
    for name in ("new.pdf", "sea.jpg", "keep.txt"):
        (root / name).write_text(name)
    rig.h.core.submit("sort my downloads by type")
    card = await rig.h.pending()
    assert card["tool"] == "workspace.organise" and "2 files" in card["line"]
    assert (root / "new.pdf").exists()  # Nothing moves before the yes.
    rig.h.core.approve(card["call_id"])
    await rig.h.finished()
    result = rig.h.view()["result"]
    assert result["status"] == "completed" and model.calls == 0, result
    assert "1 file to Docs, 1 file to Pictures" in result["text"]
    assert (root / "Docs/new.pdf").exists() and (root / "Pictures/sea.jpg").exists()
    assert (root / "keep.txt").exists() and (root / "note").exists()


@WINDOW
async def test_nothing_to_sort_says_so_and_a_no_changes_nothing(sorted_once):
    rig, root = sorted_once
    await saved(rig)
    rig.h.session.model = model = NoModel()
    rig.h.core.submit("Sort my downloads by type")
    await rig.h.finished()
    result = rig.h.view()["result"]
    assert result["status"] == "completed" and "nothing to sort" in result["text"].lower()
    (root / "new.pdf").write_text("x")
    rig.h.core.submit("Sort my downloads by type")
    card = await rig.h.pending()
    rig.h.core.deny(card["call_id"])
    await rig.h.finished()
    assert (root / "new.pdf").exists() and model.calls == 0


@WINDOW
async def test_a_name_that_is_taken_goes_to_the_model_and_nothing_is_overwritten(sorted_once):
    rig, root = sorted_once
    await saved(rig)
    rig.h.session.model = model = NoModel()
    (root / "a.pdf").write_text("another a")
    rig.h.core.submit("Sort my downloads by type")
    await rig.h.finished()
    assert model.calls >= 1 and (root / "Docs/a.pdf").read_text() == "a.pdf"
    assert (root / "a.pdf").read_text() == "another a"
