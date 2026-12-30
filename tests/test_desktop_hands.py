"""D192-D195: the mouse, several steps, work behind the person's back and clicks in a picture."""

import asyncio
import json
from dataclasses import replace

import pytest
from desktop_fakes import MEDIUM, FakeDesktop, FakeHighlighter, _dots, node
from test_desktop import ALLOW, Script, desktop, element, latest_id, observe, run, tool

pytest.importorskip("jeepney", reason="the mouse and background work are for Linux")

from zoro.agent.runtime import AgentRuntime
from zoro.agent.showing import only_showing
from zoro.agent.state import AgentState
from zoro.desktop import guard, pictures, wayland
from zoro.desktop.atspi import key_for
from zoro.desktop.backend import DesktopError, RawWindow
from zoro.desktop.compositor import _lua
from zoro.desktop.service import DesktopController
from zoro.desktop.tools import register_desktop_look
from zoro.tools.base import ToolCall, ToolError


@pytest.fixture(autouse=True)
def hands(monkeypatch):
    monkeypatch.setattr(DesktopController, "full_hands", True)


def center(rect):
    return (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2


def reachable(fake):
    """Every control owns its own middle, as in a window that nothing covers."""
    for item in fake.trees[10]:
        fake.point_owner[center(item.rect)] = item.runtime_id


def prepare(registry, name, **arguments):
    return registry.prepare(ToolCall(name=name, arguments=arguments))


async def refused(registry, name, **arguments):
    with pytest.raises(ToolError) as error:
        await run(registry, name, **arguments)
    return error.value.code


# When Zoro keeps its hands off.


@pytest.mark.parametrize(
    "process, app",
    [
        ("keepassxc", ""),
        ("KeePassXC.exe", ""),
        ("python3.12", "org.keepassxc.KeePassXC"),
        ("electron", "Bitwarden"),
        ("1password", ""),
        ("seahorse", "org.gnome.seahorse.Application"),
        ("secrets", "org.gnome.World.Secrets"),
    ],
)
async def test_a_password_app_is_neither_read_nor_used_even_when_it_is_allowed(process, app):
    fake = FakeDesktop()
    fake.windows_list[0] = RawWindow(
        10, "Vault", 900, process.lower(), MEDIUM, (100, 100, 700, 500), app
    )
    allow = {"apps": [*ALLOW["apps"], {"name": "Vault", "process": process.lower()}]}
    async with desktop(fake, allow=allow) as (_, registry, _fake):
        assert await refused(registry, "desktop.observe") == "desktop_password_app"


@pytest.mark.parametrize("name", ["firefox", "kitty", "passport", "org.gnome.TextEditor", "code"])
def test_other_apps_are_not_taken_for_password_apps(name):
    assert not guard.is_password_manager(name, name) and not guard.asks_for_password(name, name)


@pytest.mark.parametrize(
    "layers, problem",
    [
        (["waybar", "notifications"], None),
        (["waybar", "polkit-agent"], "prompt"),
        (["gtklock"], "locked"),
        (["quickshell:lockscreen"], "locked"),
    ],
)
def test_lock_screens_and_password_prompts_are_known_by_their_layer(layers, problem):
    assert guard.layer_problem(layers) == problem


def test_a_running_locker_counts_as_locked(tmp_path):
    (tmp_path / "77").mkdir()
    (tmp_path / "77" / "comm").write_text("bash\n")
    assert not guard.locker_running(tmp_path)
    (tmp_path / "78").mkdir()
    (tmp_path / "78" / "comm").write_text("swaylock\n")
    assert guard.locker_running(tmp_path)


@pytest.mark.parametrize(
    "block, code", [("locked", "desktop_locked"), ("prompt", "desktop_system_prompt")]
)
async def test_nothing_is_done_behind_a_lock_or_a_password_prompt(block, code):
    async with desktop() as (_, registry, fake):
        shot = await observe(registry)
        fake.block = block
        add, name = element(shot, "Add one")["id"], element(shot, "Name")["id"]
        steps = [{"action": "invoke", "element_id": add}]
        assert await refused(registry, "desktop.steps", steps=steps) == code
        assert await refused(registry, "desktop.focus_window", window_id="w1") == code
        assert await refused(registry, "desktop.launch_app", app="Desk test") == code
        assert await refused(registry, "desktop.set_text", element_id=name, text="x") == code
        assert fake.performed == fake.launched == []


async def test_zoro_waits_while_the_person_types_and_stops_if_that_goes_on():
    async with desktop(pause_s=0.2) as (_, registry, fake):
        add = element(await observe(registry), "Add one")["id"]
        fake.busy = 1
        assert (await run(registry, "desktop.invoke", element_id=add))["done"]
        fake.busy = 10_000
        assert await refused(registry, "desktop.invoke", element_id=add) == "desktop_person_active"
        assert len(fake.performed) == 1


@pytest.mark.parametrize("behind", ["the app", "their mail"])
async def test_an_answer_in_zoros_own_window_gives_the_keyboard_back_to_where_they_came_from(
    behind,
):
    fake = FakeDesktop(can_hide=True)
    async with desktop(fake) as (_, registry, _fake):
        size = element(await observe(registry), "Size")["id"]
        if behind == "their mail":
            fake.windows_list.insert(0, fake.windows_list.pop(1))
        fake.foreground_hwnd = 13  # The card was answered in Zoro's window.
        menu = {"steps": [{"element_id": size, "action": "expand"}]}
        if behind == "the app":
            assert (await run(registry, "desktop.steps", **menu))["ran"] == 1
            assert fake.performed and fake.foreground_hwnd == 10
        else:
            assert await refused(registry, "desktop.steps", **menu) == "desktop_not_foreground"
            assert not fake.performed and fake.foreground_hwnd == 13


async def test_a_step_that_works_behind_their_window_does_not_bring_the_app_to_the_front():
    fake = FakeDesktop(can_hide=True)
    async with desktop(fake) as (_, registry, _fake):
        add = element(await observe(registry), "Add one")["id"]
        fake.foreground_hwnd = 13  # They answered, and go on writing in Zoro's window.
        assert (await run(registry, "desktop.invoke", element_id=add))["done"]
        assert fake.performed and fake.foreground_hwnd == 13


async def test_nobody_loses_the_keyboard_while_they_write_in_zoros_window():
    fake = FakeDesktop(can_hide=True)
    async with desktop(fake, pause_s=0.2) as (_, registry, _fake):
        size = element(await observe(registry), "Size")["id"]
        fake.foreground_hwnd = 13
        fake.quiet = lambda seconds: False
        menu = {"steps": [{"element_id": size, "action": "expand"}]}
        said = await refused(registry, "desktop.steps", **menu)
        assert said in ("desktop_person_active", "desktop_not_foreground")
        assert not fake.performed and fake.foreground_hwnd == 13


def _with_menu(fake, *, wrong=False, moved=0):
    """Expanding "Size" shows an entry; going to another window closes it, as in every toolkit."""

    def effect(kind, *what):
        if kind == "expand" and what[0] == (42, 9):
            again = len(fake.performed) > 1
            name = "Delete all" if wrong and again else "Turn right"
            down = moved if again else 0
            place = (120, 410 + down, 320, 430 + down)
            entry = node((-1, 1), "menuitem", name, place, actions=("invoke",), popup=True)
            fake.trees[10] += [entry]

    fake.effect = effect


async def _approved_in_zoro(fake):
    fake.foreground_hwnd = 13
    fake.trees[10] = [n for n in fake.trees[10] if not n.popup]


@pytest.mark.parametrize("moved", [0, 7])
async def test_a_menu_that_closed_because_the_person_said_yes_is_opened_again(moved):
    fake = FakeDesktop(can_hide=True)
    _with_menu(fake, moved=moved)
    async with desktop(fake) as (_, registry, _fake):
        size = element(await observe(registry), "Size")["id"]
        opened = await run(
            registry, "desktop.steps", steps=[{"element_id": size, "action": "expand"}]
        )
        entry = next(e for e in opened["now"]["changed"] if e["name"] == "Turn right")["id"]
        prepared = prepare(
            registry, "desktop.steps", steps=[{"element_id": entry, "action": "invoke"}]
        )
        await _approved_in_zoro(fake)
        assert (await prepared.execute()).done
        assert [p[1:3] for p in fake.performed] == [
            ((42, 9), "expand"),
            ((42, 9), "expand"),
            ((-1, 1), "invoke"),
        ]


async def test_another_entry_at_that_place_is_not_pressed_when_the_menu_is_opened_again():
    fake = FakeDesktop(can_hide=True)
    _with_menu(fake, wrong=True)
    async with desktop(fake) as (_, registry, _fake):
        size = element(await observe(registry), "Size")["id"]
        opened = await run(
            registry, "desktop.steps", steps=[{"element_id": size, "action": "expand"}]
        )
        entry = next(e for e in opened["now"]["changed"] if e["name"] == "Turn right")["id"]
        prepared = prepare(
            registry, "desktop.steps", steps=[{"element_id": entry, "action": "invoke"}]
        )
        await _approved_in_zoro(fake)
        with pytest.raises(ToolError):
            await prepared.execute()
        assert all(p[2] == "expand" for p in fake.performed)


async def test_typing_in_another_window_does_not_stop_a_press_behind_it():
    async with desktop(pause_s=0.0) as (_, registry, fake):
        shot = await observe(registry)
        fake.foreground_hwnd, fake.busy = 11, 10_000
        add = element(shot, "Add one")["id"]
        assert (await run(registry, "desktop.invoke", element_id=add))["done"]


# The mouse.


async def test_the_mouse_acts_at_the_middle_of_the_control_and_only_in_front():
    async with desktop() as (_, registry, fake):
        reachable(fake)
        shot = await observe(registry)
        red, green = element(shot, "Red"), element(shot, "Green")
        at, to = center(red["rect"]), center(green["rect"])
        for action, extra, expected in [
            ("right_click", {}, ("right", *at, (0, 0))),
            ("double_click", {}, ("double", *at, (0, 0))),
            ("scroll", {"direction": "up", "amount": 3}, ("scroll", *at, (0, -3))),
            ("scroll", {"direction": "right"}, ("scroll", *at, (1, 5))),
            ("drag", {"to_element_id": green["id"]}, ("drag", *at, to)),
        ]:
            await run(registry, "desktop.mouse", element_id=red["id"], action=action, **extra)
            assert fake.mouse_log[-1] == (10, *expected)
        done = len(fake.mouse_log)
        fake.foreground_hwnd = 11
        code = await refused(registry, "desktop.mouse", element_id=red["id"], action="double_click")
        assert code == "desktop_not_foreground" and len(fake.mouse_log) == done


async def test_what_covers_a_control_never_gets_its_click():
    async with desktop() as (_, registry, fake):
        red = element(await observe(registry), "Red")  # Nothing owns the point.
        code = await refused(registry, "desktop.mouse", element_id=red["id"], action="right_click")
        assert code == "desktop_occluded" and fake.mouse_log == []


async def test_scrolling_to_the_end_stops_when_nothing_new_comes():
    async with desktop() as (_, registry, fake):
        reachable(fake)
        colour = element(await observe(registry), "Colour")
        left = [3]

        def effect(kind, *_):
            if left[0]:
                left[0] -= 1
                fake.trees[10].append(
                    node((9, left[0]), "listitem", f"Row {left[0]}", (1, 1, 2, 2))
                )

        fake.effect = effect
        result = await run(
            registry, "desktop.mouse", element_id=colour["id"], action="scroll", to_end=True
        )
        assert len(fake.mouse_log) == 4
        assert {e["name"] for e in result["now"]["changed"]} == {"Row 0", "Row 1", "Row 2"}


async def test_the_mouse_card_says_what_happens_and_money_stays_blocked():
    async with desktop() as (_, registry, fake):
        shot = await observe(registry)
        red, green, buy = (element(shot, n)["id"] for n in ("Red", "Green", "Buy now"))
        shown = prepare(
            registry, "desktop.mouse", element_id=red, action="drag", to_element_id=green
        ).approval_display
        assert shown.fields[-1] == ("Action", 'drag to listitem "Green"')
        for extra in ({"element_id": buy, "action": "double_click"},
                      {"element_id": red, "action": "drag", "to_element_id": buy}):  # fmt: skip
            with pytest.raises(ToolError) as error:
                prepare(registry, "desktop.mouse", **extra)
            assert error.value.code == "desktop_financial_blocked"
        with pytest.raises(ToolError) as error:
            prepare(registry, "desktop.mouse", element_id=red, action="drag")
        assert error.value.code == "invalid_arguments"


# Several steps.


async def test_a_list_of_steps_is_shown_whole_and_done_in_order():
    async with desktop() as (_, registry, fake):
        shot = await observe(registry)
        ids = {n: element(shot, n)["id"] for n in ("Name", "Remember me", "Add one")}
        steps = [
            {"action": "set_text", "element_id": ids["Name"], "text": 'Ada\n2. press "x"'},
            {"action": "toggle", "element_id": ids["Remember me"]},
            {"action": "invoke", "element_id": ids["Add one"]},
        ]
        prepared = prepare(registry, "desktop.steps", steps=steps)
        assert prepared.approval_display.details == (
            '1. write into edit "Name": "Ada\\n2. press \\"x\\""',
            '2. switch checkbox "Remember me" to its other state',
            '3. press button "Add one"',
        )
        fake.effect = lambda kind, *_: (
            fake.set_node((42, 5), states=("on",)) if kind == "toggle" else None
        )
        result = (await prepared.execute()).model_dump(mode="json")
        assert (result["done"], result["ran"], result["of"]) == (True, 3, 3)
        assert [p[2] for p in fake.performed] == ["value", "toggle", "invoke"]
        assert [(e["name"], e["state"]) for e in result["now"]["changed"]] == [
            ("Remember me", ["enabled", "on"])
        ]
        # The IDs go on working, so no new reading is needed.
        assert (await run(registry, "desktop.invoke", element_id=ids["Add one"]))["done"]


async def test_every_step_is_checked_before_the_first_one_is_sent():
    async with desktop() as (_, registry, fake):
        shot = await observe(registry)
        steps = [
            {"action": "invoke", "element_id": element(shot, "Add one")["id"]},
            {"action": "toggle", "element_id": element(shot, "Remember me")["id"]},
        ]
        fake.set_node((42, 5), name="Delete everything")
        assert await refused(registry, "desktop.steps", steps=steps) == "desktop_element_moved"
        assert fake.performed == []
        for bad, code in [
            ({"action": "set_text", "element_id": element(shot, "Secret")["id"], "text": "x"},
             "desktop_password_field"),
            ({"action": "invoke", "element_id": element(shot, "Buy now")["id"]},
             "desktop_financial_blocked"),
        ]:  # fmt: skip
            with pytest.raises(ToolError) as error:
                prepare(registry, "desktop.steps", steps=[steps[0], bad])
            assert error.value.code == code and "Step 2" in str(error.value)


@pytest.mark.parametrize(
    "surprise, words",
    [
        (lambda f: f.remove((42, 5)), "Step 2 was not done"),
        (lambda f: f.set_node((42, 5), name="Delete all"), "Step 2 was not done"),
        (lambda f: setattr(f, "block", "locked"), "Step 2 was not done"),
        (
            lambda f: f.windows_list.append(replace(f.windows_list[0], hwnd=77, title="Sure?")),
            "After step 1 a new window opened: Sure?",
        ),
    ],
)
async def test_the_first_surprise_ends_the_list_and_says_what_ran(surprise, words):
    async with desktop() as (_, registry, fake):
        shot = await observe(registry)
        steps = [
            {"action": "invoke", "element_id": element(shot, "Add one")["id"]},
            {"action": "toggle", "element_id": element(shot, "Remember me")["id"]},
        ]
        fake.effect = lambda kind, *_: surprise(fake) if kind == "invoke" else None
        result = await run(registry, "desktop.steps", steps=steps)
        assert (result["done"], result["ran"], result["of"]) == (False, 1, 2)
        assert result["stopped"].startswith(words)
        assert [p[2] for p in fake.performed] == ["invoke"]


async def test_a_later_step_may_have_moved_but_the_first_may_not():
    async with desktop() as (_, registry, fake):
        shot = await observe(registry)
        steps = [
            {"action": "invoke", "element_id": element(shot, "Add one")["id"]},
            {"action": "toggle", "element_id": element(shot, "Remember me")["id"]},
        ]
        fake.effect = lambda kind, *_: fake.move((42, 5), 30) if kind == "invoke" else None
        assert (await run(registry, "desktop.steps", steps=steps))["ran"] == 2
        await observe(registry)
        shot, fake.effect = await observe(registry), None
        steps[0]["element_id"] = element(shot, "Add one")["id"]
        steps[1]["element_id"] = element(shot, "Remember me")["id"]
        fake.move((42, 5), 30)
        assert await refused(registry, "desktop.steps", steps=steps) == "desktop_element_moved"


# Behind the person's back.


async def test_keys_go_to_a_window_behind_only_where_no_password_can_be_hit():
    async with desktop() as (_, registry, fake):
        fake.can_hide = True
        shot = await observe(registry)
        fake.foreground_hwnd = 11
        root, name = shot["elements"][0]["id"], element(shot, "Name")["id"]
        send = "desktop.send_keys"
        assert await refused(registry, send, element_id=name, keys="x") == "desktop_password_field"
        fake.foreground_hwnd = 11
        shot = await observe(registry, window_id="w1")
        root = shot["elements"][0]["id"]
        assert await refused(registry, send, element_id=root, keys="x") == "desktop_password_field"
        fake.remove((42, 4))
        root = (await observe(registry, window_id="w1"))["elements"][0]["id"]
        assert (await run(registry, send, element_id=root, keys="ab"))["done"]
        assert [h for h, _ in fake.hidden_keys] == [10] and fake.key_log == []
        assert fake.foreground_hwnd == 11


async def test_an_app_can_be_opened_out_of_sight_and_the_card_says_so():
    async with desktop() as (_, registry, fake):
        prepared = prepare(registry, "desktop.launch_app", app="Desk test", background=True)
        assert (
            "Where",
            "out of sight, on Zoro's own workspace",
        ) in prepared.approval_display.fields
        await prepared.execute()
        assert fake.launched == [("Desk test", "hidden")]


def test_a_command_for_hyprland_cannot_break_out_of_its_string():
    text = _lua('x" }) hl.dsp.exec_cmd("evil')
    assert text.count('"') == 2 and "\\034" in text


@pytest.mark.parametrize(
    "character, us, expected",
    [
        ("a", True, (False, "a")),
        ("A", False, (True, "a")),
        ("!", True, (True, "1")),
        ("?", True, (True, "slash")),
        ("?", False, None),
        ("1", False, None),
        ("é", True, None),
    ],
)
def test_a_key_is_sent_only_when_it_is_sure_to_type_that_character(character, us, expected):
    assert key_for(character, us) == expected


# Clicks in a picture.


def looking(registry, controller, sees=True, goes_to=lambda: "Anthropic (sonnet)"):
    register_desktop_look(registry, controller, lambda: sees, goes_to)


async def drawn(fake):
    """An app that shows nothing but its window."""
    fake.trees[10] = [node((42, 1), "window", "Zoro desktop test", (100, 100, 700, 500), depth=0)]


async def test_before_the_first_picture_the_card_says_who_receives_it():
    to = ["Anthropic (sonnet)"]
    async with desktop() as (controller, registry, fake):
        looking(registry, controller, goes_to=lambda: to[0])
        first = prepare(registry, "desktop.look")
        assert first.asks and first.approval_display.fields[0] == ("Sent to", "Anthropic (sonnet)")
        assert prepare(registry, "desktop.look").asks  # Asking alone is no yes.
        await first.execute()
        assert not prepare(registry, "desktop.look").asks
        to[0] = "OpenAI (gpt)"  # Another company: asked again.
        assert prepare(registry, "desktop.look").asks
        old = prepare(registry, "desktop.look")
        to[0] = "Google (gemini)"
        with pytest.raises(ToolError):
            await old.execute()


async def test_a_point_is_clicked_only_in_a_zoomed_picture_that_still_looks_the_same():
    async with desktop() as (controller, registry, fake):
        looking(registry, controller)
        await drawn(fake)
        spot = {"x": 150, "y": 90, "what": "the red circle", "sure": True}
        with pytest.raises(ToolError) as error:
            prepare(registry, "desktop.click_at", picture="p1", **spot)
        assert error.value.code == "desktop_no_picture"
        await run(registry, "desktop.look")
        zoomed = await run(registry, "desktop.zoom", x=300, y=200)
        assert zoomed["picture_id"] == "p1"
        prepared = prepare(registry, "desktop.click_at", picture="p1", **spot)
        assert prepared.approval_display.picture.startswith(b"\x89PNG")
        await prepared.execute()
        left, top = 100 + 300 - 160, 100 + 200 - 100
        assert fake.mouse_log == [(10, "left", left + 150, top + 90, (0, 0))]
        # The picture is used up; the next click needs a new look.
        assert await refused(registry, "desktop.click_at", picture="p1", **spot) == (
            "desktop_no_picture"
        )
        await run(registry, "desktop.look")
        await run(registry, "desktop.zoom", x=300, y=200)
        fake.parts = [lambda w, h: bytes(w * h * 3)]
        assert await refused(registry, "desktop.click_at", picture="p2", **spot) == (
            "desktop_picture_changed"
        )
        assert len(fake.mouse_log) == 1


async def test_no_click_in_a_picture_when_the_app_names_its_controls():
    async with desktop() as (controller, registry, fake):
        looking(registry, controller)
        await run(registry, "desktop.look")
        await run(registry, "desktop.zoom", x=60, y=35)
        view = controller._views["p1"]
        x, y = ((p - v) * view.scale for p, v in zip((160, 135), view.rect, strict=False))
        spot = {"picture": "p1", "x": x, "y": y, "what": "a button", "sure": True}
        assert await refused(registry, "desktop.click_at", **spot) == "desktop_has_controls"
        assert fake.mouse_log == []


async def test_a_picture_click_works_on_a_drawing_beside_named_controls():
    """A browser names its toolbar and the page, but not what the page paints (D205)."""
    async with desktop() as (controller, registry, fake):
        drawn = node((42, 9), "canvas", "Map", (300, 250, 500, 400), actions=("text",))
        fake.trees[10] = [*fake.trees[10], drawn]
        looking(registry, controller)
        await run(registry, "desktop.look")
        await run(registry, "desktop.zoom", x=300, y=220)
        view = controller._views["p1"]
        x, y = ((p - v) * view.scale for p, v in zip((400, 320), view.rect, strict=False))
        spot = {"picture": "p1", "x": x, "y": y, "what": "the lamp", "sure": True}
        await run(registry, "desktop.click_at", **spot)
        assert len(fake.mouse_log) == 1


@pytest.mark.parametrize(
    "what, sure, code",
    [
        ("a button", False, "desktop_unclear_point"),
        ("maybe a menu", True, "desktop_unclear_point"),
        ("the Pay now button", True, "desktop_financial_blocked"),
        ("the password field", True, "desktop_password_field"),
        ("PIN code box", True, "desktop_password_field"),
    ],
)
async def test_an_unsure_or_forbidden_point_is_refused_before_any_card(what, sure, code):
    async with desktop() as (controller, registry, fake):
        looking(registry, controller)
        await drawn(fake)
        await run(registry, "desktop.look")
        await run(registry, "desktop.zoom", x=300, y=200)
        with pytest.raises(ToolError) as error:
            prepare(registry, "desktop.click_at", picture="p1", x=9, y=9, what=what, sure=sure)
        assert error.value.code == code


async def test_an_empty_spot_is_not_clicked():
    async with desktop() as (controller, registry, fake):
        looking(registry, controller)
        await drawn(fake)
        await run(registry, "desktop.look")
        fake.parts = [lambda w, h: bytes([200]) * (w * h * 3)]
        await run(registry, "desktop.zoom", x=300, y=200)
        spot = {"picture": "p1", "x": 150, "y": 90, "what": "a circle", "sure": True}
        assert await refused(registry, "desktop.click_at", **spot) == "desktop_unclear_point"


def test_pixels_are_read_cut_and_written():
    raw = b"P6\n4 2\n255\n" + bytes(range(24))
    width, height, pixels = pictures.read(raw)
    assert (width, height, pixels) == (4, 2, bytes(range(24)))
    assert pictures.cut(4, pixels, (1, 0, 3, 2)) == bytes(
        [3, 4, 5, 6, 7, 8, 15, 16, 17, 18, 19, 20]
    )
    import io

    import av

    with av.open(io.BytesIO(pictures.png(4, 2, pixels))) as picture:
        back = next(picture.decode(video=0)).to_ndarray(format="rgb24")
    assert back.tobytes() == pixels
    for broken in (b"P6\n9 9\n255\n" + bytes(9), b"P5\n1 1\n255\nx", b""):
        with pytest.raises(Exception, match="picture"):
            pictures.read(broken)


# The virtual pointer itself, with a fake connection.


class Wire:
    def __init__(self):
        self.sent, self.at = [], [0, 0]
        self.versions = {wayland._POINTERS: 2}
        self._ids = 10

    def bind(self, *_):
        return 5

    def new_id(self):
        self._ids += 1
        return self._ids

    def send(self, *messages):
        for message in messages:
            opcode = int.from_bytes(message[4:6], "little")
            words = [
                int.from_bytes(message[i : i + 4], "little") for i in range(8, len(message), 4)
            ]
            self.sent.append((opcode, words))
            if opcode == 1 and len(words) == 5:
                self.at = words[1:3]

    def roundtrip(self):
        pass

    def close(self):
        self.sent.append("closed")


@pytest.fixture
def wire(monkeypatch):
    made = Wire()
    monkeypatch.setattr(wayland, "_Client", lambda: made)
    monkeypatch.setattr(wayland.time, "sleep", lambda _: None)
    return made


def buttons(wire):
    return [words[1:] for op, words in (s for s in wire.sent if s != "closed") if op == 2]


LAYOUT = (0, 0, 1000, 800)


def test_a_drag_goes_in_small_steps_and_always_lets_go(wire):
    mouse = wayland.Mouse(LAYOUT, lambda: tuple(wire.at))
    wayland.drag(mouse, (10, 10), (210, 110), lambda: True)
    assert buttons(wire) == [[0x110, 1], [0x110, 0]] and wire.at == [210, 110]
    moves = [words[1:3] for op, words in (s for s in wire.sent if s != "closed") if op == 1]
    assert max(abs(b[0] - a[0]) for a, b in zip(moves[3:], moves[4:], strict=False)) <= 10


def test_a_drag_that_the_person_interrupts_lets_go_where_it_began(wire):
    looked = [0]

    def at():
        looked[0] += 1
        return (500, 500) if looked[0] > 6 else tuple(wire.at)

    from zoro.desktop.backend import DesktopError

    with pytest.raises(DesktopError, match="mouse was moved"):
        wayland.drag(wayland.Mouse(LAYOUT, at), (10, 10), (210, 110), lambda: True)
    assert buttons(wire) == [[0x110, 1], [0x110, 0]] and wire.at == [10, 10]


@pytest.mark.parametrize("act", ["click", "scroll", "drag"])
def test_what_came_in_front_at_the_last_moment_gets_nothing(wire, act):
    from zoro.desktop.backend import DesktopError

    mouse = wayland.Mouse(LAYOUT, lambda: tuple(wire.at))
    with pytest.raises(DesktopError, match="in front"):
        if act == "click":
            wayland.click(mouse, 10, 10, lambda: False, "right")
        elif act == "scroll":
            wayland.scroll(mouse, 10, 10, lambda: False, 0, 3)
        else:
            wayland.drag(mouse, (10, 10), (20, 20), lambda: False)
    assert buttons(wire) == [] and not any(s[0] == 7 for s in wire.sent)


def test_the_pointer_stays_and_only_the_first_click_waits_for_the_app(wire, monkeypatch):
    slept = []
    monkeypatch.setattr(wayland.time, "sleep", slept.append)
    mouse = wayland.Mouse(LAYOUT, lambda: tuple(wire.at))
    wayland.click(mouse, 10, 10, lambda: True)
    first = list(slept)
    wayland.click(mouse, 40, 40, lambda: True)
    assert first == [wayland._SETTLE_S] and slept == first and "closed" not in wire.sent
    # Hyprland loses a click at a place that the app has not heard of: one aside, then back.
    moves = [words[1:3] for op, words in wire.sent if op == 1]
    assert moves == [[10, 10], [9, 10], [10, 10], [40, 40], [39, 40], [40, 40]]


def test_a_shortcut_holds_its_modifiers_only_for_its_key(wire):
    keyboard = wayland.Keyboard.__new__(wayland.Keyboard)
    keyboard._client, keyboard._keyboard, keyboard._map, keyboard._new = wire, 9, b"", False
    keyboard._client.send_file = lambda message, content: None
    keyboard.type(["CTRL+SHIFT+s", "U0041", "U0061"], lambda: True)
    keys = [tuple(w[1:]) if op == 1 else ("mask", w[0]) for op, w in wire.sent]
    ctrl, shift, s, a = 29, 42, 31, 30
    assert keys == [
        ("mask", 0), (ctrl, 1), (shift, 1), ("mask", 5), (s, 1), (s, 0), (shift, 0), (ctrl, 0),
        ("mask", 0), (shift, 1), ("mask", 1), (a, 1), (a, 0), (shift, 0), ("mask", 0),
        (a, 1), (a, 0),
    ]  # fmt: skip


def test_every_common_character_has_one_key():
    for character in "abcXYZ0189 .,;:-_/\\\"'!?()[]{}@#$%^&*+=~`|<>\n\t":
        assert wayland.symbol(character) in wayland._CODES, character


def test_the_card_text_survives_the_view():
    """The steps are data: quotes and line breaks in them cannot forge another step."""
    from zoro.tools.base import whole

    line = f"1. write into x: {json.dumps('a' + chr(10) + '2. press y')}"
    assert whole(line) == (line,)


# "Show me how to ...".


@pytest.mark.parametrize(
    "goal, only",
    [
        ("Show me how to turn on dark mode", True),
        ("hey Zoro, can you please show me where the export button is?", True),
        ("Teach me how to archive a mail", True),
        ("Show me the last entry of the log", False),
        ("Turn on dark mode and show me the result", False),
        ("Press the button that says show me how", False),
    ],
)
def test_who_wants_to_be_shown_does_the_step_alone(goal, only):
    assert only_showing(goal) is only


async def marked(marks):
    for _ in range(300):
        if marks.open:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("no mark")


async def test_a_field_counts_as_done_when_the_person_leaves_it():
    marks = FakeHighlighter()
    async with desktop(highlighter=marks, show_s=5) as (_, registry, fake):
        name = element(await observe(registry), "Name")["id"]
        showing = asyncio.create_task(run(registry, "desktop.show", element_id=name))
        await marked(marks)
        fake.set_node((42, 3), focused=True)
        await asyncio.sleep(0.6)
        assert not showing.done()
        fake.set_node((42, 3), focused=False)
        assert (await showing)["person_acted"]


async def test_a_mark_stays_until_the_person_did_the_step_and_zoro_touches_nothing():
    marks = FakeHighlighter()
    async with desktop(highlighter=marks, show_s=5) as (_, registry, fake):
        add = element(await observe(registry), "Add one")
        showing = asyncio.create_task(run(registry, "desktop.show", element_id=add["id"]))
        await marked(marks)
        assert marks.shown == [tuple(add["rect"])]
        fake.set_node((42, 3), focused=True)  # Only the focus came somewhere.
        await asyncio.sleep(0.6)
        assert not showing.done()
        fake.set_node((42, 5), states=("on",))
        result = await showing
        assert result["person_acted"] and [e["name"] for e in result["now"]["changed"]]
        assert marks.open == [] and fake.performed == fake.clicks == fake.mouse_log == []


async def test_a_mark_goes_away_when_nobody_acts_or_the_task_is_stopped():
    marks = FakeHighlighter()
    async with desktop(highlighter=marks, show_s=0.3) as (_, registry, fake):
        add = element(await observe(registry), "Add one")["id"]
        result = await run(registry, "desktop.show", element_id=add)
        assert result["person_acted"] is False and marks.open == []
        assert (await run(registry, "desktop.invoke", element_id=add))["done"]  # The ID lives on.
    async with desktop(highlighter=marks, show_s=30) as (_, registry, fake):
        shot = await observe(registry)
        showing = asyncio.create_task(
            run(registry, "desktop.show", element_id=element(shot, "Add one")["id"])
        )
        await marked(marks)
        showing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await showing
        assert marks.open == []
        buy = element(shot, "Buy now")["id"]
        assert await refused(registry, "desktop.show", element_id=buy) == (
            "desktop_financial_blocked"
        )


async def test_in_a_show_me_task_the_runtime_refuses_to_act_itself():
    async with desktop() as (_, registry, fake):
        model = Script(
            [
                lambda o: tool("desktop.observe"),
                lambda o: tool("desktop.invoke", element_id=latest_id(o, "Add one")),
                lambda o: {"kind": "finish", "result": "ok", "evidence_call_ids": []},
            ]
        )
        asked = []

        async def approve(pending):
            asked.append(pending)

        state = AgentState(goal="Show me how to add one in the test app")
        state = await AgentRuntime(model, registry, approval=approve).run(state)
        assert fake.performed == asked == []
        assert state.observations[-1].error.code == "only_showing"


# What the review of alpha.5 found (D201).


def shop(*more):
    return [node((42, 1), "window", "Shop", (100, 100, 700, 500), depth=0), *more]


NEXT = node((42, 2), "button", "Next picture", (120, 120, 220, 150), actions=("invoke",))


async def test_keys_never_land_on_another_control_than_the_one_on_the_card():
    async with desktop() as (_, registry, fake):
        fake.can_hide = True
        buy = node((42, 10), "button", "Buy now", (120, 420, 220, 450), focused=True)
        other = node((42, 11), "button", "Delete all", (120, 320, 220, 350), focused=True)
        for focus, code in ((buy, "financial_blocked"), (other, "focus_refused")):
            fake.trees[10] = shop(NEXT, focus)
            fake.foreground_hwnd = 10
            shot = await observe(registry)
            fake.foreground_hwnd = 11
            button = element(shot, "Next picture")["id"]
            got = await refused(registry, "desktop.send_keys", element_id=button, keys="{ENTER}")
            assert got == f"desktop_{code}"
        assert fake.hidden_keys == []


@pytest.mark.parametrize("front", [10, 11])
async def test_a_password_field_that_was_too_deep_to_list_gets_no_keys(front):
    async with desktop() as (_, registry, fake):
        fake.can_hide = True
        deep = node((42, 9), "edit", "Password", (120, 420, 220, 450), depth=15, password=True)
        fake.trees[10] = shop(replace(deep, focused=True))
        root = (await observe(registry))["elements"][0]["id"]
        fake.foreground_hwnd = front
        got = await refused(registry, "desktop.send_keys", element_id=root, keys="x{ENTER}")
        assert got == "desktop_password_field" and fake.hidden_keys == []


async def test_nothing_is_typed_or_pressed_after_a_tab_beside_a_password_or_a_payment():
    async with desktop() as (_, registry, fake):
        name = element(await observe(registry), "Name")["id"]
        send = "desktop.send_keys"
        got = await refused(registry, send, element_id=name, keys="ada{TAB}secret")
        assert got == "desktop_password_field"
        fake.remove((42, 4))
        name = element(await observe(registry), "Name")["id"]
        got = await refused(registry, send, element_id=name, keys="ada{TAB}{TAB}{ENTER}")
        assert got == "desktop_financial_blocked"
        name = element(await observe(registry), "Name")["id"]
        assert (await run(registry, send, element_id=name, keys="ada{TAB}"))["done"]


def rows(fake, *names):
    fake.trees[10] = shop()
    for i, name in enumerate(names):
        top = 120 + 40 * i
        fake.trees[10] += [
            node((42, 10 + i), "text", name, (120, top, 300, top + 30), depth=2),
            node((42, 20 + i), "button", "Delete", (320, top, 400, top + 30), actions=("invoke",)),
        ]


async def test_the_same_button_beside_other_words_is_another_button():
    left = ["Spam 1", "Spam 2", "Tax papers"]
    async with desktop() as (_, registry, fake):
        rows(fake, *left[:2])
        gone = []

        def effect(_, rid):
            gone.append(left.pop(rid[1] - 20))
            rows(fake, *left[:2])

        fake.effect = effect
        shot = await observe(registry)
        ids = [e["id"] for e in shot["elements"] if e["name"] == "Delete"]
        steps = [{"action": "invoke", "element_id": i} for i in ids]
        prepared = prepare(registry, "desktop.steps", steps=steps)
        assert prepared.approval_display.details == (
            '1. press button "Delete" beside "Spam 1"',
            '2. press button "Delete" beside "Spam 2"',
        )
        result = await prepared.execute()
        assert gone == ["Spam 1"] and not result.done and "Step 2 was not done" in result.stopped


@pytest.mark.parametrize(
    "name, more",
    [
        ("desktop.invoke", {}),
        ("desktop.mouse", {"action": "right_click"}),
        ("desktop.mouse", {"action": "double_click"}),
        ("desktop.send_keys", {"keys": "{ENTER}"}),
        ("desktop.mouse", {"action": "scroll", "direction": "down", "amount": 3}),
    ],
)
async def test_one_step_on_a_button_that_exists_twice_has_a_card_with_its_row(name, more):
    async with desktop() as (_, registry, fake):
        rows(fake, "Spam 1", "Spam 2")
        shot = await observe(registry)
        ids = [e["id"] for e in shot["elements"] if e["name"] == "Delete"]
        fields = dict(prepare(registry, name, element_id=ids[1], **more).approval_display.fields)
        assert fields["Role"] == 'button beside "Spam 2"' and fields["Name"] == "Delete"


async def test_a_card_has_room_for_long_texts_in_any_script():
    async with desktop() as (_, registry, fake):
        long = "\U0001f600" * 200
        fake.trees[10] = shop(
            *[node((42, 30 + i), "text", long, (110 + i, 120, 200 + i, 150)) for i in range(4)],
            node((42, 6), "button", "Delete", (250, 120, 280, 150), actions=("invoke",)),
            node((42, 7), "button", "Delete", (250, 160, 280, 190), actions=("invoke",)),
        )
        reachable(fake)
        shot = await observe(registry)
        ids = [e["id"] for e in shot["elements"] if e["name"] == "Delete"]
        for more in ({"action": "right_click"}, {"action": "drag", "to_element_id": ids[1]}):
            card = prepare(registry, "desktop.mouse", element_id=ids[0], **more).approval_display
            assert " beside " in dict(card.fields)["Role"]


async def test_a_name_with_quotes_cannot_pretend_to_be_in_another_row():
    async with desktop() as (_, registry, fake):
        fake.trees[10] = shop(
            node((42, 5), "text", "Tax papers", (120, 120, 200, 150)),
            node(
                (42, 6), "button", 'Delete" beside "Spam', (250, 120, 280, 150), actions=("invoke",)
            ),
            node(
                (42, 7), "button", 'Delete" beside "Spam', (250, 160, 280, 190), actions=("invoke",)
            ),
        )
        shot = await observe(registry)
        ids = [e["id"] for e in shot["elements"] if e["role"] == "button"]
        steps = [{"action": "invoke", "element_id": i} for i in ids]
        lines = prepare(registry, "desktop.steps", steps=steps).approval_display.details
        assert lines[0] == '1. press button "Delete\\" beside \\"Spam" beside "Tax papers"'


async def test_the_same_button_may_be_pressed_again_while_its_row_begins_the_same():
    async with desktop() as (_, registry, fake):
        count = [2]

        def draw():
            fake.trees[10] = shop(
                node((42, 5), "text", "Guests", (120, 120, 200, 150)),
                node((42, 6), "text", str(count[0]), (210, 120, 240, 150)),
                node((42, 7), "button", "+", (250, 120, 280, 150), actions=("invoke",)),
            )

        def effect(*_):
            count[0] += 1
            draw()

        draw()
        fake.effect = effect
        plus = element(await observe(registry), "+")["id"]
        steps = [{"action": "invoke", "element_id": plus}] * 3
        assert (await run(registry, "desktop.steps", steps=steps))["done"] and count == [5]


async def test_a_switch_that_somebody_else_switched_is_left_alone():
    async with desktop() as (_, registry, fake):
        fake.set_node((42, 5), states=("off",))
        shot = await observe(registry)
        switch = element(shot, "Remember me")["id"]
        prepared = prepare(registry, "desktop.toggle", element_id=switch)
        assert ("Action", "switch from off to on") in prepared.approval_display.fields
        fake.set_node((42, 5), states=("on",))
        with pytest.raises(ToolError):
            await prepared.execute()
        assert fake.performed == []


class Screen:
    def __init__(self, windows, layers=()):
        self._windows, self._layers = windows, list(layers)

    def windows(self):
        return self._windows

    def overlays(self):
        return self._layers


@pytest.mark.parametrize("above", ["window", "layer"])
def test_an_enlarged_part_never_shows_another_app(monkeypatch, above):
    from zoro.desktop import atspi
    from zoro.desktop.compositor import Window

    app = Window(1, "Drawing", 5, (0, 0, 1000, 800), True, False, True, "draw")
    vault = Window(2, "Vault", 6, (150, 100, 900, 700), False, True, True, "vault")
    backend, taken = object.__new__(atspi.AtspiBackend), []
    backend._compositor = (
        Screen([app, vault]) if above == "window" else Screen([app], [(150, 100, 900, 200)])
    )
    monkeypatch.setattr(atspi.shutil, "which", lambda _: "/usr/bin/grim")
    backend._grim = lambda *a: taken.append(a)
    with pytest.raises(DesktopError):
        backend.part(1, (140, 90, 460, 290))  # Only its first corner is free.
    assert taken == []


async def test_a_list_that_did_nothing_is_not_in_the_receipt_as_done():
    from zoro.policy.approvals import ApprovalDecision
    from zoro.task.receipt import make

    async with desktop() as (_, registry, fake):

        def perform(*_):
            raise DesktopError("desktop_action_failed", "The app refused the action")

        fake.perform = perform

        def steps(seen):
            ids = [latest_id(seen, name) for name in ("Add one", "Remember me")]
            return tool(
                "desktop.steps",
                steps=[
                    {"action": "invoke", "element_id": ids[0]},
                    {"action": "toggle", "element_id": ids[1]},
                ],
            )

        async def yes(pending):
            return ApprovalDecision(call_id=pending.call.id, approved=True)

        model = Script(
            [lambda _: tool("desktop.observe"), steps, lambda _: {"kind": "fail", "reason": "x"}]
        )  # noqa: E501
        state = AgentState(goal="press add one in the app window")
        await AgentRuntime(model, registry, approval=yes).run(state)
        receipt = make(state, lambda name: name == "desktop.observe")
        assert receipt.done == () and "may have happened" in receipt.not_checked[0]
        assert "may or may not" in state.observations[-1].error.message


async def test_a_stop_ends_a_long_scroll_and_so_does_a_locked_screen():
    async with desktop() as (_, registry, fake):
        reachable(fake)
        rounds, real = [0], fake.mouse

        def mouse(*what):
            real(*what)
            rounds[0] += 1
            fake.set_node((42, 8), name=f"row {rounds[0]}")

        fake.mouse = mouse
        there = {"action": "scroll", "to_end": True}
        for how in ("stop", "lock"):
            items = element(await observe(registry), "Colour")["id"]
            rounds[0] = 0
            scroll = asyncio.create_task(run(registry, "desktop.mouse", element_id=items, **there))
            async with asyncio.timeout(5):
                while not rounds[0]:  # noqa: ASYNC110
                    await asyncio.sleep(0.005)
            if how == "stop":
                scroll.cancel()
            else:
                fake.block = "locked"
            with pytest.raises((asyncio.CancelledError, ToolError)):
                await scroll
            at = rounds[0]
            await asyncio.sleep(0.3)
            assert rounds[0] <= at + 1 and at < 20


async def test_everything_the_card_showed_is_compared_before_the_click():
    async with desktop() as (controller, registry, fake):
        looking(registry, controller)
        await drawn(fake)

        def other(wide, high):
            """The same spot, and another question around it."""
            dots = bytearray(_dots(wide, high))
            for y in range(45, 136):
                for x in range(70, 231):
                    if abs(x - 150) > 24 or abs(y - 90) > 14:
                        i = (y * wide + x) * 3
                        dots[i : i + 3] = bytes(255 - v for v in dots[i : i + 3])
            return bytes(dots)

        fake.parts = [_dots, other]
        await run(registry, "desktop.look")
        await run(registry, "desktop.zoom", x=300, y=200)
        point = {"picture": "p1", "x": 150, "y": 90, "what": "OK button", "sure": True}
        assert await refused(registry, "desktop.click_at", **point) == "desktop_picture_changed"
        assert fake.mouse_log == []


@pytest.mark.parametrize(
    "goal, only",
    [
        ("Can you just show me how to turn on dark mode", True),
        ("I want you to show me how to turn on dark mode", True),
        ("Show me in the settings app how to turn on dark mode", True),
        ("Show me step by step how to turn on dark mode", True),
        ("Show me the way to turn on dark mode", True),
        ("Show me what to click to export", True),
        ("Teach me to archive a mail", True),
        ("Don't do it, just show me how", True),
        ("Show me how many photos are there and move them into Pictures", False),
        ("Show me which files are the largest and delete them", False),
        ("Don't show me how to do it, just do it", False),
        ('Open the file "show me how to cook.txt"', False),
        ("Sort my downloads and show me what is new", False),
    ],
)
def test_the_wish_to_be_shown_is_heard_in_other_words_too(goal, only):
    assert only_showing(goal) is only


def test_in_that_mode_every_change_is_the_persons_step():
    from zoro.agent.showing import acts
    from zoro.policy.risk import ActionRisk

    for name in ("browser.click", "workspace.create", "desktop.invoke", "execution.shell"):
        assert acts(name, ActionRisk.EXTERNAL_WRITE)
    assert not acts("browser.navigate", ActionRisk.READ)
    assert not acts("desktop.focus_window", ActionRisk.LOCAL_WRITE)


@pytest.mark.parametrize(
    "process, app",
    [
        ("proton pass", "Proton Pass"),
        ("bitwarden-app", ""),
        ("electron", "com.bitwarden.desktop"),
        ("buttercup-desktop", ""),
        ("ente_auth", "io.ente.auth"),
        ("keepass2", "KeePass2"),
    ],
)
def test_password_apps_are_known_in_other_spellings(process, app):
    assert guard.is_password_manager(process, app)


@pytest.mark.parametrize("name", ["lxqt-policykit-agent", "polkit-gnome-authentication-agent-1"])
def test_more_password_prompts_are_known(name):
    assert guard.asks_for_password(name) and guard.layer_problem([name]) == "prompt"
