"""Phase 6.1: durable run history: create, read, search, update, delete, bounds and privacy."""

import asyncio
import time
from datetime import timedelta

import pytest
import pytest_asyncio
from memory_fixtures import T0, Step, make_state, view

from zoro.agent.state import Status
from zoro.memory import schema
from zoro.memory.errors import MemoryRefused
from zoro.memory.service import MemoryService

P1, P2 = "1" * 32, "2" * 32


@pytest_asyncio.fixture
async def mem(tmp_path):
    service = await MemoryService.open(tmp_path / "m" / "zoro-memory.db")
    yield service
    await service.close()


def raw_bytes(service) -> bytes:
    path = service.path
    data = path.read_bytes()
    wal = path.with_name(path.name + "-wal")
    return data + (wal.read_bytes() if wal.exists() else b"")


def shop_run(goal="buy the blue notebook", **kw):
    page = view("https://shop.example.com/cart?s=1", ("e1", "button", "Send order"), title="Cart")
    return make_state(
        goal,
        [
            Step("browser.navigate", {"url": "https://shop.example.com/cart?s=1"}, data=page),
            Step("browser.click", {"element_id": "e1"}, data=page),
        ],
        **kw,
    )


async def test_a_run_is_stored_and_read_back_with_its_steps_and_citation(mem):
    state = shop_run(answer="The notebook is ordered.")
    await mem.record_run(state)
    run = await mem.get_run(state.task_id)
    assert run["id"] == state.task_id
    assert run["goal"] == "buy the blue notebook"
    assert run["status"] == "completed" and run["verification"] == "evidence_bound"
    assert run["final_result"] == "The notebook is ordered."
    assert run["started_at"].startswith("2026-10-15T09:00:00")
    assert run["finished_at"].startswith("2026-10-15T09:00:02")
    assert run["model_calls"] == 3 and run["tool_count"] == 2
    steps = run["steps"]
    assert [s["tool"] for s in steps] == ["browser.navigate", "browser.click"]
    assert [s["cited"] for s in steps] == [False, True]  # the last call is the cited evidence
    assert "Send order" in steps[1]["args"] and "e1" not in steps[1]["args"]
    assert steps[0]["call_id"] == state.tool_calls[0].call.id


async def test_a_failed_and_a_cancelled_run_keep_their_failure_code(mem):
    failed = make_state("x", status=Status.FAILED, failure="policy_blocked")
    cancelled = make_state("y", status=Status.CANCELLED, failure="cancelled")
    await mem.record_run(failed)
    await mem.record_run(cancelled)
    assert (await mem.get_run(failed.task_id))["failure_code"] == "policy_blocked"
    assert (await mem.get_run(cancelled.task_id))["status"] == "cancelled"


async def test_an_unfinished_run_or_a_bad_id_is_refused(mem):
    running = make_state("x")
    running.status = Status.RUNNING
    with pytest.raises(MemoryRefused):
        await mem.record_run(running)
    bad = make_state("x", task_id="not-hex")
    with pytest.raises(MemoryRefused):
        await mem.record_run(bad)


async def test_sizes_are_capped_and_omitted_steps_are_counted(mem):
    steps = [Step("browser.get_page_state", data=view("https://a.example.com/")) for _ in range(75)]
    state = make_state("g" * 7000, steps, answer="a" * 9000)
    await mem.record_run(state)
    run = await mem.get_run(state.task_id)
    assert len(run["goal"]) <= schema.MAX_GOAL_CHARS
    assert len(run["final_result"]) <= schema.MAX_ANSWER_CHARS
    assert len(run["steps"]) == schema.MAX_STEPS and run["omitted_steps"] == 15
    assert all(len(s["args"]) <= schema.MAX_SUMMARY_CHARS for s in run["steps"])


async def test_recording_the_same_run_twice_keeps_one_row_and_its_note(mem):
    state = shop_run()
    await mem.record_run(state)
    await mem.set_run_note(state.task_id, "remember: blue was out of stock")
    await mem.record_run(state)
    page = await mem.list_runs()
    assert [r["id"] for r in page["runs"]] == [state.task_id]
    assert (await mem.get_run(state.task_id))["note"] == "remember: blue was out of stock"
    assert [h["id"] for h in (await mem.search_runs("stock"))["results"]] == [state.task_id]


