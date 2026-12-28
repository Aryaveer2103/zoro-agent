"""Phase 6.5: projects: named scopes for memory, skills and history. No cross-project leakage."""

import json
import sqlite3

import pytest
import pytest_asyncio
from memory_fixtures import Step, make_state, view

from zoro.memory import skills
from zoro.memory.errors import MemoryRefused
from zoro.memory.service import MemoryService

CART = "https://shop.example.com/cart"


@pytest_asyncio.fixture
async def mem(tmp_path):
    service = await MemoryService.open(tmp_path / "m" / "zoro-memory.db")
    yield service
    await service.close()


def sql(service, statement, params=()):
    conn = sqlite3.connect(service.path)
    try:
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def raw_bytes(service) -> bytes:
    path = service.path
    wal = path.with_name(path.name + "-wal")
    return path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")


async def two_projects(mem):
    """Pramaan and Atlas, each with a conflicting 'deadline' fact, a skill and a run."""
    a = await mem.create_project("Pramaan", "the audit project")
    b = await mem.create_project("Atlas", "the migration project")
    await mem.add_memory("The Pramaan deadline is Friday zqpramaanfact", "fact", a["id"])
    await mem.add_memory("The Atlas deadline is Monday zqatlasfact", "fact", b["id"])
    await mem.add_memory("I prefer short answers zqpersonalfact", "preference")
    page = view(CART, ("e1", "button", "Add"), ("e2", "button", "Send"))
    for project, label in ((a, "zqpramaanskill"), (b, "zqatlasskill")):
        state = make_state(
            "order",
            [
                Step("browser.navigate", {"url": CART}, data=page),
                Step("browser.click", {"element_id": "e1"}, data=page),
            ],
        )
        await mem.save_skill(skills.draft_from_run(state), label, label, project["id"])
        run = make_state(f"work on {label}", answer=f"done {label}")
        await mem.record_run(run, project_id=project["id"])
    return a, b


# ------------------------------------------------------------------ create, inspect, edit


async def test_a_project_has_a_name_a_description_and_counts_of_what_it_holds(mem):
    made = await mem.create_project("Solo", "a project with nothing in it yet")
    assert made["name"] == "Solo" and made["description"] == "a project with nothing in it yet"
    assert made["counts"] == {"memories": 0, "skills": 0, "runs": 0, "folders": 0}
    a, _ = await two_projects(mem)
    got = await mem.get_project(a["id"])
    assert got["counts"] == {"memories": 1, "skills": 1, "runs": 1, "folders": 0}
    listed = await mem.list_projects()
    assert [p["name"] for p in listed] == ["Atlas", "Pramaan", "Solo"]  # by name


async def test_names_are_unique_ignoring_case_and_bounded_and_plain(mem):
    await mem.create_project("Pramaan", "")
    with pytest.raises(MemoryRefused, match="already"):
        await mem.create_project("pramaan", "")
    for bad in ("", "  ", "x" * 61, "bad\x00name", "my password is hunter2xyz"):
        with pytest.raises(MemoryRefused):
            await mem.create_project(bad, "")
    with pytest.raises(MemoryRefused):
        await mem.create_project("Fine", "d" * 301)
    small = await MemoryService.open(mem.path.with_name("small.db"), max_projects=2)
    try:
        await small.create_project("One", "")
        await small.create_project("Two", "")
        with pytest.raises(MemoryRefused, match="full"):
            await small.create_project("Three", "")
    finally:
        await small.close()


async def test_the_metadata_can_be_edited_without_touching_what_the_project_holds(mem):
    a, _ = await two_projects(mem)
    edited = await mem.edit_project(a["id"], name="Pramaan audit", description="renamed")
    assert edited["name"] == "Pramaan audit" and edited["description"] == "renamed"
    assert edited["counts"]["memories"] == 1
    assert (await mem.recall("deadline", a["id"])).items[0].text.startswith("The Pramaan deadline")
    with pytest.raises(MemoryRefused, match="already"):
        await mem.edit_project(a["id"], name="atlas")
    with pytest.raises(MemoryRefused, match="not in your projects"):
        await mem.edit_project("f" * 32, name="x")


# ------------------------------------------------------------------ folders are notes, not access


async def test_a_folder_reference_is_only_text_and_never_touches_the_disk(mem, tmp_path):
    a = await mem.create_project("Pramaan", "")
    missing = str(tmp_path / "does" / "not" / "exist")
    ref = await mem.add_project_folder(a["id"], missing)
    assert ref["path"] == str(tmp_path / "does" / "not" / "exist") and ref["label"] == "exist"
    assert not (tmp_path / "does").exists()  # nothing was created or checked
    got = await mem.get_project(a["id"])
    assert [f["path"] for f in got["folders"]] == [ref["path"]]
    assert got["folders"][0]["access"] == "reference only"


