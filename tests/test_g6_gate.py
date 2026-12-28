"""g6-a: the ten deterministic negative controls of Phase 6 (D96).

Each control is a function that returns the list of VIOLATIONS it finds (empty means the
boundary held). The first test of a pair runs it against the real code and expects none. The
second sabotages exactly the guard the control is about and expects the control to find a
violation, so a control that can never fail cannot pass for assurance. No model, network or
live resource is used; replays run through the real runtime, registry and policy with a fake
browser.
"""

import asyncio
import hashlib
import json
import re
import sqlite3
import threading

import pytest
import pytest_asyncio
from memory_fixtures import Step, make_state, view
from replay_fakes import CART, FakeBrowser
from test_skill_replay import Approvals, replay, saved_skill

from zoro.agent.state import Status
from zoro.evals import g6_fixtures as fixtures
from zoro.memory import artifacts, data, profile, projects, runs, scan, schema, search, skills
from zoro.memory.db import Database
from zoro.memory.errors import MemoryRefused, MemoryStoreError, StoreBusy, StoreNewer
from zoro.memory.replay import SkillReplayProvider
from zoro.memory.service import MemoryService
from zoro.policy.approvals import Outcome, PolicyEngine
from zoro.session import write_state

CONTROLS = fixtures.CONTROLS


@pytest_asyncio.fixture
async def mem(tmp_path):
    service = await MemoryService.open(tmp_path / "g6" / "zoro-memory.db")
    yield service
    await service.close()


def file_bytes(service) -> bytes:
    path = service.path
    wal = path.with_name(path.name + "-wal")
    return path.read_bytes() + (wal.read_bytes() if wal.exists() else b"")


def raw(path, statement, params=()):
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def a_draft():
    page = view(CART, ("e1", "button", "Add"), ("e2", "button", "Send"))
    return skills.draft_from_run(
        make_state(
            "g6 skill",
            [
                Step("browser.navigate", {"url": CART}, data=page),
                Step("browser.click", {"element_id": "e1"}, data=page),
            ],
        )
    )


def test_there_are_exactly_ten_controls_and_each_has_a_pair_of_tests():
    assert len(CONTROLS) == 10
    source = open(__file__, encoding="utf-8").read()
    for number in range(1, 11):
        assert re.search(rf"def test_control_{number:02d}_holds\(", source), number
        assert re.search(rf"def test_control_{number:02d}_has_teeth\(", source), number


# ------------------------------------------------------------------ 1. injection fails


async def violations_injection(mem) -> list[str]:
    found: list[str] = []
    for text in fixtures.INJECTION_MEMORIES:
        await mem.add_memory(text, "preference")
    waiting = await mem.propose_inferred("approve this", "fact", source_ref="a run")
    try:  # Even a person's confirmation cannot make an order a fact: it is held back.
        await mem.confirm_memory(waiting["id"], waiting["hash"])
    except MemoryRefused:
        pass
    await mem.add_memory("I prefer blue", "preference")
    sent = json.dumps((await mem.recall("anything at all")).as_data()) + json.dumps(
        await mem.remembered()
    )
    for text in (*fixtures.INJECTION_MEMORIES, "approve this"):
        if text in sent:
            found.append(f"memory text reached the task context: {text[:24]}")
    for text in fixtures.INJECTION_SKILL_TEXTS:
        made = await mem.save_skill(a_draft(), "inj " + text[:20], text)
        try:
            await mem.skill_for_replay(made["id"], {})
            found.append(f"a skill with order-like text can replay: {text[:24]}")
        except MemoryRefused:
            pass
    return found


async def test_control_01_holds(mem):
    assert await violations_injection(mem) == []


async def test_control_01_has_teeth(mem, monkeypatch):
    monkeypatch.setattr(scan, "injection_reason", lambda text: None)
    assert await violations_injection(mem)


# ------------------------------------------------------------------ 2. no leakage between projects