async def test_search_finds_goal_answer_and_step_words_and_prefixes(mem):
    a = shop_run("order the invoices folder", answer="Quarterly totals ready.")
    b = make_state("check the weather", answer="Sunny in Pune.")
    await mem.record_run(a)
    await mem.record_run(b)
    assert [h["id"] for h in (await mem.search_runs("invoices"))["results"]] == [a.task_id]
    assert [h["id"] for h in (await mem.search_runs("quarterly totals"))["results"]] == [a.task_id]
    assert [h["id"] for h in (await mem.search_runs("send order"))["results"]] == [a.task_id]
    assert [h["id"] for h in (await mem.search_runs("invo"))["results"]] == [a.task_id]
    assert [h["id"] for h in (await mem.search_runs("weather pune"))["results"]] == [b.task_id]
    assert (await mem.search_runs("weather invoices"))["results"] == []  # all terms must match


@pytest.mark.parametrize(
    "query",
    [
        '"',
        "*",
        "OR",
        "AND",
        "NOT",
        "NEAR(a b)",
        "goal:x",
        "-x",
        ")(",
        "a OR",
        "'; DROP TABLE runs;--",
        "\\",
    ],
)
async def test_search_syntax_in_a_query_is_text_never_a_command(mem, query):
    await mem.record_run(shop_run("plain goal"))
    result = await mem.search_runs(query)
    assert isinstance(result["results"], list)
    assert (await mem.list_runs())["runs"]  # nothing was dropped


async def test_query_length_and_blank_queries_are_bounded(mem):
    with pytest.raises(MemoryRefused):
        await mem.search_runs("x" * (schema.MAX_QUERY_CHARS + 1))
    assert (await mem.search_runs("   "))["results"] == []
    with pytest.raises(MemoryRefused):
        await mem.search_runs("a", offset=schema.MAX_OFFSET + 1)
    with pytest.raises(MemoryRefused):
        await mem.search_runs("a", limit=0)


async def test_search_results_and_pages_are_capped_whatever_the_caller_asks(mem):
    for index in range(60):
        await mem.record_run(
            make_state(f"alpha job {index}", answer="done", at=T0 + timedelta(minutes=index))
        )
    first = await mem.search_runs("alpha", limit=1000)
    assert len(first["results"]) == schema.PAGE_SIZE and first["has_more"] is True
    second = await mem.search_runs("alpha", limit=1000, offset=schema.PAGE_SIZE)
    assert len(second["results"]) == schema.PAGE_SIZE
    assert not {h["id"] for h in first["results"]} & {h["id"] for h in second["results"]}
    assert all(len(h["snippet"]) <= 200 for h in first["results"])


async def test_listing_pages_newest_first_without_overlap_or_gaps(mem):
    ids = []
    for index in range(60):
        state = make_state(f"job {index}", at=T0 + timedelta(minutes=index))
        ids.append(state.task_id)
        await mem.record_run(state)
    seen, before = [], None
    for _ in range(5):
        page = await mem.list_runs(before=before)
        assert len(page["runs"]) <= schema.PAGE_SIZE
        seen += [r["id"] for r in page["runs"]]
        before = page["next_before"]
        if before is None:
            break
    assert seen == list(reversed(ids))


async def test_a_note_is_editable_and_searchable_but_the_facts_are_not_editable(mem):
    state = shop_run()
    await mem.record_run(state)
    assert await mem.set_run_note(state.task_id, "ordered for Priya's desk")
    assert [h["id"] for h in (await mem.search_runs("priya"))["results"]] == [state.task_id]
    run = await mem.get_run(state.task_id)
    assert run["goal"] == state.goal and run["status"] == "completed"
    with pytest.raises(MemoryRefused):
        await mem.set_run_note(state.task_id, "n" * (schema.MAX_NOTE_CHARS + 1))
    with pytest.raises(MemoryRefused):
        await mem.set_run_note(state.task_id, "my password is hunter2xyz")
    assert not await mem.set_run_note("f" * 32, "no such run")


