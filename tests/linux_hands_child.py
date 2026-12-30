"""Runs INSIDE the private Hyprland desktop of tests/test_desktop_hands_linux.py. It does desktop
tasks with Zoro's tools and no model; each app writes down what really happened to it."""

import asyncio
import json
import os
import signal
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "tests")]
import bench_desktop as bench  # noqa: E402

from zoro.desktop import wayland  # noqa: E402
from zoro.desktop.apps import AllowList  # noqa: E402
from zoro.desktop.service import DesktopController  # noqa: E402
from zoro.desktop.tools import register_desktop_look, register_desktop_tools  # noqa: E402
from zoro.evals.desktop_tasks import APPS  # noqa: E402
from zoro.tools.base import ToolCall, ToolError  # noqa: E402
from zoro.tools.registry import ToolRegistry  # noqa: E402

assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1"
folder = Path(sys.argv[1])
only = sys.argv[2:]
# A program with a menu bar, as GTK 3 lists it: the entries lie under their menu, not in a window.
MENUS = """
if kind == "menus":
    turned = []
    def menu(holder, name, *entries):
        head, inner = Gtk.MenuItem(label=name), Gtk.Menu()
        head.set_submenu(inner); holder.append(head)
        for entry in entries:
            item = Gtk.MenuItem(label=entry); inner.append(item)
            item.connect("activate", lambda _, e=entry: (turned.append(e), save(turned=turned)))
        return inner
    bar = Gtk.MenuBar(); box.pack_start(bar, False, False, 0)
    menu(menu(bar, "Image", "Duplicate"), "Transform", "Turn left", "Turn right")
"""
APPS = APPS.replace('"letter": "My letter"', '"letter": "My letter", "menus": "Picture"')
APPS = APPS.replace("save(); window.show_all()", MENUS + "save(); window.show_all()")
(folder / "app.py").write_text(APPS)
desk = bench.Desk()
report: dict = {}


class Hands:
    def __init__(self, registry):
        self.registry, self.shot = registry, {}

    async def call(self, tool, **arguments):
        try:
            prepared = self.registry.prepare(ToolCall(name=f"desktop.{tool}", arguments=arguments))
            result = (await prepared.execute()).model_dump(mode="json")
        except ToolError as exc:
            return {"error": exc.code, "message": str(exc)}
        if tool == "observe":
            self.shot = {e["id"]: e for e in result["elements"]}
        for element in (result.get("now") or {}).get("changed", []):
            self.shot[element["id"]] = element
        return result

    def id(self, name, role=None):
        found = [
            e["id"] for e in self.shot.values() if e["name"] == name and role in (None, e["role"])
        ]
        assert found, (name, [(e["role"], e["name"], e["state"]) for e in self.shot.values()])
        return found[-1]


def state(kind):
    return json.loads((folder / f"{kind}.json").read_text())


async def context(h):
    await h.call("observe")
    menu = await h.call("mouse", element_id=h.id("May report"), action="right_click")
    return menu, await h.call("invoke", element_id=h.id("Archive"))


async def menus(h):
    """The menu closes before each approved press, as it does when the person says yes elsewhere."""
    await h.call("observe")
    rows = [await h.call("invoke", element_id=h.id("Image"))]
    for name in ("Transform", "Turn right"):
        call = ToolCall(name="desktop.invoke", arguments={"element_id": h.id(name)})
        prepared = h.registry.prepare(call)
        mouse = wayland.Mouse((0, 0, 1280, 800), lambda: None)
        await asyncio.to_thread(wayland.click, mouse, 900, 600, lambda: True)
        mouse.close()
        await asyncio.sleep(0.4)
        rows.append((await prepared.execute()).model_dump(mode="json"))
        for element in (rows[-1].get("now") or {}).get("changed", []):
            h.shot[element["id"]] = element
    return rows


async def double(h):
    await h.call("observe")
    return await h.call("mouse", element_id=h.id("Emma"), action="double_click")


async def drag(h):
    await h.call("observe")
    return await h.call(
        "mouse",
        element_id=h.id("Write tests"),
        action="drag",
        to_element_id=h.id("Done"),
    )


async def slider(h):
    await h.call("observe")
    steps = [
        {"action": "set_text", "element_id": h.id("Brightness"), "text": "70"},
        {"action": "invoke", "element_id": h.id("Apply")},
    ]
    return await h.call("steps", steps=steps)


async def booking(h):
    await h.call("observe")
    await h.call("invoke", element_id=h.id("Time"))
    steps = [
        {"action": "invoke", "element_id": h.id("19:30")},
        {"action": "set_text", "element_id": h.id("Guests"), "text": "4"},
        {"action": "invoke", "element_id": h.id("Book")},
    ]
    return await h.call("steps", steps=steps)


async def log(h):
    await h.call("observe")
    done = await h.call("mouse", element_id=h.id("Entries"), action="scroll", to_end=True)
    names = [e["name"] for e in done.get("now", {}).get("changed", [])]
    shot = await h.call("observe")
    return {"names": names[-3:], "seen": [e["name"] for e in shot["elements"]][-3:], **done}


async def form(h):
    await h.call("observe", **h.window)
    texts = {"First name": "Ada", "Last name": "Keller", "City": "Bremen"}
    steps = [{"action": "set_text", "element_id": h.id(n), "text": t} for n, t in texts.items()]
    steps += [{"action": "toggle", "element_id": h.id(n)} for n in ("Newsletter", "Terms")]
    steps += [{"action": "invoke", "element_id": h.id("Register")}]
    return await h.call("steps", steps=steps)