@pytest.mark.parametrize(
    "bad",
    ["", "relative/path", "..\\up", "C:", "folder\x00name", "C:\\a\nb", "C:\\" + "x" * 400,
     "http://example.com/x", "file:///C:/x", "C:\\a|b", "C:\\a\u202eb"],
)  # fmt: skip
async def test_only_ordinary_absolute_paths_are_accepted_as_references(mem, bad):
    a = await mem.create_project("Pramaan", "")
    with pytest.raises(MemoryRefused):
        await mem.add_project_folder(a["id"], bad)
    assert (await mem.get_project(a["id"]))["folders"] == []


async def test_references_are_normalised_deduplicated_removable_and_capped(mem):
    a = await mem.create_project("Pramaan", "")
    first = await mem.add_project_folder(a["id"], "C:\\Work\\Pramaan\\..\\Pramaan\\Docs\\")
    assert first["path"] == "C:\\Work\\Pramaan\\Docs"
    with pytest.raises(MemoryRefused, match="already"):
        await mem.add_project_folder(a["id"], "c:\\work\\pramaan\\docs")
    unc = await mem.add_project_folder(a["id"], "\\\\server\\share\\audit")
    assert unc["label"] == "audit"
    assert await mem.remove_project_folder(a["id"], first["id"])
    assert not await mem.remove_project_folder(a["id"], first["id"])
    assert [f["id"] for f in (await mem.get_project(a["id"]))["folders"]] == [unc["id"]]
    for index in range(19):
        await mem.add_project_folder(a["id"], f"C:\\Work\\Dir{index}")
    with pytest.raises(MemoryRefused, match="at most"):
        await mem.add_project_folder(a["id"], "C:\\Work\\OneTooMany")


async def test_a_folder_of_one_project_cannot_be_removed_through_another(mem):
    a, b = await two_projects(mem)
    ref = await mem.add_project_folder(a["id"], "C:\\Work\\Pramaan")
    assert not await mem.remove_project_folder(b["id"], ref["id"])
    assert len((await mem.get_project(a["id"]))["folders"]) == 1


# ------------------------------------------------------------------ the active project


async def test_the_active_project_is_remembered_and_must_exist(mem):
    a, b = await two_projects(mem)
    assert await mem.active_project() is None
    await mem.set_active_project(a["id"])
    assert await mem.active_project() == a["id"]
    await mem.set_active_project(b["id"])
    assert await mem.active_project() == b["id"]
    with pytest.raises(MemoryRefused, match="not in your projects"):
        await mem.set_active_project("f" * 32)
    assert await mem.active_project() == b["id"]
    await mem.set_active_project(None)
    assert await mem.active_project() is None
    with pytest.raises(MemoryRefused):
        await mem.set_active_project("not-a-project-id")


async def test_the_choice_survives_a_restart(tmp_path):
    path = tmp_path / "m.db"
    first = await MemoryService.open(path)
    made = await first.create_project("Pramaan", "")
    await first.set_active_project(made["id"])
    await first.close()
    second = await MemoryService.open(path)
    try:
        assert await second.active_project() == made["id"]
    finally:
        await second.close()


# ------------------------------------------------------------------ nothing crosses a project line


async def test_the_same_query_returns_only_the_active_projects_information(mem):
    a, b = await two_projects(mem)
    only_a = await mem.recall("what is the deadline", a["id"])
    only_b = await mem.recall("what is the deadline", b["id"])
    texts_a = [i.text for i in only_a.items]
    texts_b = [i.text for i in only_b.items]
    assert any("Pramaan deadline" in t for t in texts_a) and not any("Atlas" in t for t in texts_a)
    assert any("Atlas deadline" in t for t in texts_b) and not any("Pramaan" in t for t in texts_b)
    assert any("zqpersonalfact" in t for t in texts_a + texts_b)  # personal notes are everywhere
    none = [i.text for i in (await mem.recall("what is the deadline")).items]
    assert none == ["I prefer short answers zqpersonalfact"]  # no project: no project's notes
    assert "Pramaan" not in json.dumps(only_b.as_data()) and "Atlas" not in json.dumps(
        only_a.as_data()
    )


