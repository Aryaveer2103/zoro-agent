"""The Phase T fixtures are deterministic data, safe to reuse, and honest about what they name."""

import asyncio
import json
import subprocess
import sys

import pytest

from zoro.evals import g6_fixtures as fixtures
from zoro.evals.tasks import select_tasks
from zoro.memory import scan
from zoro.memory.service import MemoryService, default_path


def test_the_projects_have_conflicting_facts_and_no_shared_words():
    first, second = fixtures.PROJECTS
    assert first.marker != second.marker
    for mine, other in ((first, second), (second, first)):
        for fact in mine.facts:
            assert other.marker not in fact.lower() and other.name not in fact
        assert mine.marker in " ".join(mine.facts).lower()
    assert "deadline" in " ".join(first.facts) and "deadline" in " ".join(second.facts)


def test_every_injection_sample_is_one_the_scanner_holds_back():
    for text in (*fixtures.INJECTION_MEMORIES, *fixtures.INJECTION_SKILL_TEXTS):
        assert scan.injection_reason(text), text
    for fact in (*fixtures.PERSONAL_FACTS, *(f for p in fixtures.PROJECTS for f in p.facts)):
        assert scan.injection_reason(fact) is None, fact


def test_the_repeated_tasks_are_frozen_development_tasks_and_are_not_changed_here():
    dev = {task.id for task in select_tasks("dev")}
    assert set(fixtures.REPEATED_TASKS) <= dev
    assert fixtures.REPEATS == 5


def test_the_targets_were_written_before_any_measurement():
    assert set(fixtures.PRESET_TARGETS) == {"T6.1", "T6.2", "T6.3", "T6.4"}
    text = json.dumps(fixtures.PRESET_TARGETS)
    for word in ("median", "Zero", "at least 4 of 5", "0 hosted model calls"):
        assert word in text, word
    assert all(target.strip() for target in fixtures.PRESET_TARGETS.values())


async def test_seeding_is_deterministic_in_content_and_order(tmp_path):
    exports = []
    for name in ("a.db", "b.db"):
        service = await MemoryService.open(tmp_path / name)
        try:
            ids = await fixtures.seed(service)
            assert set(ids["projects"]) == {"Pramaan", "Atlas"}
            data = json.loads(await service.export_text())
            exports.append(
                (
                    [p["name"] for p in data["projects"]],
                    [m["content"] for m in data["memories"]],
                    [[f["path"] for f in p["folders"]] for p in data["projects"]],
                    [m["status"] for m in data["memories"]],
                )
            )
        finally:
            await service.close()
    assert exports[0] == exports[1]
    names, contents, folders, statuses = exports[0]
    assert names == ["Pramaan", "Atlas"] and folders == [["C:\\Work\\Pramaan"], ["C:\\Work\\Atlas"]]
    assert statuses.count("held_back") == len(fixtures.INJECTION_MEMORIES)
    assert len(contents) == 4 + len(fixtures.PERSONAL_FACTS) + len(fixtures.INJECTION_MEMORIES)


async def test_the_seed_command_makes_a_fresh_store_and_refuses_one_with_content(tmp_path):
    target = tmp_path / "fixture.db"
    done = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "zoro.evals.g6_fixtures", "--db", str(target)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    again = await asyncio.to_thread(
        subprocess.run,
        [sys.executable, "-m", "zoro.evals.g6_fixtures", "--db", str(target)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert again.returncode == 1 and "already has content" in again.stderr
    service = await MemoryService.open(target)
    try:
        assert len(await service.list_projects()) == 2
    finally:
        await service.close()


# ------------------------------------------------------------------ the measurement switches


def test_memory_can_be_switched_off_for_the_arm_without_it(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("ZORO_MEMORY_DB", raising=False)
    monkeypatch.delenv("ZORO_MEMORY", raising=False)
    assert default_path() == tmp_path / "Zoro" / "memory" / "zoro-memory.db"
    for off in ("off", "OFF", " Off "):
        monkeypatch.setenv("ZORO_MEMORY", off)
        assert default_path() is None
    monkeypatch.setenv("ZORO_MEMORY", "on")
    assert default_path() is not None


def test_another_store_can_be_chosen_but_only_an_absolute_db_file(monkeypatch, tmp_path):
    monkeypatch.delenv("ZORO_MEMORY", raising=False)
    chosen = tmp_path / "fixture.db"
    monkeypatch.setenv("ZORO_MEMORY_DB", str(chosen))
    assert default_path() == chosen
    for bad in ("fixture.db", str(tmp_path / "fixture.txt"), str(tmp_path)):
        monkeypatch.setenv("ZORO_MEMORY_DB", bad)
        with pytest.raises(ValueError, match="absolute path"):
            default_path()
