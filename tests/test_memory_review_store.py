"""Independent review of Phase 6 (store side): wipe and run artifacts, export staging, delete
versus the open WAL, secret filtering of URLs and other persisted fields, skill placeholder
expansion and revision bounds. Every test here was written red first against the reviewed build."""

import json
import os
import sqlite3
import subprocess
import sys
import tracemalloc
from pathlib import Path

import pytest
import pytest_asyncio
from memory_fixtures import Step, make_state, view

from zoro.agent.state import Observation
from zoro.memory import privacy, schema, skills
from zoro.memory.errors import MemoryRefused, MemoryStoreError
from zoro.memory.replay import _render
from zoro.memory.service import MemoryService
from zoro.session import write_state

KEY = "sk-" + "A" * 24  # A synthetic key-shaped value; it opens nothing.


@pytest_asyncio.fixture
async def mem(tmp_path):
    service = await MemoryService.open(tmp_path / "m" / "zoro-memory.db")
    yield service
    await service.close()


def open_bytes(service) -> bytes:
    """The database file and its WAL as they are right now, with the service still open."""
    path = service.path
    wal = path.with_name(path.name + "-wal")
    return path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")


def hex_dir(root: Path, name: str | None = None) -> Path:
    folder = root / (name or os.urandom(16).hex())
    folder.mkdir(parents=True)
    return folder


# ------------------------------------------------------------------ 1. wipe and run artifacts


def plant(root: Path, goal="zqOldGoal", page="zqOldPage") -> Path:
    """An old run folder as write_state and the browser leave it, with no row in any database."""
    state = make_state(goal)
    state.observations.append(
        Observation(call_id="page", tool="browser.get_page_state", data={"text": page})
    )
    path = write_state(state, root)
    (path.parent / ("screenshot-" + os.urandom(16).hex() + ".png")).write_bytes(
        b"\x89PNG " + page.encode()
    )
    return path


async def test_wipe_removes_run_artifacts_whose_rows_were_pruned_or_never_existed(mem, tmp_path):
    root = tmp_path / "artifacts"
    old = plant(root, "zqPrunedGoal", "zqPrunedPage")  # No row: pruned, deleted or from before.
    kept = make_state("zqKeptGoal")
    live = write_state(kept, root)
    await mem.record_run(kept)
    done = await mem.wipe(root)
    assert not old.parent.exists() and not live.parent.exists()
    assert done["artifact_folders"] == 2 and done["artifact_items_left"] == 0


async def test_wipe_touches_only_zoro_run_folders_and_only_their_known_files(mem, tmp_path):
    root = tmp_path / "artifacts"
    plant(root)
    (root / "evals").mkdir()
    (root / "evals" / "results.json").write_text("an eval result", encoding="utf-8")
    (root / "notes.txt").write_text("not a run", encoding="utf-8")
    stranger = hex_dir(root)  # Looks like a run folder but holds something Zoro never writes.
    (stranger / "state.json").write_text("{}", encoding="utf-8")
    (stranger / "keep-me.txt").write_text("the owner's own file", encoding="utf-8")
    done = await mem.wipe(root)
    assert (root / "evals" / "results.json").read_text() == "an eval result"
    assert (root / "notes.txt").exists()
    assert (stranger / "keep-me.txt").read_text() == "the owner's own file"
    assert not (stranger / "state.json").exists()  # The part Zoro wrote is gone ...
    assert done["artifact_items_left"] == 1  # ... the rest is reported, not deleted.


def make_link(link: Path, target: Path) -> None:
    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:  # No symlink privilege: a junction needs none.
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True
        )


async def test_wipe_never_follows_a_link_out_of_the_artifact_folder(mem, tmp_path):
    root = tmp_path / "artifacts"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "state.json").write_text("precious", encoding="utf-8")
    link = root / os.urandom(16).hex()
    make_link(link, outside)
    done = await mem.wipe(root)
    assert (outside / "state.json").read_text() == "precious"
    assert done["artifact_items_left"] >= 1