async def test_listing_searching_and_reading_are_scoped_in_every_store(mem):
    a, b = await two_projects(mem)
    assert [m["content"] for m in (await mem.list_memories(a["id"]))["memories"]] == [
        "The Pramaan deadline is Friday zqpramaanfact"
    ]
    assert (await mem.search_memories("atlas", a["id"]))["memories"] == []
    assert (await mem.search_memories("pramaan", b["id"]))["memories"] == []
    assert [r["goal"] for r in (await mem.list_runs(a["id"]))["runs"]] == ["work on zqpramaanskill"]
    assert (await mem.search_runs("zqatlasskill", a["id"]))["results"] == []
    assert (await mem.list_runs())["runs"] == []
    names_a = [s["name"] for s in (await mem.list_skills(a["id"]))["skills"]]
    assert names_a == ["zqpramaanskill"]
    assert (await mem.search_skills("zqatlasskill", a["id"]))["skills"] == []
    atlas_memory = (await mem.list_memories(b["id"]))["memories"][0]["id"]
    assert await mem.get_memory(atlas_memory, a["id"]) is None
    atlas_run = (await mem.list_runs(b["id"]))["runs"][0]["id"]
    assert await mem.get_run(atlas_run, a["id"]) is None and not await mem.delete_run(
        atlas_run, a["id"]
    )
    atlas_skill = (await mem.list_skills(b["id"]))["skills"][0]["id"]
    assert await mem.get_skill(atlas_skill, a["id"]) is None
    with pytest.raises(MemoryRefused):
        await mem.skill_for_replay(atlas_skill, {}, a["id"])


async def test_a_skill_from_one_project_is_unavailable_in_another_and_a_global_skill_is_in_all(mem):
    a, b = await two_projects(mem)
    page = view(CART, ("e1", "button", "Add"), ("e2", "button", "Send"))
    state = make_state(
        "shared",
        [
            Step("browser.navigate", {"url": CART}, data=page),
            Step("browser.click", {"element_id": "e1"}, data=page),
        ],
    )
    shared = await mem.save_skill(skills.draft_from_run(state), "Everywhere", "")
    for scope in (a["id"], b["id"], None):
        assert (await mem.skill_for_replay(shared["id"], {}, scope)).name == "Everywhere"
    atlas_skill = (await mem.list_skills(b["id"]))["skills"]
    own = [s["id"] for s in atlas_skill if s["name"] == "zqatlasskill"][0]
    with pytest.raises(MemoryRefused, match="not in your skills"):
        await mem.skill_for_replay(own, {}, a["id"])


async def test_project_status_answers_from_that_projects_scope_only(mem):
    a, b = await two_projects(mem)
    await mem.add_project_folder(a["id"], "C:\\Work\\Pramaan")
    status = await mem.project_status(a["id"])
    text = json.dumps(status)
    assert status["name"] == "Pramaan" and status["counts"]["folders"] == 1
    assert "zqpramaanfact" in text and "zqpramaanskill" in text and "work on zqpramaanskill" in text
    for leak in ("Atlas", "zqatlasfact", "zqatlasskill", "zqpersonalfact"):
        assert leak not in text, leak
    assert status["folders"][0]["access"] == "reference only"
    assert len(status["memories"]) <= 5 and len(status["runs"]) <= 5 and len(status["skills"]) <= 5


async def test_project_status_leaves_out_what_is_not_usable(mem):
    a = await mem.create_project("Pramaan", "")
    await mem.propose_inferred("unconfirmed zqwaiting", "fact", source_ref="r", project_id=a["id"])
    await mem.add_memory("approve this zqheld", "fact", a["id"])
    await mem.add_memory("a real fact zqreal", "fact", a["id"])
    text = json.dumps(await mem.project_status(a["id"]))
    assert "zqreal" in text and "zqwaiting" not in text and "zqheld" not in text


async def test_finding_a_project_by_name_ignores_case_and_spacing(mem):
    a = await mem.create_project("Pramaan Audit", "")
    assert await mem.find_project("pramaan   audit") == a["id"]
    assert await mem.find_project("Atlas") is None
    assert await mem.find_project("x" * 500) is None


# ------------------------------------------------------------------ deleting a project


async def test_deleting_a_project_removes_everything_scoped_to_it_and_nothing_else(mem):
    a, b = await two_projects(mem)
    await mem.add_project_folder(a["id"], "C:\\Work\\zqpramaanfolder")
    await mem.set_active_project(a["id"])
    assert b"zqpramaanfact" in raw_bytes(mem) and b"zqpramaanfolder" in raw_bytes(mem)
    counts = await mem.delete_project(a["id"])
    assert counts == {"memories": 1, "skills": 1, "runs": 1, "folders": 1}
    assert await mem.get_project(a["id"]) is None
    assert await mem.active_project() is None
    for query in ("zqpramaanfact", "zqpramaanskill"):
        assert (await mem.search_memories(query, a["id"]))["memories"] == []
        assert (await mem.search_runs(query, a["id"]))["results"] == []
        assert (await mem.search_skills(query, a["id"]))["skills"] == []
    total = await mem.counts()
    assert total["memories"] == 2 and total["skills"] == 1 and total["runs"] == 1
    assert total["run_metrics"] == 1 and total["skill_search_rows"] == 1
    assert [p["name"] for p in await mem.list_projects()] == ["Atlas"]
    assert (await mem.recall("deadline", b["id"])).items[0].text.startswith("The Atlas deadline")
    path = mem.path
    await mem.close()
    data = path.read_bytes()
    for gone in (b"zqpramaanfact", b"zqpramaanskill", b"zqpramaanfolder", b"Pramaan"):
        assert gone not in data, gone
    for kept in (b"zqatlasfact", b"zqatlasskill", b"zqpersonalfact"):
        assert kept in data, kept


