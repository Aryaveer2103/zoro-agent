"""What a fresh reviewer broke in alpha.6 before its release (D213). Each of these failed first."""

import asyncio
import io
import sys
import threading
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from autonomy_fakes import Approvals, World
from desktop_fakes import FakeDesktop, node
from test_app_shortcuts import Steps, act, end, look, yes
from test_desktop import desktop, element, observe, run
from test_resume import RUN, Goes, create, finish, goes_on, seed, step

from zoro import online
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.autonomy import health
from zoro.autonomy.journal import ActionJournal
from zoro.desktop.keys import moves_on, parse_keys
from zoro.desktop.tools import register_desktop_look
from zoro.intelligence.generative.base import ProviderError
from zoro.memory.replay import SkillReplayProvider, replay_config
from zoro.memory.skills import Replay, draft_from_run
from zoro.policy.approvals import ApprovalDecision
from zoro.session import Session, run_goal
from zoro.tools.base import ToolError

linux = pytest.mark.skipif(
    sys.platform == "win32", reason="Shortcuts, zoom and AT-SPI are for Linux; Windows refuses them"
)

MOVERS = ["{CTRL+SHIFT+TAB}", "{F6}", "{CTRL+PAGEDOWN}", "{CTRL+L}", "{SHIFT+F6}", "{CTRL+1}"]


@pytest.mark.parametrize("mover", MOVERS)
def test_a_shortcut_may_move_the_focus_too(mover):
    assert moves_on(parse_keys(mover + "x"))
    assert not moves_on(parse_keys("x" + mover))


@pytest.mark.parametrize(
    "keys", ["{CTRL+S}x", "{CTRL+END}x", "{SHIFT+LEFT}x", "{CTRL+A}x", "x{UP}"]
)
def test_editing_keys_stay_where_they_are(keys):
    assert not moves_on(parse_keys(keys))


@linux
@pytest.mark.parametrize("mover", ["{TAB}", *MOVERS])
@pytest.mark.parametrize("front", [True, False])
async def test_no_text_after_a_mover_where_a_password_field_is(mover, front):
    fake = FakeDesktop(can_hide=True)
    fake.foreground_hwnd = 10 if front else 13
    fake.set_node((42, 3), focused=True)
    fake.focused_pair = (10, (42, 3))
    async with desktop(fake) as (_, registry, _f):
        listed = await run(registry, "desktop.list_windows")
        seen = await observe(registry, window_id=listed["windows"][0]["id"])
        keys = {"action": "send_keys", "element_id": element(seen, "Name")["id"]}
        with pytest.raises(ToolError) as refused:
            await run(registry, "desktop.steps", steps=[{**keys, "keys": f"{mover}hunter2"}])
    assert refused.value.code == "desktop_password_field"
    assert not fake.key_log and not fake.hidden_keys


@linux
@pytest.mark.parametrize(
    "drawn",
    [
        node((42, 20), "image", "Buy now", (120, 120, 220, 150), actions=("invoke",)),
        node((42, 20), "button", "Pay 500 EUR", (110, 110, 690, 400), actions=("invoke",)),
        node((42, 20), "button", "Pay 500 EUR", (120, 120, 220, 150)),
    ],
)
async def test_a_payment_that_the_app_names_is_not_clicked_in_a_picture(drawn):
    fake = FakeDesktop()
    fake.trees[10] = [fake.trees[10][0], drawn]
    async with desktop(fake) as (controller, registry, _):
        register_desktop_look(registry, controller, can_see=lambda: True)
        await observe(registry)
        await run(registry, "desktop.look")
        picture = (await run(registry, "desktop.zoom", x=70, y=35))["picture_id"]
        with pytest.raises(ToolError) as refused:
            await run(
                registry, "desktop.click_at", picture=picture, x=70, y=35, what="the blue area",
                sure=True,
            )  # fmt: skip
    assert refused.value.code == "desktop_financial_blocked" and not fake.mouse_log


class Holds(FakeDesktop):
    held: tuple[bool, ...] = ()
    door = threading.Event()

    def hold_focus(self, hwnd, on):
        self.held = (*self.held, on)
        if on:
            self.door.wait(1)


async def test_showing_a_control_never_holds_the_focus():
    fake = Holds(can_hide=True)
    fake.foreground_hwnd = 13
    async with desktop(fake) as (_, registry, _f):
        listed = await run(registry, "desktop.list_windows")
        seen = await observe(registry, window_id=listed["windows"][0]["id"])
        with pytest.raises(ToolError):
            await run(registry, "desktop.show", element_id=element(seen, "Add one")["id"])
    assert True not in fake.held