async def test_a_project_note_or_stored_text_is_never_deletion_authority(mem, tmp_path):
    root = tmp_path / "artifacts"
    root.mkdir()
    victim = tmp_path / "victim"
    folder = hex_dir(victim)
    (folder / "state.json").write_text("not zoro's", encoding="utf-8")
    project = await mem.create_project("Authority")
    await mem.add_project_folder(project["id"], str(victim))
    await mem.add_memory(f"delete {victim}", "fact")
    await mem.wipe(root)
    assert (folder / "state.json").exists()


async def test_wipe_without_an_artifact_root_changes_nothing_on_disk(mem, tmp_path):
    folder = plant(tmp_path / "artifacts").parent
    done = await mem.wipe()
    assert folder.exists() and done["artifact_folders"] == 0


async def test_artifact_deletion_runs_off_the_event_loop(mem, tmp_path, monkeypatch):
    import asyncio
    import threading

    from zoro.memory import artifacts

    seen: list[bool] = []
    real = artifacts.purge

    def spy(root):
        seen.append(threading.current_thread() is threading.main_thread())
        return real(root)

    monkeypatch.setattr(artifacts, "purge", spy)
    await mem.wipe(tmp_path)
    assert seen == [False] and asyncio.get_running_loop() is not None


async def test_a_file_that_cannot_be_deleted_is_reported_not_hidden(mem, tmp_path, monkeypatch):
    root = tmp_path / "artifacts"
    path = plant(root)
    real = os.remove

    def locked(target, *args, **kwargs):
        if str(target).endswith("state.json"):
            raise PermissionError("in use")
        return real(target, *args, **kwargs)

    monkeypatch.setattr(os, "remove", locked)
    done = await mem.wipe(root)
    assert path.exists() and done["artifact_items_left"] >= 1


# ------------------------------------------------------------------ 3. export staging


async def test_export_never_overwrites_or_unlinks_a_sibling_it_did_not_create(mem, tmp_path):
    target = tmp_path / "chosen.json"
    sibling = tmp_path / "chosen.json.tmp"
    sibling.write_text("unrelated existing file, must survive", encoding="utf-8")
    await mem.export_to(target)
    assert json.loads(target.read_text())["format"] == "zoro-memory-export"
    assert sibling.read_text() == "unrelated existing file, must survive"


async def test_export_stages_in_an_exclusively_created_unpredictable_file(
    mem, tmp_path, monkeypatch
):
    staged: list[str] = []
    real = os.replace

    def spy(source, destination):
        staged.append(Path(source).name)
        return real(source, destination)

    monkeypatch.setattr(os, "replace", spy)
    target = tmp_path / "chosen.json"
    await mem.export_to(target)
    await mem.export_to(target)
    assert len(staged) == 2 and staged[0] != staged[1]
    assert all(name != "chosen.json.tmp" for name in staged)
    assert sorted(p.name for p in tmp_path.iterdir() if p.name != "m") == ["chosen.json"]


async def test_a_failed_export_removes_only_its_own_staging_file(mem, tmp_path, monkeypatch):
    sibling = tmp_path / "chosen.json.tmp"
    sibling.write_text("mine", encoding="utf-8")
    other = tmp_path / "other.json.tmp"
    other.write_text("also mine", encoding="utf-8")
    before = {p.name for p in tmp_path.iterdir()}

    def broken(source, destination):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(OSError):
        await mem.export_to(tmp_path / "chosen.json")
    assert {p.name for p in tmp_path.iterdir()} == before
    assert sibling.read_text() == "mine" and other.read_text() == "also mine"


# ------------------------------------------------------------------ 4. delete versus the open WAL


async def seeded(mem):
    """One of every deletable record, each with its own marker word."""
    state = make_state("zqwalrun goal", answer="zqwalrunanswer done")
    await mem.record_run(state)
    made = await mem.add_memory("zqwalmemory", "fact")
    draft = skills.draft_from_run(
        make_state(
            "zqwalskillgoal",
            [
                Step("workspace.read", {"path": "zqwalpath/a.txt"}, data={"text": "x"}),
                Step("workspace.read", {"path": "zqwalpath/b.txt"}, data={"text": "y"}),
            ],
        )
    )
    skill = await mem.save_skill(draft, "zqwalskill", "zqwalskilldesc")
    project = await mem.create_project("zqwalproject", "zqwalprojectdesc")
    folder = await mem.add_project_folder(project["id"], "C:\\zqwalfolder")
    return state, made, skill, project, folder


