"""Exact commands in the window (D176): no model, and nothing that asked before stops asking."""

import asyncio
from types import SimpleNamespace

import pytest
from routing_fakes import Recorder, finish
from test_routing_shell import RHarness

from zoro.quick import local
from zoro.shell import core as core_module


def harness(tmp_path):
    h = RHarness(tmp_path, Recorder(finish("from the model")), settings=None)
    h.core.quick_on = True
    app = SimpleNamespace(name="firefox", process="firefox")
    h.session.desktop = SimpleNamespace(
        allow=SimpleNamespace(names=lambda: ("firefox",), entry=lambda name: app),
        point=lambda call: SimpleNamespace(close=lambda: None),
        take_back=lambda: None,
    )
    return h


def launched(h):
    return [app for tool, app in h.effects if tool == "desktop.launch_app"]


async def ended(h):
    await h.until(lambda: h.core._task is None and h.view()["result"] is not None)
    return h.view()["result"]


async def close(h):
    h.core.quit()
    await h.serving


async def test_a_local_command_needs_no_model_and_no_choice_of_one(tmp_path):
    h = harness(tmp_path)
    h.hub.view = lambda: {"selected": None}
    await h.start()
    h.core.submit("what time is it?")
    result = await ended(h)
    assert result["status"] == "completed" and result["answer"].startswith("It is ")
    assert h.default.requests == []
    await close(h)


async def test_opening_an_app_still_asks_and_again_asks_again(tmp_path):
    h = harness(tmp_path)
    await h.start()
    for command, expected in (("open firefox", 1), ("again", 2)):
        h.core.submit(command)
        await h.until(lambda: h.view()["approval"] is not None)
        assert len(launched(h)) == expected - 1  # Nothing before the click.
        h.core.approve(h.view()["approval"]["call_id"])
        await ended(h)
        assert len(launched(h)) == expected
    h.core.submit("open firefox")
    await h.until(lambda: h.view()["approval"] is not None)
    h.core.deny(h.view()["approval"]["call_id"])
    await ended(h)
    assert len(launched(h)) == 2 and h.default.requests == []
    await close(h)


async def test_what_is_not_exact_goes_to_the_model(tmp_path):
    h = harness(tmp_path)
    await h.start()
    h.core.submit("open firefox and search for lamps")
    result = await ended(h)
    assert result["answer"] == "from the model" and len(h.default.requests) == 1
    h.core.submit("again")  # The last thing was not an exact action.
    await ended(h)
    assert len(h.default.requests) == 2 and launched(h) == []
    await close(h)


async def test_it_keeps_the_write_check_the_journal_and_the_project(tmp_path, monkeypatch):
    """The same boundary as controls 02 to 04 of the routed fast path (g9)."""
    seen = []
    original = core_module.run_goal

    async def spy(session, state, approval, **kwargs):
        seen.append(kwargs)
        return await original(session, state, approval, **kwargs)

    monkeypatch.setattr(core_module, "run_goal", spy)
    h = harness(tmp_path)
    await h.start()
    h.core.memory.scope = "pramaan"
    for command in ("list files", "tell me something"):
        h.core.submit(command)
        await ended(h)
    quick, normal = seen
    assert quick["project_id"] == normal["project_id"] == "pramaan"
    assert quick["gate"] is normal["gate"] and quick["journal"] is normal["journal"]
    assert quick["checkpoint"] == normal["checkpoint"]
    assert len(h.default.requests) == 1
    await close(h)


async def test_a_timer_rings_once_and_can_be_cancelled(tmp_path):
    rang = []

    async def ring(timer):
        rang.append(timer.note)

    timers = local.Timers(ring)
    timers.start(0, "tea")
    timers.start(60, "bread")
    await asyncio.sleep(0.02)
    assert rang == ["tea"] and "bread" in timers.told()
    assert timers.cancel(newest=True) == 1 and timers.told() == "No timer is running."


def test_battery_is_read_from_its_files(tmp_path):
    cell = tmp_path / "BAT0"
    cell.mkdir()
    for name, text in (("type", "Battery"), ("capacity", "81"), ("status", "Discharging")):
        (cell / name).write_text(text + "\n")
    assert local.battery(tmp_path) == "The battery is at 81%, discharging."
    assert "does not report" in local.battery(tmp_path / "none")


async def test_the_sound_system_gets_fixed_words_only(monkeypatch):
    asked = []

    async def program(*command):
        asked.append(command[1:])
        return "Volume: 0.40 [MUTED]"

    monkeypatch.setattr(local.shutil, "which", lambda _: "/usr/bin/wpctl")
    monkeypatch.setattr(local, "_program", program)
    assert await local.volume(40) == "The volume is 40%, muted."
    assert asked[0] == ("set-volume", "--limit", "1.0", "@DEFAULT_AUDIO_SINK@", "40%")


async def test_a_missing_sound_system_is_said_plainly(monkeypatch):
    monkeypatch.setattr(local.shutil, "which", lambda _: None)
    with pytest.raises(local.QuickError, match="PipeWire"):
        await local.volume("up")
