"""Runs INSIDE the private desktop that tests/test_desktop_linux.py starts. Never run it by hand
on a real session: it refuses unless the runner's marker is present."""

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from zoro.desktop.apps import AllowList
from zoro.desktop.service import DesktopController
from zoro.desktop.tools import register_desktop_look, register_desktop_tools
from zoro.notify import Notice, notify
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.clipboard import register_clipboard_tools
from zoro.tools.registry import ToolRegistry

assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1"
folder = Path(sys.argv[1])
APP = str(Path(__file__).with_name("linux_desktop_app.py"))
PROCESS = Path(os.path.realpath(sys.executable)).name
report: dict = {"folder": str(folder)}


def start(name, title):
    out = folder / f"{name}.json"
    subprocess.run(["setsid", "--fork", sys.executable, APP, str(out), title], check=True)
    wait(out.exists)
    return out


def wait(check, seconds=8.0):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise TimeoutError
        time.sleep(0.05)


def state(out):
    return json.loads(out.read_text(encoding="utf-8"))


async def call(registry, name, **arguments):
    try:
        prepared = registry.prepare(ToolCall(name=name, arguments=arguments))
        return (await prepared.execute()).model_dump(mode="json")
    except ToolError as exc:
        return {"error": exc.code, "message": str(exc)}


async def element(registry, name, window=None):
    shot = await call(registry, "desktop.observe", **({"window_id": window} if window else {}))
    assert "elements" in shot, (name, shot)
    return next(e for e in shot["elements"] if e["name"] == name)


async def main():
    out = start("form", "Zoro throwaway")
    await asyncio.sleep(1.0)
    allow = AllowList.parse({"apps": [{"name": "Form", "process": PROCESS}]})
    async with DesktopController(allow) as controller:
        registry = ToolRegistry()
        register_desktop_tools(registry, controller)
        register_desktop_look(registry, controller, lambda: True)
        report["look"] = await call(registry, "desktop.look")
        report["picture"] = len((await controller.look())[0].data)
        report["windows"] = await call(registry, "desktop.list_windows")
        report["snapshot"] = await call(registry, "desktop.observe")
        report["invoke"] = await call(
            registry, "desktop.invoke", element_id=(await element(registry, "Add one"))["id"]
        )
        report["set_text"] = await call(
            registry,
            "desktop.set_text",
            element_id=(await element(registry, "Name"))["id"],
            text="Ada",
        )
        report["toggle"] = await call(
            registry, "desktop.toggle", element_id=(await element(registry, "Remember me"))["id"]
        )
        report["keys"] = await call(
            registry,
            "desktop.send_keys",
            element_id=(await element(registry, "Name"))["id"],
            keys="{END} Łovelace{{}}",
        )
        # Tab from Name lands in Secret: such keys are refused before the first one is sent.
        report["into_password"] = await call(
            registry,
            "desktop.send_keys",
            element_id=(await element(registry, "Name"))["id"],
            keys="{TAB}hunter2",
        )
        report["click"] = await call(
            registry, "desktop.invoke", element_id=(await element(registry, "Drawn"))["id"]
        )
        report["right_click"] = await call(
            registry,
            "desktop.mouse",
            element_id=(await element(registry, "Drawn"))["id"],
            action="right_click",
        )
        report["password"] = await call(
            registry,
            "desktop.set_text",
            element_id=(await element(registry, "Secret"))["id"],
            text="nope",
        )
        report["buy"] = await call(
            registry, "desktop.invoke", element_id=(await element(registry, "Buy now"))["id"]
        )
        stale = (await element(registry, "Add one"))["id"]
        await call(registry, "desktop.observe")
        report["stale"] = await call(registry, "desktop.invoke", element_id=stale)
        await asyncio.sleep(0.4)
        report["state"] = state(out)

        # A second window with the same title in another process never gets the first one's click.
        other = start("other", "Zoro throwaway")
        await asyncio.sleep(1.0)
        rows = (await call(registry, "desktop.list_windows"))["windows"]
        first = next(w["id"] for w in rows if w["pid"] == state(out)["pid"])
        report["not_front"] = await call(
            registry, "desktop.invoke", element_id=(await element(registry, "Drawn", first))["id"]
        )
        report["focus"] = await call(registry, "desktop.focus_window", window_id=first)
        report["click_after_focus"] = await call(
            registry, "desktop.invoke", element_id=(await element(registry, "Drawn", first))["id"]
        )
        await asyncio.sleep(0.4)
        report["state_after"], report["other"] = state(out), state(other)
        # The outline is visible, takes no click, and is gone when the card ends.
        shown = await element(registry, "Add one", first)
        before = state(out)
        card = controller.point(
            ToolCall(name="desktop.invoke", arguments={"element_id": shown["id"]})
        )
        await asyncio.sleep(0.5)
        await asyncio.to_thread(
            subprocess.run, ["grim", str(folder / "outline.png")], check=True, timeout=10
        )
        report["outline_open"] = len(controller._highlighter._open)
        card.close()
        report["after_outline"] = await call(
            registry, "desktop.invoke", element_id=(await element(registry, "Drawn", first))["id"]
        )
        await asyncio.to_thread(
            subprocess.run, ["grim", str(folder / "no_outline.png")], check=True, timeout=10
        )
        report["outline_left"] = len(controller._highlighter._open)
        report["outline_state"] = [before, state(out)]
    async with DesktopController(AllowList.parse({"apps": []})) as controller:
        registry = ToolRegistry()
        register_desktop_tools(registry, controller)
        report["not_allowed"] = await call(registry, "desktop.observe")
    registry = ToolRegistry()
    register_clipboard_tools(registry)
    report["clip_empty"] = await call(registry, "clipboard.read")
    text = "Ada wrote\n\tprogram no. 1 ✓"
    report["clip_write"] = await call(registry, "clipboard.write", text=text)
    report["clip_read"] = await call(registry, "clipboard.read")
    report["clip_hidden_character"] = await call(registry, "clipboard.write", text="ls\x1b[2K")
    await asyncio.to_thread(
        subprocess.run, ["wl-copy", "--type", "x-kde-passwordManagerHint", "secret"], check=True
    )
    report["clip_secret"] = await call(registry, "clipboard.read")
    report["notify_nobody"] = await notify(Notice.DONE)
    service = Path(__file__).with_name("linux_notifications.py")
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(service), str(folder / "note.json")
    )
    await asyncio.to_thread(wait, (folder / "note.json").exists)
    report["notify"] = await notify(Notice.APPROVAL)
    await asyncio.wait_for(process.wait(), 5)
    report["note"] = state(folder / "note.json")


asyncio.run(main())
(folder / "report.json").write_text(json.dumps(report), encoding="utf-8")