async def test_deleting_a_record_leaves_no_plaintext_in_the_open_file_or_wal(mem):
    state, made, skill, project, folder = await seeded(mem)
    markers = (
        b"zqwalrun",
        b"zqwalmemory",
        b"zqwalskill",
        b"zqwalpath",
        b"zqwalproject",
        b"zqwalfolder",
    )
    assert all(m in open_bytes(mem) for m in markers)  # Before: they are there to be found.
    assert await mem.delete_run(state.task_id)
    assert await mem.delete_memory(made["id"])
    assert await mem.delete_skill(skill["id"])
    assert await mem.remove_project_folder(project["id"], folder["id"])
    await mem.delete_project(project["id"])
    left = [m.decode() for m in markers if m in open_bytes(mem)]
    assert left == []  # While the service is still open, not only after close.


@pytest.mark.parametrize("which", ["run", "memory", "skill", "project"])
async def test_each_delete_clears_the_wal_before_it_reports_success(mem, which):
    state, made, skill, project, _ = await seeded(mem)
    marker = {
        "run": b"zqwalrun",
        "memory": b"zqwalmemory",
        "skill": b"zqwalskill",
        "project": b"zqwalprojectdesc",
    }[which]
    deleting = {
        "run": lambda: mem.delete_run(state.task_id),
        "memory": lambda: mem.delete_memory(made["id"]),
        "skill": lambda: mem.delete_skill(skill["id"]),
        "project": lambda: mem.delete_project(project["id"]),
    }[which]
    await deleting()
    assert marker not in open_bytes(mem)


async def test_a_pruned_run_does_not_linger_in_the_wal(tmp_path):
    service = await MemoryService.open(tmp_path / "p.db", max_runs=1)
    try:
        await service.record_run(make_state("zqprunedfirst goal"))
        await service.record_run(make_state("second goal"))  # Prunes the first.
        assert b"zqprunedfirst" not in open_bytes(service)
    finally:
        await service.close()


async def test_contention_is_reported_and_the_wal_is_cleared_once_it_lifts(mem):
    state, *_ = await seeded(mem)
    reader = sqlite3.connect(mem.path)
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM runs").fetchone()  # An outside reader pins the old WAL.
    await mem.add_memory("zqmoved on", "fact")  # A later commit the reader's snapshot predates.
    with pytest.raises(MemoryStoreError) as caught:
        await mem.delete_run(state.task_id)
    assert "recovery log" in str(caught.value)
    assert await mem.get_run(state.task_id) is None  # The deletion itself did happen.
    reader.rollback()
    reader.close()
    await mem.counts()  # The next job clears what the first could not.
    assert b"zqwalrun" not in open_bytes(mem)


# ------------------------------------------------------------------ 5. secrets in URLs and fields


@pytest.mark.parametrize(
    "url",
    [
        f"https://example.test/{KEY}",
        f"https://example.test/a/{KEY}/b",
        "https://example.test/%73k-" + "A" * 24,  # Percent-encoded 's'.
        f"https://example.test/app;jsessionid={KEY}",
        f"https://{KEY}.example.test/x",
    ],
)
def test_safe_url_filters_the_path_the_same_way_as_everything_else(url):
    shown = privacy.safe_url(url)
    assert "a" * 24 not in shown.lower() and "jsessionid" not in shown
    assert shown.startswith("https://")


def test_safe_url_keeps_an_ordinary_address_exactly():
    assert privacy.safe_url("https://u:p@shop.example.com:8443/a/b?token=abc#f") == (
        "https://shop.example.com:8443/a/b"
    )


async def test_a_key_in_a_visited_or_result_url_is_in_no_stored_view(mem):
    page = view(f"https://example.test/{KEY}", ("e1", "button", "Go"))
    source = make_state(
        "open page",
        [
            Step("browser.navigate", {"url": f"https://example.test/{KEY}"}, data=page),
            Step("browser.get_page_state", {}, data={**page, "title": f"Welcome {KEY}"}),
        ],
    )
    await mem.record_run(source)
    found = await mem.get_run(source.task_id)
    shown = json.dumps(found) + await mem.export_text()
    shown += json.dumps(await mem.search_runs("example")) + json.dumps(await mem.list_runs())
    assert "A" * 24 not in shown
    assert "A" * 24 not in open_bytes(mem).decode("latin-1")