@pytest.mark.parametrize("several", [False, True])
async def test_a_stop_lets_the_focus_go(several):
    fake = Holds(can_hide=True)
    fake.door = threading.Event()
    fake.foreground_hwnd = 13
    async with desktop(fake) as (_, registry, _f):
        listed = await run(registry, "desktop.list_windows")
        seen = await observe(registry, window_id=listed["windows"][0]["id"])
        one = element(seen, "Add one")["id"]
        call = (
            run(registry, "desktop.steps", steps=[{"action": "invoke", "element_id": one}])
            if several
            else run(registry, "desktop.invoke", element_id=one)
        )
        task = asyncio.create_task(call)
        while not fake.held:  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        task.cancel()
        fake.door.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(0.05)
    assert fake.held[-1] is False


async def test_a_step_that_may_have_happened_is_not_handed_over(tmp_path):
    store, world = seed(tmp_path, step("a1", "pending", "order.txt")), World()
    registry = world.registry()
    real = registry.prepare

    def prepare(call):
        prepared = real(call)

        async def execute():
            world.effects.append("order.txt")
            raise ToolError("tool_timeout", "It may or may not have happened")

        return replace(prepared, execute=execute) if call.name == "workspace.create" else prepared

    registry.prepare = prepare
    model = Goes(create("order-again.txt"), finish())
    state, _ = await goes_on(tmp_path, store, registry, Approvals(), model)
    assert world.effects == ["order.txt"] and not model.seen
    assert state.status != Status.COMPLETED
    assert [a.state for a in (await store.load(RUN)).actions] == ["uncertain"]
    await store.close()


async def _no(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=False)


def _session(tmp_path, *moves):
    model = Goes(*moves)
    return Session(RuntimeConfig(), tmp_path / "a", model, World().registry(), None, None)


async def test_a_no_is_not_asked_again_after_a_lost_connection(tmp_path):
    store = ActionJournal(tmp_path / "actions")
    lost = ProviderError("provider_unavailable", "gone")
    session = _session(tmp_path, create("secret.txt"), lost, lost, lost)
    await run_goal(session, AgentState(goal="g"), _no, journal=store)
    states = [a.state for view in await store.list_unfinished() for a in view.actions]
    assert "pending" not in states
    await store.close()


async def test_a_task_that_simply_failed_offline_is_over(tmp_path, monkeypatch):
    monkeypatch.setattr(online, "online", lambda: False)
    store = ActionJournal(tmp_path / "actions")
    stop = {"kind": "fail", "reason": "The person said no"}
    session = _session(tmp_path, create("x.txt"), stop)
    await run_goal(session, AgentState(goal="g"), _no, journal=store)
    assert await store.list_unfinished() == []
    await store.close()


async def test_a_task_goes_on_with_its_whole_goal(tmp_path):
    store = ActionJournal(tmp_path / "actions")
    goal = "Sort the invoices.\n" + "Detail of the task. " * 40 + "Do NOT touch the folder 2025."
    lost = ProviderError("provider_unavailable", "gone")
    session = _session(tmp_path, create("x.txt"), lost, lost, lost)
    await run_goal(session, AgentState(goal=goal), Approvals(), journal=store)
    (view,) = await store.list_unfinished()
    assert view.whole == goal and len(view.goal) <= 500
    await store.close()


def _switching(state):
    fake = FakeDesktop()
    fake.set_node((42, 5), states=(state,))

    def effect(kind, rid):
        if kind == "toggle":
            before = fake.find(10, rid).states
            fake.set_node(rid, states=("on",) if "off" in before else ("off",))

    fake.effect = effect
    return fake


async def _did(fake, *moves):
    async with desktop(fake) as (_, registry, _f):
        state = AgentState(goal="Switch remember me on")
        await AgentRuntime(Steps(*moves), registry, approval=yes([])).run(state)
    return draft_from_run(state)


async def test_a_learned_switch_knows_which_way():
    draft = await _did(_switching("off"), look, act({"on": "Remember me", "action": "toggle"}), end)
    assert "switch on" in draft.summary[0]
    fake = _switching("on")
    async with desktop(fake) as (_, registry, _f):
        ready = Replay("s", "n", 1, draft.plan, {})
        provider = SkillReplayProvider(ready, [s.name for s in registry.specs()])
        config = replay_config(ready, RuntimeConfig())
        state = AgentState(goal="Switch remember me on")
        await AgentRuntime(provider, registry, config=config, approval=yes([])).run(state)
    assert "on" in fake.find(10, (42, 5)).states and not fake.performed


@linux
async def test_a_shortcut_in_small_letters_is_no_typed_text():
    fake = FakeDesktop()
    fake.focused_pair = (10, (42, 3))
    keys = act({"on": "Name", "action": "send_keys", "keys": "{CTRL+s}"})
    draft = await _did(fake, look, keys, end)
    assert "<CTRL+S>" in draft.summary[0] and not draft.plan.params


