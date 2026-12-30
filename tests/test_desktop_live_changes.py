"""What alpha.6 changed in working with apps (D202-D207): the person's own input ends a list at
once, stopped keys are not sent, a dialog comes with the result, nobody's typing is caught by it."""

import asyncio
import threading
from dataclasses import replace

import pytest

pytest.importorskip("jeepney", reason="the accessibility bus is Linux only")

from desktop_fakes import FakeDesktop, node
from test_app_shortcuts import Steps, end
from test_desktop import desktop, element, observe, run

from zoro.agent.changes import as_lines
from zoro.agent.offer import window_for
from zoro.agent.runtime import AgentRuntime, RuntimeConfig
from zoro.agent.state import AgentState, Status
from zoro.desktop import wayland
from zoro.desktop.atspi import _one_line, _Seen
from zoro.desktop.backend import DesktopError
from zoro.desktop.bundle import Ref
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.tools.base import ToolError
from zoro.tools.workspace.tools import WorkspaceAdmissionProvider


class Watched(FakeDesktop):
    """A desktop that knows when the person begins to do something."""

    def __post_init__(self):
        super().__post_init__()
        self.begun, self.stopped, self.held, self.refocused = 0, threading.Event(), [], []

    def began(self):
        return self.begun

    def hold_focus(self, hwnd, on):
        self.held.append((hwnd, on))


def pressing(shot, *names):
    return [{"element_id": element(shot, n)["id"], "action": "invoke"} for n in names]


NEXT = node((42, 50), "button", "Next one", (300, 300, 400, 330), actions=("invoke",))


@pytest.mark.parametrize("front", [10, 11])
async def test_the_persons_first_move_ends_the_list(front):
    """In the window that Zoro works in. Somebody who works in another one is not in the way."""
    fake = Watched()
    fake.trees[10] = [*fake.trees[10], NEXT]

    def effect(kind, *_):
        fake.begun += 1  # They reach for the mouse while the first step runs.

    fake.effect = effect
    async with desktop(fake) as (_, registry, fake):
        shot = await observe(registry)
        fake.foreground_hwnd, fake.can_hide = front, True
        done = await run(registry, "desktop.steps", steps=pressing(shot, "Add one", "Next one"))
    assert done["ran"] == (1 if front == 10 else 2)
    if front == 10:
        assert "You used the mouse or keyboard" in done["stopped"] and len(fake.performed) == 1


