"""Measure the Phase 3 shell TARGETS on this machine (prints JSON and a summary).

    uv run --locked --with psutil python tests/measure_shell.py [--presses 20] [--submits 20]

Uses the production window, driver, bridge, core, session and a real headed browser. The
model is a local fake OpenAI-compatible endpoint, so no model time is included. Hotkey
presses are injected with SendInput on a rare combination (default Ctrl+Alt+Shift+F24), so a
running shell is not disturbed. The shell window and a browser window appear while it runs.
"""

import argparse
import ctypes
import http.server
import json
import statistics
import sys
import tempfile
import threading
import time
from ctypes import wintypes
from pathlib import Path

import psutil
import webview

from zoro.agent.runtime import RuntimeConfig
from zoro.session import open_session
from zoro.shell.app import Shell
from zoro.shell.bridge import make_bridge
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog
from zoro.shell.hotkey import HotkeyThread, parse
from zoro.shell.window import START_OPTIONS, WindowDriver, create_window

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.restype = ctypes.c_void_p
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
_KEYUP = 0x0002
_MODIFIER_KEYS = ((0x2, 0x11), (0x1, 0x12), (0x4, 0x10), (0x8, 0x5B))  # ctrl, alt, shift, win


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class INPUT(ctypes.Structure):
    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _U)]


def press(combo):
    modifiers, key = parse(combo)
    keys = [vk for flag, vk in _MODIFIER_KEYS if modifiers & flag] + [key]
    events = [(vk, 0) for vk in keys] + [(vk, _KEYUP) for vk in reversed(keys)]
    inputs = (INPUT * len(events))()
    for slot, (vk, flags) in zip(inputs, events, strict=True):
        slot.type = 1  # INPUT_KEYBOARD
        slot.ki = KEYBDINPUT(vk, 0, flags, 0, 0)
    sent = user32.SendInput(len(events), inputs, ctypes.sizeof(INPUT))
    if sent != len(events):
        raise OSError(f"SendInput sent {sent} of {len(events)} events")


