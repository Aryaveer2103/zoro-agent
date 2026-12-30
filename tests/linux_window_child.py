"""The real WebKitGTK window with the real page, in a private desktop (see private_desktop.py).

Prints one JSON line: what the page says after the first view, for the full window and the bar."""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import webview
from ui_harness import base_view

from zoro.shell import window as shellwindow
from zoro.shell.bridge import make_bridge
from zoro.shell.events import EventLog


class Core:
    """Stands in for the core: it records what the page asked for and changes nothing."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        return lambda *args: self.calls.append([name, *args])


PROBE = """(() => {
  const seen = (id) => {
    const node = document.getElementById(id);
    return !!node && node.getClientRects().length > 0;
  };
  window.pywebview.api.submit(JSON.stringify({
    size: [innerWidth, innerHeight],
    message: seen('command'), conversation: seen('view-chat'), side: seen('side'),
    font: document.fonts.check('500 20px "Hanken Grotesk"'),
    mark: document.getElementById('rail-mark').dataset.state,
    wide: document.documentElement.scrollWidth > innerWidth,
    state: document.getElementById('state-text').textContent,
  }));
})()"""  # The page's own rules refuse eval, so the answer comes back over the bridge.


def on_screen() -> bool:
    """Whether the private compositor really shows a window: the page cannot know that."""
    done = subprocess.run(["swaymsg", "-t", "get_tree"], capture_output=True, text=True)
    return '"pid"' in done.stdout


def picture(folder: Path, name: str) -> None:
    subprocess.run(["grim", str(folder / f"{name}.png")], check=False, capture_output=True)


def main(folder: Path) -> None:
    started = time.perf_counter()
    core, log, report = Core(), EventLog(), {}
    view = base_view()
    view["companion"]["theme"] = "dark"
    log.publish(view)

    def call(function, *args):
        function(*args)
        return True

    window = shellwindow.create_window("Zoro", make_bridge(call, core, log))
    ui = shellwindow.WindowDriver()

    class Direct:
        def post(self, command):
            ui.run(command)
            return True

    ui.attach(window, Direct())

    def look(name):
        time.sleep(0.8)
        window.run_js(PROBE)
        for _ in range(50):
            found = [call for call in core.calls if call[0] == "submit"]
            if found:
                break
            time.sleep(0.05)
        core.calls.remove(found[0])
        report[name] = json.loads(found[0][1])
        report[name]["on_screen"] = on_screen()
        picture(folder, name)

    def drive():
        try:
            window.events.loaded.wait(20)
            ui.show()
            report["shown_s"] = round(time.perf_counter() - started, 2)
            look("full")
            ui.quick()
            look("quick")
            ui.toggle()
            look("back")
            ui.hide()
            time.sleep(0.5)
            report["hidden"] = not on_screen()
            report["calls"] = core.calls
        except Exception as exc:
            report["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            ui.close()

    threading.Thread(target=drive, daemon=True).start()
    webview.start(**shellwindow.START_OPTIONS)
    print("REPORT " + json.dumps(report))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