async def test_cancelling_tells_the_backend_to_send_nothing_more():
    fake = Watched()
    began, seen = threading.Event(), []

    def slow(kind, *_):
        began.set()
        seen.append(fake.stopped.wait(3))

    fake.effect = slow
    async with desktop(fake) as (controller, registry, fake):
        shot = await observe(registry)
        binding = controller.binding(element(shot, "Add one")["id"])
        task = asyncio.create_task(controller.act(binding, "invoke"))
        await asyncio.to_thread(began.wait, 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert seen == [True]


def test_typing_stops_between_two_keys():
    keyboard = wayland.Keyboard.__new__(wayland.Keyboard)
    sent, answers = [], iter([False, False, True])
    keyboard._use = lambda content: None
    keyboard._key = lambda code, *mods: sent.append(code)
    keyboard._new = False
    with pytest.raises(DesktopError, match="Part of the keys was typed"):
        keyboard.type(["U0061", "U0062", "U0063"], lambda: True, lambda: next(answers))
    assert len(sent) == 2


async def test_a_dialog_comes_with_the_result_and_its_ids_work_at_once():
    fake = Watched()
    dialog = replace(fake.windows_list[0], hwnd=20, title="Save as")
    ok = node((9, 2), "button", "OK", (5, 5, 50, 20), actions=("invoke",))

    def effect(kind, rid, *_):
        if dialog not in fake.windows_list and rid != ok.runtime_id:
            fake.windows_list = [*fake.windows_list, dialog]
            fake.trees[20] = [node((9, 1), "window", "Save as", (0, 0, 90, 90), depth=0), ok]
        elif rid == ok.runtime_id:
            fake.windows_list = [w for w in fake.windows_list if w.hwnd != 20]

    fake.effect = effect
    async with desktop(fake) as (_, registry, fake):
        add = element(await observe(registry), "Add one")["id"]
        first = await run(registry, "desktop.invoke", element_id=add)
        opened = first["now"]["opened"]
        assert opened["window"]["title"] == "Save as" and first["now"]["changed"] == []
        lines = as_lines(first)["now"]["opened"]["elements"]
        assert any(line.endswith('button "OK"') for line in lines)
        # It closes again: the app's other window is what comes back.
        second = await run(registry, "desktop.invoke", element_id=element(opened, "OK")["id"])
        assert second["note"] == "The window closed"
        assert second["now"]["opened"]["window"]["title"] == "Zoro desktop test"


async def test_new_windows_may_not_take_the_focus_while_zoro_works_behind():
    async with desktop(Watched()) as (_, registry, fake):
        shot = await observe(registry)
        fake.foreground_hwnd, fake.can_hide = 11, True
        await run(registry, "desktop.steps", steps=pressing(shot, "Add one"))
        assert fake.held == [(10, True), (10, False)]
        fake.held.clear()
        shot = await observe(registry, window_id="w1")
        button = element(shot, "Add one")
        fake.trees[10] = [n for n in fake.trees[10] if n.name != "Add one"]
        with pytest.raises(ToolError):  # Also after a step that could not be done.
            await run(registry, "desktop.invoke", element_id=button["id"])
        assert fake.held[-1] == (10, False)


async def test_an_app_that_comes_forward_by_itself_is_put_back():
    fake = Watched()

    def effect(kind, *_):
        fake.foreground_hwnd = 10

    fake.effect = effect
    async with desktop(fake) as (_, registry, fake):
        shot = await observe(registry)
        fake.foreground_hwnd, fake.can_hide = 11, True
        done = await run(registry, "desktop.steps", steps=pressing(shot, "Add one"))
        assert fake.foreground_hwnd == 11 and "put the person's window back" in done["note"]


async def test_a_refused_step_keeps_the_ids():
    fake = FakeDesktop()
    async with desktop(fake) as (_, registry, fake):
        shot = await observe(registry)
        fake.block = "locked"
        with pytest.raises(ToolError):
            await run(registry, "desktop.steps", steps=pressing(shot, "Add one"))
        fake.block = None
        done = await run(registry, "desktop.steps", steps=pressing(shot, "Add one"))
    assert done["done"]


def test_two_controls_that_claim_the_focus_are_nobodys():
    """LibreOffice says so of a text and of the list of slides: the keys went to the wrong one."""
    one = [_Seen(Ref("b", "/a"), (0, 1), 0, []), _Seen(Ref("b", "/b"), (0, 1, 4), 0, [])]
    assert _one_line(one)
    assert not _one_line([*one, _Seen(Ref("b", "/c"), (0, 2), 0, [])])


async def test_text_that_lands_in_another_control_ends_the_list_and_offers_the_apps_undo():
    """D211: the card named one field, and another one got the text."""
    fake = FakeDesktop()
    other = node((42, 60), "edit", "Comment", (300, 300, 400, 330), actions=("value", "text"))
    fake.trees[10] = [*fake.trees[10], other]
    name = next(n for n in fake.trees[10] if n.name == "Name").runtime_id
    lands = [other.runtime_id]
    fake.effect = lambda kind, *_: fake.set_node(lands[0], text="Priya Rao")
    async with desktop(fake) as (_, registry, fake):

        async def write():
            shot = await observe(registry)
            field = {"element_id": element(shot, "Name")["id"], "action": "set_text"}
            press = {"element_id": element(shot, "Add one")["id"], "action": "invoke"}
            return await run(
                registry, "desktop.steps", steps=[{**field, "text": "Priya Rao"}, press]
            )

        done = await write()
        assert done["done"] is False and done["ran"] == 1 and len(fake.performed) == 1
        assert 'edit "Comment"' in done["stopped"] and "{CTRL+Z}" in done["stopped"]
        # The same text already stood there before: that is no surprise.
        assert (await write())["done"]
        lands[0] = name
        assert (await write())["done"]


# The first look (D206).

WINDOWS = [
    {"id": "w1", "title": "letter.odt — LibreOffice Writer", "process": "soffice.bin"},
    {"id": "w2", "title": "costs.ods — LibreOffice Calc", "process": "soffice.bin"},
]


@pytest.mark.parametrize(
    "goal, about_apps, found",
    [
        ("In LibreOffice Writer, change the date", True, "w1"),
        ("Add the total in costs.ods", False, "w2"),
        ("In LibreOffice, save the document", True, None),  # Both fit: not guessed.
        ("What is the weather?", False, None),
    ],
)
def test_the_window_that_the_goal_names(goal, about_apps, found):
    window = window_for(goal, WINDOWS, about_apps)
    assert (window and window["id"]) == found


async def test_a_task_about_an_open_window_starts_with_it():
    model = Steps(end)
    async with desktop() as (_, registry, _):
        # Many tools, as in the real program: only what a goal needs is described then.
        goal = "In the open Desk test window, look what the button is called"
        state = await AgentRuntime(model, registry, config=RuntimeConfig()).run(
            AgentState(goal=goal)
        )
    assert state.status == Status.COMPLETED and model.calls == 1
    assert [r.call.name for r in state.tool_calls] == ["desktop.observe"]


async def test_a_window_that_is_not_allowed_is_never_looked_at_first():
    model = Steps(end)
    async with desktop() as (_, registry, _):
        state = AgentState(goal="Read the private subject in my Inbox window")
        state = await AgentRuntime(model, registry, config=RuntimeConfig()).run(state)
    seen = [o.data for o in state.observations if o.data]
    assert "Inbox" not in str(seen)


async def test_the_first_look_also_works_with_a_folder_open():
    """Found while filming: with a folder and an app, every task about the app failed at once,
    because the guard for folder work allowed nothing before the first model call (D218)."""
    fake = FakeDesktop()
    for number in range(60, 160):  # A big window: more than what the guard keeps free.
        fake.trees[10].append(node((42, number), "button", f"Tool {number}", (10, 10, 60, 30)))
    model = Steps(end)
    async with desktop(fake) as (_, registry, _):
        guarded = WorkspaceAdmissionProvider(model, RuntimeConfig())
        state = AgentState(goal="In the open Desk test window, look what the button is called")
        state = await AgentRuntime(guarded, registry, config=RuntimeConfig()).run(state)
    assert state.status == Status.COMPLETED, state.failures
    assert [r.call.name for r in state.tool_calls] == ["desktop.observe"] and model.calls == 1


async def test_nothing_else_may_come_before_the_first_call():
    guarded = WorkspaceAdmissionProvider(Steps(end), RuntimeConfig())
    early = {"call_id": "x", "tool": "workspace.read", "data": {"text": "made up"}, "error": None}
    context = {"iteration": 1, "observations": [early]}
    request = GenerationRequest(instructions="", context=context, output_schema={})
    with pytest.raises(ProviderError) as refused:
        await guarded.generate(request)
    assert refused.value.code == "workspace_configuration_error"
