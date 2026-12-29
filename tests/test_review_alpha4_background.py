"""What the review of alpha.4 found in routines, timers and the background service (D188)."""

import asyncio
from datetime import timedelta

from test_background_job import T0, with_routine
from test_shell_core import Blocking, Harness

from zoro.autonomy.service import AutonomyService
from zoro.background import cli, state, unit


async def real(tmp_path):
    return await with_routine(tmp_path, page="https://shop.example/lamp")


async def test_a_page_routine_works_with_the_real_web_tool(tmp_path):
    world = await real(tmp_path)
    world.now = T0 + timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    assert report.status == "unchanged"


async def test_a_lost_connection_is_no_change_of_the_page(tmp_path):
    world = await real(tmp_path)
    seen = []
    for hour, down in enumerate((False, True, False), 1):
        world.down = down
        world.now = T0 + timedelta(hours=hour, seconds=5)
        seen += [r.status for r in await world.look()]
    assert world.calls == 0, "a model was asked although the page never changed"


async def test_a_change_after_the_first_part_of_the_page_is_seen(tmp_path):
    world = await real(tmp_path)
    seen = []
    for hour, price in enumerate(("10", "9"), 1):
        world.page = "intro " * 1500 + "price " + price
        world.now = T0 + timedelta(hours=hour, seconds=5)
        seen += [r.status for r in await world.look()]
    assert seen == ["unchanged", "done"]


async def test_a_timer_that_the_service_told_is_not_told_again(tmp_path):
    h = Harness(tmp_path, Blocking())
    where, told = tmp_path / "background", []

    async def notify(notice):
        told.append(notice)
        return True

    h.core.notify = notify
    h.core._timers.where = lambda: where
    await h.start()
    timer = h.core._timers.start(0.2, "tea")
    assert await h.core._timers.keep(timer, 0)
    # The service was a moment faster: it took the timer off the list and told the person.
    assert state.remove(where, timer.saved) == 1
    await asyncio.sleep(0.4)
    await h.stop()
    assert told == []


async def test_the_switch_on_the_command_line_is_not_undone_by_the_window(tmp_path, monkeypatch):
    monkeypatch.setenv("ZORO_AUTONOMY_DIR", str(tmp_path / "autonomy"))
    monkeypatch.setenv("ZORO_BACKGROUND_DIR", str(tmp_path / "background"))

    async def fine(*_):
        return None

    monkeypatch.setattr(unit, "on", fine)
    monkeypatch.setattr(unit, "off", fine)
    window = await AutonomyService.open(tmp_path / "autonomy", lambda: None)
    window.config.unattended.enabled = True
    await window.save()
    assert "is on" in await cli._switch("on")
    window.config.suggestions.enabled = True  # Any other switch in the open window.
    await window.save()
    await window.close()
    later = await AutonomyService.open(tmp_path / "autonomy", lambda: None)
    on = later.config.unattended.background
    await later.close()
    assert on, "the unit is enabled, but the job now sees that it is off and plans nothing"


async def test_a_run_cut_off_by_its_time_limit_still_counts_for_the_day(tmp_path, monkeypatch):
    from zoro.autonomy import unattended
    from zoro.autonomy.spent import Spent

    real_config = unattended.RuntimeConfig
    monkeypatch.setattr(
        unattended, "RuntimeConfig", lambda **k: real_config(**{**k, "timeout_seconds": 0.2})
    )
    world = await with_routine(tmp_path)

    async def slow(request):
        world.calls += 1  # The provider works on it and bills it.
        await asyncio.sleep(30)

    world.generate = slow
    world.now = T0 + timedelta(hours=1, seconds=5)
    (report,) = await world.look()
    used = Spent(tmp_path / "autonomy", lambda: world.now).used()
    assert world.calls == 1 and used > 0


async def test_a_job_that_cannot_work_is_not_started_every_minute_for_ever(tmp_path, monkeypatch):
    from zoro.background import job
    from zoro.background.waiting import Service

    monkeypatch.setenv("ZORO_AUTONOMY_DIR", str(tmp_path / "autonomy"))
    monkeypatch.setenv("ZORO_BACKGROUND_DIR", str(tmp_path / "background"))
    (tmp_path / "autonomy").mkdir()
    (tmp_path / "autonomy" / "config.json").write_text("{broken")
    where = tmp_path / "background"
    state.plan(where, 1000.0, ())
    assert await job.main() == 1  # What the service starts: it ends, and the plan stays due.
    now, starts = [2000.0], []
    service = Service(
        where,
        tell=print,
        start_job=lambda: starts.append(now[0]),
        clock=lambda: now[0],
        has_network=lambda: True,
        busy=lambda: False,
    )
    for _ in range(120):
        now[0] += service.step() or 3600
        if now[0] > 2000 + 3600:
            break
    service.close()
    assert len(starts) < 5