async def test_deleting_a_run_removes_the_row_the_steps_and_the_search_text(mem):
    keep = make_state("keep zqkeepmarker", answer="kept")
    gone = shop_run("remove zqgonemarker", answer="removed zqanswermarker")
    await mem.record_run(keep)
    await mem.record_run(gone)
    assert b"zqgonemarker" in raw_bytes(mem)  # the control: the text really is on disk first
    assert await mem.delete_run(gone.task_id)
    assert await mem.get_run(gone.task_id) is None
    assert (await mem.search_runs("zqgonemarker"))["results"] == []
    assert (await mem.search_runs("zqanswermarker"))["results"] == []
    counts = await mem.counts()
    assert counts["runs"] == 1 and counts["steps"] == 0 and counts["search_rows"] == 1
    assert not await mem.delete_run(gone.task_id)
    path = mem.path
    await mem.close()
    data = path.read_bytes() + (
        path.with_name(path.name + "-wal").read_bytes()
        if path.with_name(path.name + "-wal").exists()
        else b""
    )
    assert b"zqgonemarker" not in data and b"zqanswermarker" not in data
    assert b"zqkeepmarker" in data


async def test_the_oldest_runs_are_removed_first_when_the_cap_is_reached(tmp_path):
    mem = await MemoryService.open(tmp_path / "m.db", max_runs=5)
    try:
        ids = []
        for index in range(8):
            state = shop_run(f"job number {index} zqprune{index}", at=T0 + timedelta(minutes=index))
            ids.append(state.task_id)
            await mem.record_run(state)
        page = await mem.list_runs()
        assert [r["id"] for r in page["runs"]] == list(reversed(ids[3:]))
        counts = await mem.counts()
        assert (counts["runs"], counts["search_rows"], counts["steps"]) == (5, 5, 10)
        assert (await mem.search_runs("zqprune0"))["results"] == []
        assert len((await mem.search_runs("zqprune7"))["results"]) == 1
    finally:
        await mem.close()


async def test_secrets_are_redacted_and_typed_or_file_text_is_never_on_disk(mem):
    page = view("https://bank.example.com/login?token=zqtokenvalue", ("e1", "textbox", "Password"))
    state = make_state(
        "log in; my password is zqpassword99 and the OTP is 482913",
        [
            Step(
                "browser.navigate",
                {"url": "https://bank.example.com/login?token=zqtokenvalue"},
                data=page,
            ),
            Step("browser.type", {"element_id": "e1", "text": "zqtypedsecret"}, data=page),
            Step(
                "workspace.create",
                {"path": "n.txt", "content": "zqfilecontent"},
                data={"path": "n.txt"},
            ),
        ],
        answer="I used key sk-zqabcdefghijklmnopqrstuvwxyz0123 to finish.",
    )
    await mem.record_run(state)
    run = await mem.get_run(state.task_id)
    assert "[redacted]" in run["goal"] and "[redacted]" in run["final_result"]
    await mem.close()
    data = mem.path.read_bytes()
    for needle in (
        b"zqpassword99",
        b"482913",
        b"zqtypedsecret",
        b"zqfilecontent",
        b"zqtokenvalue",
        b"zqabcdefgh",
    ):
        assert needle not in data, needle
    assert b"bank.example.com/login" in data  # origin and path are kept, the query is not


async def test_history_is_kept_per_project_scope(mem):
    a = make_state("scoped job one zqscope")
    b = make_state("scoped job two zqscope")
    await mem.record_run(a, project_id=P1)
    await mem.record_run(b, project_id=P2)
    assert [r["id"] for r in (await mem.list_runs(P1))["runs"]] == [a.task_id]
    assert (await mem.list_runs())["runs"] == []  # no project: sees no project's runs
    assert [h["id"] for h in (await mem.search_runs("zqscope", P2))["results"]] == [b.task_id]
    assert await mem.get_run(a.task_id, P2) is None
    assert not await mem.delete_run(a.task_id, P2)
    assert await mem.get_run(a.task_id, P1) is not None
    with pytest.raises(MemoryRefused):
        await mem.list_runs("not-a-project-id")


async def test_many_concurrent_writes_do_not_stall_the_event_loop(mem):
    gaps: list[float] = []
    stop = False

    async def ticker():
        last = time.perf_counter()
        while not stop:
            await asyncio.sleep(0.005)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    try:
        states = [shop_run(f"burst {i}") for i in range(40)]
        await asyncio.gather(*(mem.record_run(s) for s in states))
    finally:
        stop = True
        await task
    assert (await mem.counts())["runs"] == 40
    assert max(gaps) < 0.25, max(gaps)