class Provider(http.server.BaseHTTPRequestHandler):
    """Answers every model request at once with a finish action; records arrival time."""

    protocol_version = "HTTP/1.1"
    arrivals: list[float] = []

    def do_POST(self):
        Provider.arrivals.append(time.perf_counter())
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps(
            {"choices": [{"message": {"content": '{"kind":"finish","result":"ok"}'}}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        body = json.dumps({"data": [{"id": "measure"}, {"id": "other"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def until(check, limit=30.0, step=0.001):
    end = time.perf_counter() + limit
    while time.perf_counter() < end:
        if check():
            return True
        time.sleep(step)
    return False


def tree_rss(process):
    groups = {"webview2": 0, "chromium": 0, "playwright_driver": 0, "other": 0}
    for child in process.children(recursive=True):
        try:
            name, rss = child.name().casefold(), child.memory_info().rss
        except psutil.Error:
            continue
        if "msedgewebview2" in name:
            groups["webview2"] += rss
        elif "chrome" in name or "headless_shell" in name or "chromium" in name:
            groups["chromium"] += rss
        elif name.startswith("node"):
            groups["playwright_driver"] += rss
        else:
            groups["other"] += rss
    return {key: round(value / 2**20, 1) for key, value in groups.items()}


def tree_cpu(process):
    """User+system CPU seconds of the WebView2 children (the page and its GPU process)."""
    total = 0.0
    for child in process.children(recursive=True):
        try:
            if "msedgewebview2" in child.name().casefold():
                total += sum(child.cpu_times()[:2])
        except psutil.Error:
            continue
    return total


def idle(me, seconds):
    cpu_before, web_before = sum(me.cpu_times()[:2]), tree_cpu(me)
    wall = time.perf_counter()
    time.sleep(seconds)
    cpu_s = sum(me.cpu_times()[:2]) - cpu_before
    web_s = tree_cpu(me) - web_before
    wall = time.perf_counter() - wall
    return {
        "seconds": round(wall, 1),
        "python_cpu_s": round(cpu_s, 3),
        "python_cpu_percent": round(100 * cpu_s / wall, 2),
        "webview2_cpu_percent": round(100 * web_s / wall, 2),
        "python_rss_mb": round(me.memory_info().rss / 2**20, 1),
        "threads": me.num_threads(),
        "children_rss_mb": tree_rss(me),
    }


def summary(samples):
    if not samples:
        return None
    return {
        "n": len(samples),
        "median_ms": round(statistics.median(samples), 1),
        "max_ms": round(max(samples), 1),
        "min_ms": round(min(samples), 1),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--presses", type=int, default=20)
    parser.add_argument("--submits", type=int, default=20)
    parser.add_argument("--hotkey", default="ctrl+alt+shift+f24")
    parser.add_argument("--idle-seconds", type=float, default=10.0)
    parser.add_argument("--model-hub", action="store_true")
    parser.add_argument("--switches", type=int, default=20)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    artifacts = Path(tempfile.mkdtemp(prefix="zoro-measure-"))
    title = "Zoro measure"  # Unique, so a running shell window is never matched.
    startup_start = time.perf_counter()
    report = {"hotkey": args.hotkey, "model_hub": args.model_hub}

    ui = WindowDriver()
    log = EventLog(on_append=ui.wake)
    core = ShellCore(log, ui)
    hotkey = HotkeyThread(args.hotkey, on_hotkey=ui.toggle, on_command=ui.run)
    hotkey.start()

    async def provider_factory(client):
        from zoro.intelligence.generative.hub import ModelHub
        from zoro.intelligence.generative.registry import ModelChoice

        hub = ModelHub(client, action_format="json_object")
        await hub.initialize(
            ModelChoice.parse(
                "compatible:measure", base_url=f"http://127.0.0.1:{server.server_address[1]}/v1"
            )
        )
        core.set_model_hub(hub)
        return hub

    def opener():
        return open_session(
            RuntimeConfig(),
            model="measure",
            base_url=f"http://127.0.0.1:{server.server_address[1]}/v1",
            api_key="",
            artifact_root=artifacts,
            headless=False,
            action_format="json_object",
            provider_factory=provider_factory if args.model_hub else None,
        )

    shell = Shell(core, opener, ui, hotkey)
    bridge = make_bridge(shell.call, core, log)
    window = create_window(title, bridge)
    window.events.closing += ui.on_closing
    ui.attach(window, hotkey)
    me = psutil.Process()

    def hwnd():
        return user32.FindWindowW(None, title)

    def visible():
        handle = hwnd()
        return bool(handle and user32.IsWindowVisible(handle))

    def drive():
        try:
            window.events.loaded.wait(60)
            if not until(lambda: log.read(0)["view"].get("ready"), limit=60, step=0.05):
                raise RuntimeError("session did not open")
            report["startup_to_ready_ms"] = (time.perf_counter() - startup_start) * 1000
            time.sleep(1.0)
            if args.model_hub:
                if not until(
                    lambda: any(
                        c["id"] == "compatible:other"
                        for c in log.read(0)["view"].get("models", {}).get("choices", [])
                    ),
                    limit=10,
                ):
                    raise RuntimeError("Model discovery did not complete")
                switches = []
                for index in range(args.switches):
                    choice = "compatible:other" if index % 2 == 0 else "compatible:measure"
                    start = time.perf_counter()
                    bridge["select_model"](choice)
                    if not until(
                        lambda choice=choice: log.read(0)["view"]["models"]["selected"] == choice,
                        limit=5,
                    ):
                        raise RuntimeError("Model switch did not complete")
                    switches.append((time.perf_counter() - start) * 1000)
                report["switch_model"] = summary(switches)
            report["provider_sdk_imported"] = any(
                n in sys.modules for n in ("openai", "anthropic", "groq", "google.generativeai")
            )
            shows = []
            for _ in range(args.presses):
                start = time.perf_counter()
                press(args.hotkey)
                if not until(visible, limit=5):
                    raise RuntimeError("window did not show")
                shows.append((time.perf_counter() - start) * 1000)
                time.sleep(0.25)
                press(args.hotkey)
                if not until(lambda: not visible(), limit=5):
                    raise RuntimeError("window did not hide")
                time.sleep(0.25)
            report["hotkey_to_visible"] = summary(shows)
            report["hotkey_dispatch_to_shown"] = summary(list(ui.show_ms))

            ui.show()
            until(visible, limit=5)
            submits = []
            for index in range(args.submits):
                before = len(Provider.arrivals)
                start = time.perf_counter()
                if not bridge["submit"](f"measure {index}"):
                    raise RuntimeError("submit was not accepted")
                if not until(lambda: len(Provider.arrivals) > before, limit=10):  # noqa: B023
                    raise RuntimeError("no provider request")
                submits.append((Provider.arrivals[before] - start) * 1000)
                until(lambda: not log.read(0)["view"].get("running"), limit=10)
                time.sleep(0.05)
            report["submit_to_first_request"] = summary(submits)

            # Phase U: the palette in the real window (only this tool reads page metrics).
            menu = []
            if window.evaluate_js("typeof window.zoroMetrics") == "object":
                for _ in range(20):
                    window.evaluate_js(
                        "document.dispatchEvent(new KeyboardEvent('keydown',"
                        "{key:'k',ctrlKey:true,bubbles:true}));true"
                    )
                    time.sleep(0.15)
                    window.evaluate_js(
                        "document.dispatchEvent(new KeyboardEvent('keydown',"
                        "{key:'Escape',bubbles:true}));true"
                    )
                    time.sleep(0.15)
                menu = window.evaluate_js("window.zoroMetrics.menuOpen") or []
            report["menu_open"] = summary(menu)

            user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
            user32.SetForegroundWindow(hwnd())  # Focused: the companion's motions run.
            rect = wintypes.RECT()
            user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
            user32.GetWindowRect(hwnd(), ctypes.byref(rect))
            # A real click on empty space in the top bar gives the page keyboard focus.
            user32.SetCursorPos((rect.left + rect.right) // 2, rect.top + 60)
            user32.mouse_event(0x0002, 0, 0, 0, 0)
            user32.mouse_event(0x0004, 0, 0, 0, 0)
            time.sleep(2.0)
            report["idle_visible"] = idle(me, args.idle_seconds)  # Mascot on screen.
            report["idle_visible"]["page_focused"] = window.evaluate_js("document.hasFocus()")
            report["idle_visible"]["paused"] = window.evaluate_js(
                "document.documentElement.classList.contains('paused')"
            )
            # Worst idle case: the companion breathing and blinking as if the window had focus.
            animating = window.evaluate_js(
                "document.documentElement.classList.remove('paused');"
                "document.getAnimations().length"
            )
            report["idle_visible_animating"] = idle(me, args.idle_seconds)
            report["idle_visible_animating"]["animations"] = animating
            ui.hide()
            until(lambda: not visible(), limit=5)
            time.sleep(2.0)
            report["idle_hidden"] = idle(me, args.idle_seconds)
        except Exception as exc:
            report["error"] = repr(exc)
        finally:
            shell.call(core.quit)

    threading.Thread(target=drive, daemon=True).start()
    shell.start_worker()
    webview.start(**START_OPTIONS)
    shell.close()
    server.shutdown()
    report["hotkey_released"] = not hotkey.alive
    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))
    for key in (
        "hotkey_to_visible",
        "hotkey_dispatch_to_shown",
        "submit_to_first_request",
        "menu_open",
        "idle_visible",
        "idle_visible_animating",
    ):
        print(f"{key}: {report.get(key)}", file=sys.stderr)
    print(f"idle_hidden: {report.get('idle_hidden')}", file=sys.stderr)
    return 1 if "error" in report else 0


if __name__ == "__main__":
    sys.exit(main())
