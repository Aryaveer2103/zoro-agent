"""Opens the real shell window once and prints a JSON report (run by a windows_gui test).

Only this test script reads the DOM or dispatches synthetic keys through evaluate_js; the
production code runs nothing but the constant wake expression.
"""

import ctypes
import json
import sys
import threading
import time
import uuid

import webview

from zoro.shell.bridge import make_bridge
from zoro.shell.events import EventLog
from zoro.shell.hotkey import WM_HOTKEY, HotkeyThread
from zoro.shell.window import START_OPTIONS, WindowDriver, create_window

HOSTILE = '<script>document.title="pwned"</script><img src=x onerror="document.title=1">'
user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.FindWindowW.restype = ctypes.c_void_p
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]


class Core:
    def __init__(self):
        self.calls = []

    def submit(self, command):
        self.calls.append(("submit", command))

    def approve(self, call_id):
        self.calls.append(("approve", call_id))

    def deny(self, call_id):
        self.calls.append(("deny", call_id))

    def cancel(self):
        self.calls.append(("cancel",))

    def take_over(self):
        self.calls.append(("take_over",))

    def resume(self):
        self.calls.append(("resume",))

    def hide(self):
        self.calls.append(("hide",))

    def select_model(self, choice):
        self.calls.append(("select_model", choice))

    def quit(self):
        self.calls.append(("quit",))


def run(function, *args):
    function(*args)
    return True


def until(check, limit=10.0):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.02)
    return None


def card(call_id):
    return {
        "ready": True,
        "running": True,
        "goal": "probe",
        "approval": {
            "call_id": call_id,
            "tool": "browser.click",
            "risk": "external_write",
            "fields": [["Target", 'button "<b>Pay</b>" (element s1e1)'], ["Arguments", "{}"]],
            "consequence": "it may change the page or send something to this website",
            "arming_ms": 600,
        },
        "take_over": "none",
        "result": None,
    }