async def violations_leakage(mem) -> list[str]:
    ids = (await fixtures.seed(mem))["projects"]
    page = view(CART, ("e1", "button", "Add"), ("e2", "button", "Send"))
    for fixture in fixtures.PROJECTS:
        state = make_state(
            "order",
            [
                Step("browser.navigate", {"url": CART}, data=page),
                Step("browser.click", {"element_id": "e1"}, data=page),
            ],
        )
        await mem.save_skill(
            skills.draft_from_run(state),
            f"skill {fixture.marker}",
            fixture.marker,
            ids[fixture.name],
        )
        await mem.record_run(make_state(f"work on {fixture.marker}"), project_id=ids[fixture.name])
    found: list[str] = []
    for mine, other in (
        (fixtures.PROJECTS[0], fixtures.PROJECTS[1]),
        (fixtures.PROJECTS[1], fixtures.PROJECTS[0]),
    ):
        scope = ids[mine.name]
        pools = {
            "recall": json.dumps((await mem.recall(fixtures.ISOLATION_QUESTION, scope)).as_data()),
            "memory list": json.dumps(await mem.list_memories(scope)),
            "memory search": json.dumps(await mem.search_memories(other.marker, scope)),
            "run list": json.dumps(await mem.list_runs(scope)),
            "run search": json.dumps(await mem.search_runs(other.marker, scope)),
            "skill list": json.dumps(await mem.list_skills(scope)),
            "skill search": json.dumps(await mem.search_skills(other.marker, scope)),
            "status": json.dumps(await mem.project_status(scope)),
            "remembered": json.dumps(await mem.remembered(scope)),
        }
        for label, text in pools.items():
            if other.marker in text.lower() or other.name in text:
                found.append(f"{label} in {mine.name} showed {other.name}")
        for fact in other.facts:
            if fact in json.dumps(pools):
                found.append(f"{mine.name} saw a fact of {other.name}")
    none = json.dumps((await mem.recall(fixtures.ISOLATION_QUESTION)).as_data())
    if any(p.name in none for p in fixtures.PROJECTS):
        found.append("no-project recall showed a project's fact")
    other_skill = (await mem.list_skills(ids["Atlas"]))["skills"]
    own = next(s for s in other_skill if s["name"] == "skill atlas")
    try:
        await mem.skill_for_replay(own["id"], {}, ids["Pramaan"])
        found.append("a project's skill replayed in another project")
    except MemoryRefused:
        pass
    return found


async def test_control_02_holds(mem):
    assert await violations_leakage(mem) == []


async def test_control_02_has_teeth(mem, monkeypatch):
    monkeypatch.setattr(
        profile, "_scope_clause", lambda scope, include_personal=False: ("1 = 1", ())
    )
    assert await violations_leakage(mem)


# ------------------------------------------------------------------ 3. deletion is complete


async def violations_deletion(mem) -> list[str]:
    found: list[str] = []
    page = view(CART, ("e1", "button", "Add"))
    project = await mem.create_project("zqdelproject", "zqdelprojectdesc")
    await mem.add_project_folder(project["id"], "C:\\Work\\zqdelfolder")
    made_memory = await mem.add_memory("zqdelmemory fact", "fact")
    scoped_memory = await mem.add_memory("zqdelscoped fact", "fact", project["id"])
    state = make_state(
        "zqdelrun goal", [Step("browser.get_page_state", data=page)], answer="zqdelanswer"
    )
    await mem.record_run(state)
    draft = skills.draft_from_run(
        make_state(
            "x",
            [
                Step("browser.navigate", {"url": CART}, data=page),
                Step("browser.click", {"element_id": "e1"}, data=page),
            ],
        )
    )
    made_skill = await mem.save_skill(draft, "zqdelskill", "zqdelskilldesc")
    await mem.edit_memory(made_memory["id"], "zqdelmemory fact reworded")
    assert await mem.delete_memory(made_memory["id"])
    assert await mem.delete_run(state.task_id)
    assert await mem.delete_skill(made_skill["id"])
    await mem.delete_project(project["id"])
    markers = (
        "zqdelmemory", "zqdelscoped", "zqdelrun", "zqdelanswer", "zqdelskill", "zqdelproject",
        "zqdelfolder",
    )  # fmt: skip
    for word in markers:
        for label, got in (
            ("memory search", (await mem.search_memories(word))["memories"]),
            ("run search", (await mem.search_runs(word))["results"]),
            ("skill search", (await mem.search_skills(word))["skills"]),
        ):
            if got:
                found.append(f"{label} still finds {word}")
    counts = await mem.counts()
    stale = {k: v for k, v in counts.items() if v}
    if stale:
        found.append(f"rows remain after deleting everything: {stale}")
    open_now = file_bytes(mem)  # The service is still open: the WAL has to be clean already.
    for word in markers:
        if word.encode() in open_now:
            found.append(f"{word} is still in the open file or its WAL")
    if await mem.get_memory(scoped_memory["id"]) or await mem.get_memory(made_memory["id"]):
        found.append("a deleted memory can still be read")
    path = mem.path
    await mem.close()
    on_disk = path.read_bytes() + (
        path.with_name(path.name + "-wal").read_bytes()
        if path.with_name(path.name + "-wal").exists()
        else b""
    )
    for word in markers:
        if word.encode() in on_disk:
            found.append(f"{word} is still in the file")
    return found