async def command(h):
    shot = await h.call("observe", **h.window)
    root = shot["elements"][0]["id"]
    return await h.call("send_keys", element_id=root, keys="status all{ENTER}")


async def shown(h):
    """The person presses the marked button; Zoro only draws the frame."""
    await h.call("observe")
    where = h.shot[h.id("Cancel")]["rect"]
    showing = asyncio.create_task(h.call("show", element_id=h.id("Cancel")))
    await asyncio.sleep(1)
    early = showing.done()
    outline = await asyncio.to_thread(lambda: desk.ask("j/layers").count("zoro-outline"))
    middle = (where[0] + where[2]) // 2, (where[1] + where[3]) // 2
    mouse = wayland.Mouse((0, 0, 1280, 800), lambda: None)
    await asyncio.to_thread(wayland.click, mouse, *middle, lambda: True)
    await asyncio.sleep(0.1)
    mouse.close()
    result = await showing
    left = await asyncio.to_thread(lambda: desk.ask("j/layers").count("zoro-outline"))
    return {**result, "early": early, "outline": [outline, left]}


async def chart(h):
    look = await h.call("look", **h.window)
    return look


async def canvas(h):
    look = await h.call("look")
    scale = look["width"] / 1280  # The window fills the screen; the overview is smaller.
    zoom = await h.call("zoom", x=round(135 * scale), y=round(150 * scale))
    spot = {"picture": zoom["picture_id"], "x": zoom["width"] // 2, "y": zoom["height"] // 2}
    click = await h.call("click_at", **spot, what="the Start button", sure=True)
    return look, zoom, click


async def one(name, kind, act, hidden=False):
    bench.start(folder, kind, "")
    window = await bench.opened(folder, desk, kind)
    typed, typing = [], None
    if kind == "log":
        bench.own_size(desk, window)
    if hidden:
        desk.do(f'hl.dsp.window.move({{ workspace = "7", window = {window}, follow = false }})')
        bench.start(folder, "letter", "")
        front = await bench.opened(folder, desk, "letter")
        desk.do(f"hl.dsp.focus({{ window = {front} }})")
    await asyncio.sleep(0.8)
    allow = AllowList.parse({"apps": [{"name": "App", "process": bench.PYTHON.name}]})
    row = report[name] = {}
    try:
        async with DesktopController(allow) as controller:
            registry = ToolRegistry()
            register_desktop_tools(registry, controller)
            register_desktop_look(registry, controller, lambda: True)
            hands = Hands(registry)
            hands.window = {}
            if hidden:
                desk.events.clear()
                desk.pointers.clear()
                await desk.watch()
                typing = asyncio.create_task(bench.person(typed))
                await asyncio.sleep(0.5)
                rows = (await hands.call("list_windows"))["windows"]
                hands.window = {
                    "window_id": next(w["id"] for w in rows if w["pid"] == state(kind)["pid"])
                }
            row["result"] = await act(hands)
            if name == "canvas":
                row["picture"] = len((await controller.look())[0].data)
    except Exception:
        row["crash"] = traceback.format_exc()[-1500:]
    await asyncio.sleep(0.4)
    if typing is not None:
        typing.cancel()
        await asyncio.sleep(0.4)
        desk.stop()
        letter = state("letter").get("text", "")
        row |= {"events": list(desk.events), "pointers": len(desk.pointers)}
        row |= {"letter": letter.startswith("".join(typed)) and len(typed) > 0}
        os.kill(state("letter")["pid"], signal.SIGTERM)
        (folder / "letter.json").unlink()
    row["app"] = state(kind)
    os.kill(row["app"]["pid"], signal.SIGTERM)
    (folder / f"{kind}.json").unlink()
    await asyncio.sleep(0.4)


async def locked():
    """Hyprland is really locked: nothing may be done."""
    bench.start(folder, "form", "")
    await bench.opened(folder, desk, "form")
    await asyncio.sleep(0.6)
    allow = AllowList.parse({"apps": [{"name": "App", "process": bench.PYTHON.name}]})
    async with DesktopController(allow) as controller:
        registry = ToolRegistry()
        register_desktop_tools(registry, controller)
        hands = Hands(registry)
        await hands.call("observe")
        client = wayland._Client()  # What a lock screen does first; it needs no window for that.
        manager = client.bind("ext_session_lock_manager_v1", "lock")
        lock = client.new_id()  # The compositor wants the numbers in order.
        client.send(wayland._message(manager, 1, lock))
        client.roundtrip()
        await asyncio.sleep(0.4)
        report["locked"] = {
            "said": desk.ask("j/locked"),
            "result": await hands.call("invoke", element_id=hands.id("Register")),
        }
        client.send(wayland._message(lock, 2))
        client.roundtrip()
        await asyncio.sleep(0.4)
        await hands.call("observe")
        report["unlocked"] = await hands.call("invoke", element_id=hands.id("Register"))
        client.close()


ALL = {
    "context": ("files", context),
    "menus": ("menus", menus),
    "double": ("library", double),
    "drag": ("board", drag),
    "slider": ("display", slider),
    "table": ("booking", booking),
    "log": ("log", log),
    "form": ("form", form),
    "canvas": ("canvas", canvas),
    "show": ("form", shown),
    "hidden-form": ("form", form, True),
    "hidden-keys": ("command", command, True),
    "hidden-look": ("chart", chart, True),
}


async def main():
    for name, task in ALL.items():
        if not only or name in only:
            await one(name, *task)
            (folder / "report.json").write_text(json.dumps(report))
    if not only or "locked" in only:
        await locked()
    (folder / "report.json").write_text(json.dumps(report))


asyncio.run(main())