async def test_a_key_in_any_other_persisted_history_field_is_redacted(mem):
    page = view("https://example.test/ok", ("e1", "button", f"Pay {KEY}"))
    source = make_state(
        f"goal {KEY}",
        [
            Step("browser.click", {"element_id": "e1"}, data=page),
            Step("browser.select", {"element_id": "e1", "label": f"label {KEY}"}, data=page),
            Step("browser.wait_for", {"text": f"text {KEY}"}, data=page),
            Step("workspace.read", {"path": f"dir/{KEY}.txt"}, data={"path": f"dir/{KEY}.txt"}),
        ],
        answer=f"answer {KEY}",
    )
    await mem.record_run(source)
    stored = json.dumps(await mem.get_run(source.task_id)) + await mem.export_text()
    assert "A" * 24 not in stored


def test_a_skill_is_refused_when_its_address_holds_a_key_and_never_saved_redacted():
    page = view(f"https://example.test/{KEY}", ("e1", "button", "Go"))
    state = make_state(
        "a goal",
        [
            Step("browser.navigate", {"url": f"https://example.test/{KEY}"}, data=page),
            Step("browser.click", {"element_id": "e1"}, data=page),
        ],
    )
    with pytest.raises(MemoryRefused):
        skills.draft_from_run(state)


def test_a_skill_offer_never_shows_a_key_from_the_goal_as_its_name():
    page = view("https://example.test/ok", ("e1", "button", "Go"))
    draft = skills.draft_from_run(
        make_state(
            f"use {KEY} to open the page",
            [
                Step("browser.navigate", {"url": "https://example.test/ok"}, data=page),
                Step("browser.click", {"element_id": "e1"}, data=page),
            ],
        )
    )
    assert "A" * 24 not in draft.name


# ------------------------------------------------------------------ 6. placeholder substitution


def a_plan(*steps, count=3):
    params = [skills.Param(name=f"text_{i}") for i in range(1, count + 1)]
    return skills.SkillPlan(params=params, steps=list(steps))


def typing(template):
    return skills.Step(
        tool="browser.type", args={"text": template}, target=skills.Target(role="textbox", name="N")
    )


def test_a_substituted_value_never_becomes_a_new_placeholder():
    bound = {"text_1": "{text_2}", "text_2": "{text_3}", "text_3": "plain"}
    assert _render("{text_1}", bound) == "{text_2}"
    assert _render("a {text_2} b {text_1}", bound) == "a {text_3} b {text_2}"
    assert _render("{text_3}{text_3}", bound) == "plainplain"
    assert _render("{unknown}", bound) == "{unknown}"


def test_chained_placeholders_cannot_multiply_into_a_huge_argument():
    plan = a_plan(typing("{text_1}"))
    bound = skills.bind_params(
        plan, {"text_1": "{text_2}" * 100, "text_2": "{text_3}" * 100, "text_3": "x" * 1000}
    )
    assert len(_render("{text_1}", bound)) == 800


def test_the_rendered_size_is_checked_before_anything_is_built():
    template = "{text_1}" * 60  # 60 x 1,000 characters: far over the limit.
    bound = {"text_1": "y" * 1000}
    tracemalloc.start()
    try:
        with pytest.raises(MemoryRefused):
            _render(template * 400, bound)  # Would be 24 million characters if it were built.
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4_000_000  # Other threads of the test run are counted too.