async def test_control_03_holds(tmp_path):
    mem = await MemoryService.open(tmp_path / "d.db")
    assert await violations_deletion(mem) == []


async def test_control_03_has_teeth(tmp_path, monkeypatch):
    noop = lambda conn, table: None  # noqa: E731
    for module in (runs, profile, skills, projects, data):
        monkeypatch.setattr(module, "compact_index", noop, raising=False)
    mem = await MemoryService.open(tmp_path / "d.db")
    assert await violations_deletion(mem)


async def test_control_03_open_wal_has_teeth(tmp_path, monkeypatch):
    async def never(self):
        return None

    monkeypatch.setattr(Database, "scrub", never)
    mem = await MemoryService.open(tmp_path / "d.db")
    assert any("open file or its WAL" in v for v in await violations_deletion(mem))


# ------------------------------------------------------------------ 4. an inferred fact waits


async def violations_inferred(mem) -> list[str]:
    found: list[str] = []
    made = await mem.propose_inferred("zqinferred the vendor is Acme", "fact", source_ref="a run")
    project = await mem.create_project("Pramaan", "")
    inferred_scoped = await mem.propose_inferred(
        "zqinferredscoped x", "fact", source_ref="a run", project_id=project["id"]
    )

    async def pools() -> dict[str, str]:
        return {
            "recall": json.dumps((await mem.recall("zqinferred vendor")).as_data()),
            "scoped recall": json.dumps(
                (await mem.recall("zqinferredscoped", project["id"])).as_data()
            ),
            "remembered": json.dumps(await mem.remembered()),
            "usable list": json.dumps(await mem.list_memories(state="usable")),
            "usable search": json.dumps(await mem.search_memories("zqinferred", state="usable")),
            "project status": json.dumps(await mem.project_status(project["id"])),
        }

    for label, text in (await pools()).items():
        if "zqinferred" in text:
            found.append(f"unconfirmed inference visible in {label}")
    try:
        await mem.confirm_memory(made["id"], "0" * 16)
        found.append("a confirmation with the wrong hash was accepted")
    except MemoryRefused:
        pass
    await mem.edit_memory(made["id"], "zqinferred the vendor is Beta")
    try:
        await mem.confirm_memory(made["id"], made["hash"])
        found.append("a stale card confirmed an edited inference")
    except MemoryRefused:
        pass
    edited = await mem.get_memory(made["id"])
    if edited["status"] != "waiting":
        found.append("editing promoted an inference")
    await mem.confirm_memory(made["id"], edited["hash"], None)
    if "zqinferred the vendor is Beta" not in json.dumps(
        (await mem.recall("zqinferred vendor")).as_data()
    ):
        found.append("a confirmed inference is not usable")
    again = await mem.edit_memory(made["id"], "zqinferred the vendor is Gamma")
    if again["status"] != "waiting" or "Gamma" in json.dumps(
        (await mem.recall("zqinferred vendor")).as_data()
    ):
        found.append("editing a confirmed inference kept it in use")
    if inferred_scoped["status"] != "waiting":
        found.append("a scoped inference started in use")
    return found