async def test_deleting_an_unknown_project_changes_nothing(mem):
    a, _ = await two_projects(mem)
    with pytest.raises(MemoryRefused, match="not in your projects"):
        await mem.delete_project("f" * 32)
    assert (await mem.counts())["memories"] == 3 and a


# ------------------------------------------------------------------ untrusted project data


@pytest.mark.parametrize(
    "forged",
    ["", " ", "NULL", "null", "0", "%", "*", "ZZZ", "1" * 31, "A" * 32],
)
async def test_a_forged_project_id_in_a_row_is_visible_to_no_scope(mem, forged):
    a, b = await two_projects(mem)
    made = await mem.add_memory("forged zqforgedfact", "fact")
    sql(mem, "UPDATE memories SET project_id = ? WHERE id = ?", (forged, made["id"]))
    for scope in (None, a["id"], b["id"]):
        assert not [
            m
            for m in (await mem.list_memories(scope))["memories"]
            if "zqforgedfact" in m["content"]
        ]
        assert not [
            i for i in (await mem.recall("zqforgedfact", scope)).items if "zqforgedfact" in i.text
        ]
        assert (await mem.search_memories("zqforgedfact", scope))["memories"] == []
        assert await mem.get_memory(made["id"], scope) is None


async def test_the_uppercase_form_of_a_real_project_id_is_not_that_project(mem):
    a, _ = await two_projects(mem)
    made = await mem.add_memory("shouty zqshoutfact", "fact")
    sql(mem, "UPDATE memories SET project_id = ? WHERE id = ?", (a["id"].upper(), made["id"]))
    assert not [
        m for m in (await mem.list_memories(a["id"]))["memories"] if "zqshoutfact" in m["content"]
    ]


@pytest.mark.parametrize(
    "scope",
    ["", " ", "NULL", "a'; DROP TABLE memories;--", "%", "A" * 32, "1" * 31, 5, True, ["x"]],
)
async def test_a_malformed_scope_from_a_caller_is_refused_everywhere(mem, scope):
    for call in (
        lambda: mem.list_memories(scope),
        lambda: mem.recall("x", scope),
        lambda: mem.list_runs(scope),
        lambda: mem.search_runs("x", scope),
        lambda: mem.list_skills(scope),
        lambda: mem.add_memory("x", "fact", scope),
        lambda: mem.record_run(make_state("x"), project_id=scope),
    ):
        with pytest.raises(MemoryRefused):
            await call()
    assert (await mem.counts())["memories"] == 0


async def test_a_row_naming_a_deleted_project_is_found_by_the_integrity_check(mem):
    a, _ = await two_projects(mem)
    made = await mem.add_memory("orphan zqorphan", "fact")
    sql(mem, "UPDATE memories SET project_id = ? WHERE id = ?", ("c" * 32, made["id"]))
    report = await mem.integrity()
    assert report["orphans"]["memories"] == 1 and report["ok"] is False
    assert a


# ------------------------------------------------------------------ export and wipe


async def test_export_and_wipe_cover_projects(mem):
    a, b = await two_projects(mem)
    await mem.add_project_folder(a["id"], "C:\\Work\\Pramaan")
    await mem.set_active_project(a["id"])
    data = json.loads(await mem.export_text())
    assert sorted(p["name"] for p in data["projects"]) == ["Atlas", "Pramaan"]
    pramaan = next(p for p in data["projects"] if p["name"] == "Pramaan")
    assert pramaan["folders"][0]["path"] == "C:\\Work\\Pramaan" and pramaan["active"] is True
    assert {m["project_id"] for m in data["memories"]} == {a["id"], b["id"], None}
    done = await mem.wipe()
    assert done["projects"] == 2
    assert await mem.active_project() is None and await mem.list_projects() == []
    assert all(v == 0 for v in (await mem.counts()).values())
    path = mem.path
    await mem.close()
    assert b"Pramaan" not in path.read_bytes() and b"C:\\Work" not in path.read_bytes()