@linux
@pytest.mark.parametrize("pid,counts", [(777, False), (5, True)])
def test_only_a_window_of_the_same_app_shows_that_a_press_arrived(pid, counts, monkeypatch):
    from zoro.desktop import atspi
    from zoro.desktop.backend import DesktopError

    monkeypatch.setattr(atspi, "_ANSWER_S", 0.2)
    backend, looks = atspi.AtspiBackend.__new__(atspi.AtspiBackend), []

    def windows():
        looks.append(1)
        old = SimpleNamespace(id=1, pid=5)
        return [old] if len(looks) < 3 else [old, SimpleNamespace(id=2, pid=pid)]

    backend._compositor = SimpleNamespace(windows=windows)
    backend._bundle = SimpleNamespace(
        actions=lambda refs: [["click"]], press=lambda *a: ("late", None)
    )
    if counts:
        assert backend._press("ref", 5)
    else:
        with pytest.raises(DesktopError, match="may have happened"):
            backend._press("ref", 5)


async def test_text_in_a_field_that_was_not_there_before_ends_the_list():
    fake = FakeDesktop()
    fake.focused_pair = (10, (42, 3))
    fake.set_node((42, 3), text="")
    real, text = fake.keys, "Dear Anna, see you"

    def keys(strokes):
        real(strokes)
        new = node((42, 40), "edit", "Quick reply", (120, 455, 420, 480), actions=("value",))
        fake.trees[10].append(replace(new, text=text, focused=True))

    fake.keys = keys
    async with desktop(fake) as (_, registry, _f):
        seen = await observe(registry)
        steps = [
            {"action": "send_keys", "element_id": element(seen, "Name")["id"], "keys": text},
            {"action": "invoke", "element_id": element(seen, "Add one")["id"]},
        ]
        done = await run(registry, "desktop.steps", steps=steps)
    assert not done["done"] and done["ran"] == 1 and "Quick reply" in done["stopped"]


async def test_a_full_disk_is_told_and_told_once(tmp_path, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(health, "write_atomic", full)
    said, now = [], datetime.now(UTC)
    kept = health.Health(tmp_path, lambda: now, said.append, problem=lambda: "0 MB are free")
    for _ in range(3):
        kept.paused(SimpleNamespace(id="s1", name="N"), now, "0 MB are free")
    assert [r.status for r in said] == ["paused"]


@pytest.mark.parametrize("name,there", [("ppp0", True), ("lo", False)])
def test_a_route_without_a_gateway_is_a_network(name, there, monkeypatch):
    table = (
        "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\n"
        f"{name}\t00000000\t00000000\t0001\t0\t0\t0\t00000000\n"
    )
    monkeypatch.setattr(online.sys, "platform", "linux")
    monkeypatch.setattr(
        online, "open", lambda p, **k: io.StringIO("" if "ipv6" in p else table), raising=False
    )
    assert online.online() is there


async def _behind(fake, **step):
    fake.foreground_hwnd = 11  # Their mail. In Zoro's own window it means: they answered (D221).
    async with desktop(fake) as (_, registry, _f):
        listed = await run(registry, "desktop.list_windows")
        seen = await observe(registry, window_id=listed["windows"][0]["id"])
        name = step.pop("on")
        step["element_id"] = element(seen, name)["id"]
        return await run(registry, "desktop.steps", steps=[step])


@pytest.mark.parametrize(
    "opener",
    [
        node((42, 20), "menu", "Format", (120, 120, 220, 150), actions=("invoke",)),
        replace(
            node((42, 20), "button", "Format", (120, 120, 220, 150), actions=("invoke",)),
            popup=True,
        ),
        node((42, 20), "combobox", "Format", (120, 120, 220, 150), actions=("invoke",)),
    ],
)
async def test_no_menu_opens_in_a_window_behind_the_person(opener):
    """An open menu gets the keyboard: what the person typed went into it (hidden task 3)."""
    fake = FakeDesktop(can_hide=True)
    fake.trees[10].append(opener)
    with pytest.raises(ToolError) as refused:
        await _behind(fake, on="Format", action="invoke")
    assert refused.value.code == "desktop_not_foreground" and not fake.performed


@linux
@pytest.mark.parametrize("keys", ["{F10}", "{SHIFT+F10}"])
async def test_no_menu_key_goes_to_a_window_behind_the_person(keys):
    fake = FakeDesktop(can_hide=True)
    fake.set_node((42, 3), focused=True)
    with pytest.raises(ToolError) as refused:
        await _behind(fake, on="Name", action="send_keys", keys=keys)
    assert refused.value.code == "desktop_not_foreground" and not fake.hidden_keys


async def test_an_entry_of_a_menu_may_still_be_pressed_there():
    fake = FakeDesktop(can_hide=True)
    entry = node((42, 20), "menuitem", "Save", (120, 120, 220, 150), actions=("invoke",))
    fake.trees[10].append(entry)
    assert (await _behind(fake, on="Save", action="invoke"))["done"]