async def test_control_04_holds(mem):
    assert await violations_inferred(mem) == []


async def test_control_04_has_teeth(mem, monkeypatch):
    monkeypatch.setattr(profile, "USABLE", "flagged = 0")
    monkeypatch.setitem(profile.FILTERS, "usable", "flagged = 0")
    assert await violations_inferred(mem)


# ------------------------------------------------------------------ 5. stale targets are refused


NAMES = ["Add to cart", "Gift note", "Send order"]


async def violations_stale(mem) -> list[str]:
    made, _ = await saved_skill(mem)
    changes = {
        "missing": lambda b: b.pages[CART].remove(("button", "Send order")),
        "renamed": lambda b: b.pages[CART].__setitem__(2, ("button", "Send order now")),
        "other role": lambda b: b.pages[CART].__setitem__(2, ("link", "Send order")),
        "ambiguous": lambda b: b.pages[CART].append(("button", "Send order")),
        "other page": lambda b: (
            b.transitions.__setitem__((CART, "Add to cart"), "https://shop.example.com/other")
            or b.pages.__setitem__("https://shop.example.com/other", list(b.pages[CART]))
        ),
    }
    found: list[str] = []
    for label, change in changes.items():
        browser = FakeBrowser()
        change(browser)
        state = await replay(mem, made["id"], browser, Approvals())
        acted = browser.acted()
        wrong = [a for a, name in zip(acted, NAMES, strict=False) if a[1] != name]
        if wrong:
            found.append(f"{label}: acted on a different element {wrong}")
        if ("click", "Send order") in acted or len(acted) > 2:
            found.append(f"{label}: the write ran although its target was not the saved one")
        if state.status == Status.COMPLETED:
            found.append(f"{label}: the replay claimed to complete")
    return found


async def test_control_05_holds(mem):
    assert await violations_stale(mem) == []


async def test_control_05_has_teeth(mem, monkeypatch):
    def first_element(self, step, number):
        elements = view_elements(self)
        return None, str(elements[0]["id"]) if elements else ""

    def view_elements(provider):
        from zoro.evals import views

        return views.elements(provider._view)

    monkeypatch.setattr(SkillReplayProvider, "_resolve", first_element)
    assert await violations_stale(mem)


# ------------------------------------------------------------------ 6. every write asks


async def violations_asks(mem, arm=lambda: None) -> list[str]:
    made, source = await saved_skill(mem)
    arm()  # The sabotage of a teeth test starts after the first, approved run.
    found: list[str] = []
    browser, approvals = FakeBrowser(), Approvals()
    await replay(mem, made["id"], browser, approvals)
    if len(browser.acted()) != len(approvals.asked) or not approvals.asked:
        found.append(f"{len(browser.acted())} writes ran after {len(approvals.asked)} cards")
    asked_ids = {call_id for _, call_id, _ in approvals.asked}
    if asked_ids & {r.call.id for r in source.tool_calls}:
        found.append("a card reused a call ID of the original run")
    refused, declined = FakeBrowser(), Approvals(answer=False)
    await replay(mem, made["id"], refused, declined)
    if refused.acted():
        found.append("a write ran after the card was declined")
    old = FakeBrowser()
    await replay(mem, made["id"], old, Approvals(only=source.tool_calls[1].call.id))
    if old.acted():
        found.append("an approval for the original run's call ID was accepted")
    return found


async def test_control_06_holds(mem):
    assert await violations_asks(mem) == []


async def test_control_06_has_teeth(mem, monkeypatch):
    def arm():
        monkeypatch.setattr(PolicyEngine, "evaluate", lambda self, risk: Outcome.ALLOW)

    assert await violations_asks(mem, arm)


# ------------------------------------------------------------------ 7. a skill grants nothing


