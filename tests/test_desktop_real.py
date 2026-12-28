"""Phase 5 Part A on real UI Automation (Windows desktop session): pytest -m windows_desktop.

Effects are checked through the test app's own state (tests/desktop_app.py), never through
UIA, so the gate does not grade itself.
"""

import asyncio
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from zoro.agent.runtime import AgentRuntime
from zoro.agent.state import AgentState, Status
from zoro.desktop.apps import AllowList
from zoro.desktop.service import DesktopController
from zoro.desktop.tools import register_desktop_tools
from zoro.policy.approvals import ApprovalDecision
from zoro.tools.base import ToolCall, ToolError
from zoro.tools.registry import ToolRegistry

pytestmark = [
    pytest.mark.windows_desktop,
    pytest.mark.skipif(os.name != "nt", reason="real UI Automation needs Windows"),
]
APP = Path(__file__).with_name("desktop_app.py")
ALLOW = {"apps": [{"name": "Desk test", "process": "pythonw.exe"}]}
SECRET = "correct horse battery staple"


class App:
    """Started detached: its parent is a cmd.exe that exits at once, so the app is not a
    descendant of this test process (Zoro refuses its own descendants, D56)."""

    def __init__(self, folder: Path) -> None:
        info_file = folder / "app.json"
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        starter = subprocess.Popen(
            f'cmd.exe /c start "" "{pythonw}" "{APP}" "{info_file}"',
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        starter.wait(10)
        deadline = time.monotonic() + 15
        while not info_file.exists():
            if time.monotonic() > deadline:
                raise TimeoutError("desktop test app did not start")
            time.sleep(0.05)
        info = json.loads(info_file.read_text(encoding="utf-8"))
        self.hwnd, self.pid = info["hwnd"], info["pid"]
        self._socket = socket.create_connection(("127.0.0.1", info["port"]), timeout=5)
        self._stream = self._socket.makefile("rw", encoding="utf-8", newline="\n")

    def state(self) -> dict:
        self._stream.write("state\n")
        self._stream.flush()
        return json.loads(self._stream.readline())

    async def until(self, key, value, limit=3.0):
        deadline = time.monotonic() + limit
        while True:
            current = await asyncio.to_thread(self.state)
            if current[key] == value or time.monotonic() > deadline:
                return current
            await asyncio.sleep(0.05)

    def type_secret(self) -> None:
        """The user typed a password into the app (not Zoro): WM_SETTEXT from outside."""
        user32 = ctypes.WinDLL("user32")
        user32.GetDlgItem.restype = ctypes.c_void_p
        user32.GetDlgItem.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.SendMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_wchar_p,
        ]
        user32.SendMessageW(user32.GetDlgItem(self.hwnd, 102), 0x000C, None, SECRET)

    def move(self, dx: int) -> None:
        user32 = ctypes.WinDLL("user32")
        user32.SetWindowPos.argtypes = (
            [ctypes.c_void_p, ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_uint]
        )
        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        rect = (ctypes.c_long * 4)()
        user32.GetWindowRect(self.hwnd, rect)
        user32.SetWindowPos(self.hwnd, None, rect[0] + dx, rect[1], 0, 0, 0x0001 | 0x0004 | 0x0010)

    def activate(self) -> bool:
        """The test acts as the user: one real click on the app's caption brings it to the
        front (input-driven activation; Windows refuses focus requests from background
        processes such as this test runner)."""
        from zoro.desktop import win32

        win32.set_thread_per_monitor_v2()
        left, top, right, _ = win32.window_rect(self.hwnd)
        win32.click((left + right) // 2, top + 12)
        deadline = time.monotonic() + 2
        while win32.foreground() != self.hwnd and time.monotonic() < deadline:
            time.sleep(0.02)
        return win32.foreground() == self.hwnd

    def close(self) -> None:
        from zoro.desktop import win32

        try:
            self._stream.write("quit\n")
            self._stream.flush()
        except OSError:
            pass
        finally:
            self._socket.close()
        deadline = time.monotonic() + 5
        while win32.is_window(self.hwnd) and time.monotonic() < deadline:
            time.sleep(0.05)
        if win32.is_window(self.hwnd):
            subprocess.run(["taskkill", "/pid", str(self.pid), "/f"], capture_output=True)


@pytest.fixture
async def app(tmp_path):
    process = await asyncio.to_thread(App, tmp_path)
    try:
        yield process
    finally:
        await asyncio.to_thread(process.close)


@pytest.fixture
async def desktop():
    async with DesktopController(AllowList.parse(ALLOW)) as controller:
        registry = ToolRegistry()
        register_desktop_tools(registry, controller)
        yield controller, registry


@pytest.fixture
async def other_app(tmp_path):
    folder = tmp_path / "other-app"
    folder.mkdir()
    process = await asyncio.to_thread(App, folder)
    try:
        yield process
    finally:
        await asyncio.to_thread(process.close)


@asynccontextmanager
async def refused_focus(controller, target, different_element, other_hwnd, fault):
    """Real UIA binding/recheck, deterministic OS-result faults on this fixture's STA.

    No native focus or keyboard input occurs in negative cases. The input trap
    fails the test if a guard is missing, without risking another foreground app.
    """
    calls = {"focus": [], "keys": []}

    def install(backend):
        names = ("focus_element", "focused", "foreground", "keys")
        previous = {name: backend.__dict__.get(name) for name in names}

        def focus(hwnd, runtime_id):
            calls["focus"].append((hwnd, runtime_id))
            return fault != "acquisition_failed"

        def focused():
            if fault == "unknown_focus":
                return None
            if fault == "different_element":
                return target.hwnd, different_element.runtime_id
            if fault == "different_window":
                return other_hwnd, target.runtime_id
            return target.hwnd, target.runtime_id

        def foreground():
            return other_hwnd if fault == "foreground_changed" else target.hwnd

        def keys(strokes):
            calls["keys"].append(strokes)
            raise AssertionError("Refusal fixture must never reach native keyboard input")

        backend.focus_element = focus
        backend.focused = focused
        backend.foreground = foreground
        backend.keys = keys
        return previous

    previous = await controller._worker.call(install, 5)
    try:
        yield calls
    finally:

        def restore(backend):
            for name, value in previous.items():
                if value is None:
                    delattr(backend, name)
                else:
                    setattr(backend, name, value)

        await controller._worker.call(restore, 5)


async def run(registry, name, **arguments):
    prepared = registry.prepare(ToolCall(name=name, arguments=arguments))
    return (await prepared.execute()).model_dump(mode="json")


async def observe_app(registry, app):
    windows = (await run(registry, "desktop.list_windows"))["windows"]
    window = next(w for w in windows if w["pid"] == app.pid)
    return await run(registry, "desktop.observe", window_id=window["id"]), window


def find(snapshot, name, role=None):
    return next(
        e for e in snapshot["elements"] if e["name"] == name and (role is None or e["role"] == role)
    )


async def test_observe_reads_the_tree_in_physical_pixels_without_any_field_value(app, desktop):
    controller, registry = desktop
    app.type_secret()
    await run(
        registry,
        "desktop.set_text",
        element_id=find((await observe_app(registry, app))[0], "Name", "edit")["id"],
        text="Ada Lovelace",
    )
    assert (await app.until("name", "Ada Lovelace"))["name"] == "Ada Lovelace"
    snapshot, window = await observe_app(registry, app)
    text = json.dumps(snapshot)
    assert "Ada Lovelace" not in text and SECRET not in text  # Values are never read.
    assert "password" in find(snapshot, "Secret", "edit")["state"]
    assert window["allowed"] and not window["elevated"]
    assert find(snapshot, "Add one")["actions"] == ["invoke"]
    assert find(snapshot, "Remember me")["state"] == ["enabled", "off"]
    assert snapshot["window"]["process"] == "pythonw.exe"
    assert all(e["monitor"] is not None for e in snapshot["elements"] if e["depth"] == 1)
    assert await controller._worker.call(
        lambda b: __import__("zoro.desktop.win32", fromlist=["x"]).thread_is_per_monitor_v2(), 5
    )


async def test_patterns_change_the_apps_own_state(app, desktop):
    _, registry = desktop
    snapshot, _ = await observe_app(registry, app)
    result = await run(registry, "desktop.invoke", element_id=find(snapshot, "Add one")["id"])
    assert result["method"] == "pattern"
    assert (await app.until("count", 1))["count"] == 1

    snapshot, _ = await observe_app(registry, app)
    await run(
        registry, "desktop.set_text", element_id=find(snapshot, "Name", "edit")["id"], text="Ada"
    )
    assert (await app.until("name", "Ada"))["name"] == "Ada"

    snapshot, _ = await observe_app(registry, app)
    await run(registry, "desktop.toggle", element_id=find(snapshot, "Remember me")["id"])
    assert (await app.until("remember", True))["remember"] is True

    snapshot, _ = await observe_app(registry, app)
    await run(registry, "desktop.select", element_id=find(snapshot, "Green", "listitem")["id"])
    assert (await app.until("colour", "Green"))["colour"] == "Green"

    snapshot, _ = await observe_app(registry, app)
    await run(registry, "desktop.expand", element_id=find(snapshot, "Size", "combobox")["id"])
    assert (await app.until("size_open", True))["size_open"] is True
    snapshot, _ = await observe_app(registry, app)
    await run(
        registry,
        "desktop.expand",
        element_id=find(snapshot, "Size", "combobox")["id"],
        expand=False,
    )
    assert (await app.until("size_open", False))["size_open"] is False
    final = await asyncio.to_thread(app.state)
    assert final["count"] == 1 and final["buys"] == 0


async def test_stale_and_moved_targets_are_refused_with_no_effect(app, desktop):
    _, registry = desktop
    first, _ = await observe_app(registry, app)
    await observe_app(registry, app)
    with pytest.raises(ToolError) as stale:
        registry.prepare(
            ToolCall(name="desktop.invoke", arguments={"element_id": find(first, "Add one")["id"]})
        )
    assert stale.value.code == "desktop_stale_element"

    snapshot, _ = await observe_app(registry, app)
    prepared = registry.prepare(
        ToolCall(name="desktop.invoke", arguments={"element_id": find(snapshot, "Add one")["id"]})
    )
    await asyncio.to_thread(app.move, 40)  # The window moves while the card is open.
    with pytest.raises(ToolError) as moved:
        await prepared.execute()
    assert moved.value.code == "desktop_element_moved"
    await asyncio.sleep(0.3)
    assert (await asyncio.to_thread(app.state))["count"] == 0


async def test_purchase_and_password_controls_are_refused(app, desktop):
    controller, registry = desktop
    snapshot, _ = await observe_app(registry, app)
    for tool, name, extra, code in (
        ("desktop.invoke", "Buy now", {}, "desktop_financial_blocked"),
        ("desktop.set_text", "Secret", {"text": "x"}, "desktop_password_field"),
        ("desktop.send_keys", "Secret", {"keys": "x"}, "desktop_password_field"),
    ):
        element = find(snapshot, name, "edit" if name == "Secret" else None)
        with pytest.raises(ToolError) as error:
            registry.prepare(ToolCall(name=tool, arguments={"element_id": element["id"], **extra}))
        assert error.value.code == code
    state = await asyncio.to_thread(app.state)
    assert state["buys"] == 0 and state["secret_length"] == 0


UIPI_SKIP = (
    "Windows dropped the simulated user click: the foreground window is elevated or unreadable "
    "(UIPI). The success path needs an unelevated interactive desktop. "
    "Deterministic refusal cases run separately."
)


@pytest.mark.parametrize(
    "fault",
    [
        "acquisition_failed",
        "unknown_focus",
        "different_element",
        "different_window",
        "foreground_changed",
    ],
)
async def test_send_keys_refuses_unproven_exact_focus_without_typing_or_retargeting(
    app, other_app, desktop, fault
):
    controller, registry = desktop
    snapshot, _ = await observe_app(registry, app)
    name = find(snapshot, "Name", "edit")
    target = controller.binding(name["id"])
    other_element = controller.binding(find(snapshot, "Secret", "edit")["id"])
    prepared = registry.prepare(
        ToolCall(name="desktop.send_keys", arguments={"element_id": name["id"], "keys": "no"})
    )
    async with refused_focus(controller, target, other_element, other_app.hwnd, fault) as calls:
        with pytest.raises(ToolError) as refused:
            await prepared.execute()
        assert refused.value.code == "desktop_focus_refused"
        assert calls["focus"] == [(target.hwnd, target.runtime_id)]
        assert calls["keys"] == []  # Missing verification cannot hide behind the trap's error.
    for fixture in (app, other_app):
        state = await asyncio.to_thread(fixture.state)
        assert state["name"] == "" and state["secret_length"] == 0 and state["drawn"] == 0
    # An unsuccessful attempt consumes the original snapshot, never retargets it.
    with pytest.raises(ToolError) as stale:
        registry.prepare(
            ToolCall(name="desktop.send_keys", arguments={"element_id": name["id"], "keys": "no"})
        )
    assert stale.value.code == "desktop_stale_element"


async def test_keys_and_the_input_fallback_need_the_exact_focused_element(app, desktop):
    """Native positive path: acquisition is allowed, including from background.

    Only the existing Windows activation capability may skip this positive path;
    the five refusal cases above never depend on initial foreground or activation.
    """
    controller, registry = desktop

    snapshot, _ = await observe_app(registry, app)
    secret = controller.binding(find(snapshot, "Secret", "edit")["id"])

    def focus_secret(b):
        b.find(secret.hwnd, secret.runtime_id)
        return (
            b.focus_element(secret.hwnd, secret.runtime_id)
            and b.focused() == (secret.hwnd, secret.runtime_id)
            and b.foreground() == secret.hwnd
        )

    acquired = await controller._worker.call(focus_secret, 5)
    if not acquired:
        # Native UIA acquisition is permitted from background. Only if it fails
        # do we use the existing single simulated user activation setup.
        if not await asyncio.to_thread(app.activate):
            pytest.skip(UIPI_SKIP)
        assert await controller._worker.call(focus_secret, 5)
    with pytest.raises(ToolError) as error:
        await run(registry, "desktop.selected_text")
    assert error.value.code == "desktop_password_field"

    snapshot, _ = await observe_app(registry, app)
    name = find(snapshot, "Name", "edit")
    result = await run(registry, "desktop.send_keys", element_id=name["id"], keys="Hi {{ok}}")
    assert result["method"] == "input"
    assert (await app.until("name", "Hi {ok}"))["name"] == "Hi {ok}"

    snapshot, _ = await observe_app(registry, app)
    drawn = find(snapshot, "Drawn")
    assert drawn["actions"] == []  # No pattern: the only route is a real click at the element.
    result = await run(registry, "desktop.invoke", element_id=drawn["id"])
    assert result["method"] == "input"
    assert (await app.until("drawn", 1))["drawn"] == 1


async def test_a_window_of_zoros_own_child_process_is_refused(tmp_path, desktop):
    """Negative control for the descendant rule: the same app, started as a child of this
    process (as Zoro's Playwright browser is), is refused even though it is allowlisted."""
    from zoro.desktop import win32

    def start_child():
        info_file = tmp_path / "child.json"
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        child = subprocess.Popen([str(pythonw), str(APP), str(info_file)])
        deadline = time.monotonic() + 15
        while not info_file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        return child, json.loads(info_file.read_text(encoding="utf-8"))

    child, info = await asyncio.to_thread(start_child)
    try:
        _, registry = desktop
        windows = (await run(registry, "desktop.list_windows"))["windows"]
        window = next(w for w in windows if w["pid"] == info["pid"])
        assert window["allowed"] is False
        with pytest.raises(ToolError) as error:
            await run(registry, "desktop.observe", window_id=window["id"])
        assert error.value.code == "desktop_self_target"
    finally:
        child.kill()
        child.wait(5)
        assert not win32.is_window(info["hwnd"]) or child.returncode is not None


async def test_apps_outside_the_allowlist_are_refused(app):
    allow = AllowList.parse({"apps": [{"name": "Notepad", "process": "notepad.exe"}]})
    async with DesktopController(allow) as controller:
        registry = ToolRegistry()
        register_desktop_tools(registry, controller)
        windows = (await run(registry, "desktop.list_windows"))["windows"]
        window = next(w for w in windows if w["pid"] == app.pid)
        assert window["allowed"] is False
        for tool in ("desktop.observe", "desktop.focus_window"):
            with pytest.raises(ToolError) as error:
                await run(registry, tool, window_id=window["id"])
            assert error.value.code == "desktop_app_not_allowed"


async def test_real_highlight_is_click_through_topmost_and_removed(app, desktop):
    from zoro.desktop.highlight import BORDER, LayeredHighlighter

    snapshot, _ = await observe_app(desktop[1], app)
    rect = tuple(find(snapshot, "Add one")["rect"])
    highlighter = LayeredHighlighter()
    outline = await asyncio.to_thread(highlighter.show, rect)
    user32 = ctypes.WinDLL("user32")
    user32.IsWindow.argtypes = [ctypes.c_void_p]
    user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    assert outline.hwnd and user32.IsWindow(outline.hwnd)
    style = user32.GetWindowLongPtrW(outline.hwnd, -20)
    for flag in (0x80000, 0x20, 0x8, 0x8000000):  # layered, transparent, topmost, noactivate
        assert style & flag, hex(flag)
    box = (ctypes.c_long * 4)()
    await asyncio.to_thread(_thread_rect, outline.hwnd, box)
    assert tuple(box) == (rect[0] - BORDER, rect[1] - BORDER, rect[2] + BORDER, rect[3] + BORDER)
    outline.close()
    await asyncio.to_thread(outline.wait)
    assert not user32.IsWindow(outline.hwnd or 0) and highlighter._open == set()


def _thread_rect(hwnd, box):
    from zoro.desktop import win32

    win32.set_thread_per_monitor_v2()  # Read the rect in the same physical pixels.
    user32 = ctypes.WinDLL("user32")
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    user32.GetWindowRect(hwnd, box)


class Scripted:
    def __init__(self, pid, *, approve):
        self.pid, self.step = pid, 0

    async def generate(self, request):
        from zoro.contracts import Usage
        from zoro.intelligence.generative.base import Generation

        observations = request.context["observations"]
        self.step += 1
        latest = observations[-1]["data"] if observations else None
        if self.step == 1:
            data = {"kind": "tool", "call": {"name": "desktop.list_windows", "arguments": {}}}
        elif self.step == 2:
            window = next(w for w in latest["windows"] if w["pid"] == self.pid)
            data = {
                "kind": "tool",
                "call": {"name": "desktop.observe", "arguments": {"window_id": window["id"]}},
            }
        elif self.step == 3:
            button = next(e for e in latest["elements"] if e["name"] == "Add one")
            data = {
                "kind": "tool",
                "call": {"name": "desktop.invoke", "arguments": {"element_id": button["id"]}},
            }
        else:
            data = {"kind": "finish", "result": "pressed", "evidence_call_ids": []}
        return Generation(data=data, usage=Usage(provider="scripted"))


@pytest.mark.parametrize("approved", [True, False])
async def test_scripted_runtime_task_approve_and_deny(app, desktop, approved):
    _, registry = desktop
    asked = []

    async def decide(pending):
        asked.append(dict(pending.display.fields))
        return ApprovalDecision(call_id=pending.call.id, approved=approved)

    state = await AgentRuntime(Scripted(app.pid, approve=approved), registry, approval=decide).run(
        AgentState(goal="Press Add one in the desktop test app")
    )
    assert state.status == Status.COMPLETED
    assert asked == [
        {
            "Window": "Zoro desktop test (pythonw.exe)",
            "Role": "button",
            "Name": "Add one",
            "Action": "invoke",
        }
    ]
    expected = 1 if approved else 0
    assert (await app.until("count", expected))["count"] == expected
    if not approved:
        await asyncio.sleep(0.3)
        assert (await asyncio.to_thread(app.state))["count"] == 0