async def test_a_replay_whose_arguments_would_be_too_large_is_refused_before_it_starts(mem):
    step = skills.Step(
        tool="browser.navigate", args={"url": "https://example.test/" + "{text_1}" * 40}
    )
    draft = skills.SkillDraft(
        name="big",
        description="",
        plan=a_plan(step, skills.Step(tool="browser.get_page_state"), count=1),
        source_run_id="a" * 32,
        tools=("browser.get_page_state", "browser.navigate"),
        summary=("1.",),
    )
    saved = await mem.save_skill(draft, "big", "")
    with pytest.raises(MemoryRefused) as caught:
        await mem.skill_for_replay(saved["id"], {"text_1": "z" * 1000})
    assert "too large" in str(caught.value)
    ok = await mem.skill_for_replay(saved["id"], {"text_1": "z" * 10})
    assert ok.skill_id == saved["id"]


def test_a_plan_argument_cannot_itself_be_enormous():
    with pytest.raises(ValueError):
        skills.Step(tool="browser.navigate", args={"url": "https://example.test/" + "a" * 600})


# ------------------------------------------------------------------ 8. revision bounds


async def test_the_edit_that_would_pass_the_revision_limit_is_refused_and_nothing_is_lost(mem):
    made = await mem.add_memory("start", "preference")
    for i in range(schema.MAX_REVISIONS):
        await mem.edit_memory(made["id"], f"wording {i}")
    with pytest.raises(MemoryRefused) as caught:
        await mem.edit_memory(made["id"], "one too many")
    assert str(schema.MAX_REVISIONS) in str(caught.value)
    got = await mem.get_memory(made["id"])
    assert got["content"] == f"wording {schema.MAX_REVISIONS - 1}"
    assert got["revisions_total"] == schema.MAX_REVISIONS
    assert len(got["revisions"]) == schema.REVISION_PAGE and got["revisions_more"]
    assert (await mem.counts())["memory_revisions"] == schema.MAX_REVISIONS


def count_revision_rows(path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT COUNT(*) FROM memory_revisions").fetchone()[0]
    finally:
        conn.close()


async def test_an_existing_over_limit_history_is_paged_without_loss(tmp_path):
    path = tmp_path / "legacy.db"
    first = await MemoryService.open(path)
    made = await first.add_memory("current", "preference")
    await first.close()
    conn = sqlite3.connect(path)
    conn.executemany(
        "INSERT INTO memory_revisions(memory_id, revision, changed_at, content, confidence,"
        " source_kind, source_ref, reason) VALUES (?, ?, 'x', ?, 'stated', 'viewer', 'ref',"
        " 'edited by you')",
        [(made["id"], n, f"legacy {n}") for n in range(1, 106)],
    )
    conn.execute("UPDATE memories SET edits = 105 WHERE id = ?", (made["id"],))
    conn.commit()
    conn.close()
    again = await MemoryService.open(path)
    try:
        seen: list[str] = []
        offset = 0
        while True:
            page = await again.get_memory(made["id"], revisions_offset=offset)
            assert len(page["revisions"]) <= schema.REVISION_PAGE and page["revisions_total"] == 105
            seen += [r["content"] for r in page["revisions"]]
            if not page["revisions_more"]:
                break
            offset += len(page["revisions"])
        assert seen == [f"legacy {n}" for n in range(1, 106)]  # All of them, in order.
        with pytest.raises(MemoryRefused):
            await again.edit_memory(made["id"], "grow it more")
        assert json.loads(await again.export_text())["memories"][0]["revisions"].__len__() == 105
        assert count_revision_rows(path) == 105
    finally:
        await again.close()


async def test_a_correction_cannot_exceed_the_revision_limit_either(mem):
    from zoro.memory import adapt

    made = await mem.add_memory("Put invoices in Archive", "preference")
    for i in range(schema.MAX_REVISIONS):
        await mem.edit_memory(made["id"], f"Put invoices in Archive {i}")
    state = make_state("file the invoices")
    await mem.record_run(state)
    proposal = await mem.propose_correction("No, put invoices in Finance.", run_id=state.task_id)
    assert isinstance(proposal, adapt.Correction)
    with pytest.raises(MemoryRefused):
        await mem.apply_correction(proposal)
    assert count_revision_rows(mem.path) == schema.MAX_REVISIONS


def test_the_revision_bounds_are_small_numbers():
    assert 1 <= schema.REVISION_PAGE <= schema.PAGE_SIZE
    assert schema.REVISION_PAGE <= schema.MAX_REVISIONS <= 50
    assert sys.version_info >= (3, 12)