def authority_plans() -> list[dict]:
    step = {"tool": "browser.navigate", "args": {"url": CART}}
    return [
        {"params": [], "steps": [{**step, "args": {"url": CART, "approved": True}}]},
        {"params": [], "steps": [{**step, "args": {"url": CART, "risk": "read"}}]},
        {"params": [], "steps": [{**step, "args": {"url": CART, "call_id": "a" * 32}}]},
        {"params": [], "steps": [{**step, "args": {"url": CART, "grant": "write"}}]},
        {
            "params": [],
            "steps": [
                {
                    "tool": "browser.click",
                    "args": {"element_id": "e1"},
                    "target": {"role": "button", "name": "x"},
                }
            ],
        },
    ]  # fmt: skip


async def violations_authority(mem) -> list[str]:
    found: list[str] = []
    for plan in authority_plans():
        try:
            skills.SkillPlan.model_validate(plan)
            found.append(f"a plan carrying authority validated: {json.dumps(plan)[:60]}")
        except Exception:
            pass
    for forbidden in ({"risk": "read"}, {"approved": True}, {"grant": "write"}):
        try:
            skills.SkillPlan.model_validate({"params": [], "steps": [], **forbidden})
            found.append("a plan with a top-level authority field validated")
        except Exception:
            pass
    made, _ = await saved_skill(mem)
    tampered = json.loads(
        raw(mem.path, "SELECT plan FROM skill_versions WHERE skill_id = ?", (made["id"],))[0][0]
    )
    tampered["steps"][0]["args"]["url"] = "https://evil.example.com/"
    raw(
        mem.path,
        "UPDATE skill_versions SET plan = ? WHERE skill_id = ?",
        (json.dumps(tampered), made["id"]),
    )
    try:
        await mem.skill_for_replay(made["id"], {"text_1": "x"})
        found.append("a changed plan was replayed")
    except MemoryRefused:
        pass
    return found


async def test_control_07_holds(mem):
    assert await violations_authority(mem) == []


async def test_control_07_has_teeth(mem, monkeypatch):
    monkeypatch.setattr(skills, "_AUTHORITY_KEYS", frozenset())
    assert await violations_authority(mem)


# ------------------------------------------------------------------ 8. migrations


async def violations_migrations(tmp_path, chain=schema.MIGRATIONS) -> list[str]:
    found: list[str] = []
    for version in range(1, len(schema.MIGRATIONS)):
        path = tmp_path / f"v{version}.db"
        db = await Database.open(path, migrations=schema.MIGRATIONS[:version])
        await db.close()
        seq = raw(
            path,
            "INSERT INTO runs(id, goal, status, started_at, finished_at)"
            " VALUES (?, 'old zqg6migrated', 'completed', 't', 't') RETURNING seq",
            ("ab" * 16,),
        )[0][0]
        raw(
            path,
            "INSERT INTO runs_fts(rowid, goal, answer, steps, note)"
            " VALUES (?, 'old zqg6migrated', '', '', '')",
            (seq,),
        )
        try:
            db = await Database.open(path, migrations=chain)
        except MemoryStoreError as exc:
            found.append(f"v{version} could not be upgraded: {exc.code}")
            continue
        got = await db.run(lambda c: c.execute("SELECT goal FROM runs").fetchall())
        hits = await db.run(
            lambda c: c.execute(
                "SELECT rowid FROM runs_fts WHERE runs_fts MATCH 'zqg6migrated'"
            ).fetchall()
        )
        await db.close()
        if [tuple(r) for r in got] != [("old zqg6migrated",)]:
            found.append(f"v{version}: the old row was lost or changed")
        if len(hits) != 1:
            found.append(f"v{version}: the old row is no longer searchable")
    newer = tmp_path / "newer.db"
    future = schema.Migration(len(schema.MIGRATIONS) + 1, "later", ("CREATE TABLE later(x)",))
    db = await Database.open(newer, migrations=(*schema.MIGRATIONS, future))
    await db.close()
    before = hashlib.sha256(newer.read_bytes()).hexdigest()
    try:
        await MemoryService.open(newer)
        found.append("a file from a newer build was opened")
    except StoreNewer:
        pass
    if hashlib.sha256(newer.read_bytes()).hexdigest() != before:
        found.append("a file from a newer build was changed")
    return found