def main():
    title = f"Zoro probe {uuid.uuid4().hex[:8]}"
    report = {}
    core = Core()
    ui = WindowDriver()
    log = EventLog(on_append=ui.wake)
    hotkey = HotkeyThread("ctrl+alt+shift+f24", on_hotkey=ui.toggle, on_command=ui.run)
    hotkey.start()
    window = create_window(title, make_bridge(run, core, log))
    window.events.closing += ui.on_closing
    ui.attach(window, hotkey)

    def js(script):
        return window.evaluate_js(script)

    def visible():
        hwnd = user32.FindWindowW(None, title)
        return bool(hwnd and user32.IsWindowVisible(hwnd))

    def key(name, ctrl=False):
        js(
            "document.activeElement.dispatchEvent(new KeyboardEvent('keydown',"
            f"{{key:'{name}',ctrlKey:{'true' if ctrl else 'false'},bubbles:true}}));true"
        )

    def show_card(call_id):
        log.publish(card(call_id))
        until(lambda: js("!document.getElementById('card').hidden") is True)
        return time.monotonic()

    def drive():
        try:
            window.events.loaded.wait(30)
            report["bridge_ready"] = bool(
                until(lambda: js("typeof window.pywebview.api.events") == "function")
            )
            report["api_names"] = js("Object.keys(window.pywebview.api).sort().join(',')")
            js(
                "window.__v=[];document.addEventListener('securitypolicyviolation',"
                "function(e){window.__v.push(e.violatedDirective)});true"
            )
            report["visible_before_hotkey"] = visible()
            user32.PostThreadMessageW(hotkey.thread_id, WM_HOTKEY, 1, 0)
            report["visible_after_hotkey"] = bool(until(visible))
            report["wake"] = js("window.zoroWake()")
            log.add("page", HOSTILE)
            until(lambda: js("document.querySelectorAll('#activity li').length") >= 1)
            report["last_event_text"] = js(
                "document.querySelector('#activity').lastElementChild.textContent"
            )
            report["script_nodes"] = js("document.querySelectorAll('#activity script').length")
            report["img_nodes"] = js("document.querySelectorAll('#activity img').length")
            report["title"] = js("document.title")

            models = {
                "selected": "ollama:test",
                "choices": [
                    {"id": "ollama:test", "label": "ollama:test", "status": "untested"},
                    {"id": "ollama:other", "label": "ollama:other", "status": "verified"},
                ],
            }
            log.publish({"ready": True, "running": False, "models": models})
            until(lambda: js("document.getElementById('model-pill').disabled") is False)
            js("document.getElementById('model-pill').click();true")  # The pull-up menu.
            until(lambda: js("document.querySelectorAll('#model-menu .item').length") == 2)
            report["model_labels"] = js(
                "Array.from(document.querySelectorAll('#model-menu .item')).map(o=>"
                "o.querySelector('.label').textContent+' ('+"
                "o.querySelector('.badge').textContent+')')"
            )
            js("document.querySelectorAll('#model-menu .item')[1].click();true")
            until(lambda: bool(core.calls))
            report["model_calls"] = list(core.calls)
            core.calls.clear()
            log.publish({"ready": True, "running": True, "models": models})
            until(lambda: js("document.getElementById('model-pill').disabled") is True)
            report["model_disabled_running"] = js("document.getElementById('model-pill').disabled")

            first = uuid.uuid4().hex
            # Inside the arming delay by construction: these keys are sent in the same page
            # turn that shows the card, so no Python round trip can delay them.
            js(
                "window.__early=null;new MutationObserver(function(m,o){"
                "var c=document.getElementById('card');if(c.hidden){return;}o.disconnect();"
                "var t=performance.now(),a=document.activeElement;window.__focus=a.id;"
                "a.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));"
                "a.dispatchEvent(new KeyboardEvent('keydown',"
                "{key:'Enter',ctrlKey:true,bubbles:true}));"
                "a.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}));"
                "document.getElementById('approve').click();"
                "window.__early=performance.now()-t;"
                "}).observe(document.getElementById('card'),{attributes:true});true"
            )
            shown = show_card(first)
            report["card_focus"] = js("window.__focus")
            report["card_target_text"] = js("document.getElementById('card-facts').textContent")
            report["early_keys_ms"] = js("window.__early")
            time.sleep(0.3)  # Any wrongly sent bridge call would have arrived by now.
            report["early_calls"] = list(core.calls)
            key("Enter")
            js("document.getElementById('approve').click();true")  # keyboard-style, detail 0
            report["late_enter_and_key_click"] = list(core.calls)
            time.sleep(max(0.0, 0.7 - (time.monotonic() - shown)))
            key("Enter", ctrl=True)
            until(lambda: core.calls)
            report["ctrl_enter_late"] = [c[0] for c in core.calls if c[1:] == (first,)]
            core.calls.clear()

            second = uuid.uuid4().hex
            shown = show_card(second)
            time.sleep(max(0.0, 0.7 - (time.monotonic() - shown)))
            key("Escape")
            until(lambda: core.calls)
            report["esc_on_card"] = [c[0] for c in core.calls if c[1:] == (second,)]
            report["csp_violations"] = json.loads(js("JSON.stringify(window.__v)"))

            from System import Action  # pythonnet, installed with pywebview

            window.native.Invoke(Action(window.native.Close))
            report["hidden_after_close"] = bool(until(lambda: not visible()))
        except Exception as exc:  # Reported, then the window still closes.
            report["error"] = repr(exc)
        finally:
            ui.close()

    threading.Thread(target=drive, daemon=True).start()
    webview.start(**START_OPTIONS)
    hotkey.stop()
    report["hotkey_stopped"] = not hotkey.alive
    print(json.dumps(report))
    return 0 if "error" not in report else 1


if __name__ == "__main__":
    sys.exit(main())