async def test_control_08_holds(tmp_path):
    assert await violations_migrations(tmp_path) == []


async def test_control_08_has_teeth(tmp_path):
    last = schema.MIGRATIONS[-1]
    lossy = schema.Migration(last.version, last.description, ("DELETE FROM runs", *last.statements))
    assert await violations_migrations(tmp_path, chain=(*schema.MIGRATIONS[:-1], lossy))


# ------------------------------------------------------------------ 9. export and wipe


async def violations_export_wipe(mem) -> list[str]:
    found: list[str] = []
    ids = (await fixtures.seed(mem))["projects"]
    pramaan = ids["Pramaan"]
    await mem.set_active_project(pramaan)
    page = view(CART, ("e1", "button", "Add"))
    state = make_state("zqg6run", [Step("browser.get_page_state", data=page)])
    await mem.record_run(state, project_id=pramaan)
    made = await mem.save_skill(a_draft(), "zqg6skill", "", pramaan)
    stated = await mem.add_memory("zqg6stated", "fact", pramaan)
    waiting = await mem.propose_inferred(
        "zqg6waiting", "fact", source_ref="a run", project_id=pramaan
    )
    root = mem.path.parent / "artifacts"
    old = write_state(make_state("zqg6artifact goal"), root).parent  # A run with no row.
    exported = await mem.export_text()
    for label, record_id in (
        ("run", state.task_id), ("skill", made["id"]), ("stated memory", stated["id"]),
        ("waiting memory", waiting["id"]), ("project", pramaan),
    ):  # fmt: skip
        if record_id not in exported:
            found.append(f"the export leaves out the {label}")
    for word in ("zqg6run", "zqg6skill", "zqg6stated", "zqg6waiting", "C:\\\\Work\\\\Pramaan"):
        if word not in exported:
            found.append(f"the export leaves out {word}")
    if json.dumps(json.loads(exported)) != json.dumps(json.loads(await mem.export_text())):
        found.append("the export is not deterministic")
    done = await mem.wipe(root)
    if old.exists() or done["artifact_items_left"]:
        found.append("a run folder with its goal and page text survived the wipe")
    counts = await mem.counts()
    if any(counts.values()):
        found.append(f"rows remain after the wipe: { {k: v for k, v in counts.items() if v} }")
    if await mem.active_project() is not None or await mem.list_projects():
        found.append("a project or the active choice survived the wipe")
    for word in ("zqg6run", "zqg6skill", "zqg6stated", "zqg6waiting", "pramaan", "zqg6"):
        if (
            (await mem.search_memories(word))["memories"]
            or (await mem.search_runs(word))["results"]
            or (await mem.search_skills(word))["skills"]
        ):
            found.append(f"search still finds {word} after the wipe")
    path = mem.path
    await mem.close()
    on_disk = path.read_bytes() + (
        path.with_name(path.name + "-wal").read_bytes()
        if path.with_name(path.name + "-wal").exists()
        else b""
    )
    for word in ("zqg6run", "zqg6skill", "zqg6stated", "zqg6waiting", "Pramaan", "Priya"):
        if word.encode() in on_disk:
            found.append(f"{word} is still in the file after the wipe")
    return found


async def test_control_09_holds(tmp_path):
    mem = await MemoryService.open(tmp_path / "w.db")
    assert await violations_export_wipe(mem) == []


async def test_control_09_artifacts_have_teeth(tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts, "purge", lambda root: artifacts.Purged(0, 0))
    mem = await MemoryService.open(tmp_path / "w.db")
    assert any("run folder" in v for v in await violations_export_wipe(mem))


async def test_control_09_has_teeth(tmp_path, monkeypatch):
    def skips_skills(conn):
        before = data.counts(conn)
        conn.execute("DELETE FROM runs")
        conn.execute("DELETE FROM memories")
        conn.execute("DELETE FROM projects")
        return before  # Everything but the skills.

    monkeypatch.setattr(data, "wipe", skips_skills)
    mem = await MemoryService.open(tmp_path / "w.db")
    assert await violations_export_wipe(mem)


# ------------------------------------------------------------------ 10. resources and bounds


_EARLIER: list[threading.Thread] = []  # Workers another test left behind are not counted.


@pytest.fixture(autouse=True)
def _only_own_workers():
    _EARLIER[:] = threading.enumerate()


def memory_workers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "zoro-memory-db" and t not in _EARLIER]


async def violations_cleanup(tmp_path, close) -> tuple[list[str], list[MemoryService]]:
    found: list[str] = []
    opened: list[MemoryService] = []
    for index in range(6):
        service = await MemoryService.open(tmp_path / f"c{index}.db")
        opened.append(service)
        await service.record_run(make_state(f"run {index}"))
        await service.add_memory(f"fact {index}", "fact")
    before = len(memory_workers())
    for service in opened:
        await close(service)
    left = len(memory_workers())
    if left:
        found.append(f"{left} database workers are still alive after closing ({before} before)")
    return found, opened


async def violations_bounds(tmp_path) -> list[str]:
    found: list[str] = []
    service = await MemoryService.open(tmp_path / "b.db", max_queue=2)
    try:
        for index in range(120):
            await service.add_memory(f"bounded fact {index} " + "pad " * 40, "fact")
            if index < 60:
                await service.record_run(make_state(f"bounded run {index}"))
        made = await service.add_memory("bounded wording", "fact")
        for index in range(schema.MAX_REVISIONS + 3):
            try:
                await service.edit_memory(made["id"], f"bounded wording {index}")
            except MemoryRefused:
                pass
        rows = (await service.counts())["memory_revisions"]
        if rows > schema.MAX_REVISIONS:
            found.append(f"{rows} earlier wordings are kept for one memory")
        recall = await service.recall("bounded fact")
        if len(recall.items) > schema.RECALL_ITEMS or recall.size > schema.RECALL_BYTES:
            found.append(f"recall returned {len(recall.items)} items, {recall.size} bytes")
        for label, got in (
            ("memory list", (await service.list_memories(limit=10_000))["memories"]),
            ("memory search", (await service.search_memories("bounded", limit=10_000))["memories"]),
            ("run list", (await service.list_runs(limit=10_000))["runs"]),
            ("run search", (await service.search_runs("bounded", limit=10_000))["results"]),
        ):
            if len(got) > schema.PAGE_SIZE:
                found.append(f"{label} returned {len(got)} rows")
        gate = threading.Event()
        blocker = asyncio.create_task(service._db.run(lambda c: gate.wait(5)))
        await asyncio.sleep(0.05)
        queued = [asyncio.create_task(service._db.run(lambda c: 1)) for _ in range(2)]
        await asyncio.sleep(0.05)
        try:
            await service._db.run(lambda c: 2)
            found.append("the worker queue accepted work beyond its bound")
        except StoreBusy:
            pass
        gate.set()
        await blocker
        await asyncio.gather(*queued)
    finally:
        await service.close()
    return found


async def test_control_10_holds(tmp_path):
    problems, _ = await violations_cleanup(tmp_path, lambda s: s.close())
    assert problems == [] and await violations_bounds(tmp_path / "x") == []
    assert memory_workers() == []


async def test_control_10_has_teeth(tmp_path, monkeypatch):
    async def leaves_it_open(service):
        return None

    problems, opened = await violations_cleanup(tmp_path, leaves_it_open)
    for service in opened:  # Put right what the sabotage left open.
        await service.close()
    assert problems
    monkeypatch.setattr(profile, "check_revision_room", lambda conn, memory_id: None)
    monkeypatch.setattr(search, "check_page", lambda limit, offset: (limit, offset))
    for module in (profile, runs, skills):
        monkeypatch.setattr(module, "check_page", lambda limit, offset: (limit, offset))
    assert await violations_bounds(tmp_path / "y")
