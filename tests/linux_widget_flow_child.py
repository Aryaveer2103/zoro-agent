"""The whole way, in a private desktop: the real Zoro, the real widget and mouse, a small app and a
made-up model on this computer. "Do it while I'm away" fills in a title without a question; the
button "Send" still waits for the person. Prints one JSON line."""

import http.server
import json
import os
import re
import shutil
import site
import subprocess
import sys
import threading
import time
from pathlib import Path

from zoro.desktop.wayland import Mouse, click
from zoro.persona.settings import Companion, save

APP = """
import sys, gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
window = Gtk.Window(title="Holiday slides"); window.set_default_size(700, 420)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8); window.add(box)
title = Gtk.Entry(); title.get_accessible().set_name("Title"); box.add(title)
def save(*what): open(sys.argv[1], "a").write(" ".join(what) + "\\n")
title.connect("changed", lambda _: save("title", title.get_text()))
send = Gtk.Button(label="Send"); send.connect("clicked", lambda _: save("sent")); box.add(send)
window.connect("destroy", Gtk.main_quit); window.show_all(); Gtk.main()
"""
TITLE = "Two weeks in Kerala"
asked: list[dict] = []


def element(said: str, name: str) -> str:
    """The newest number of the control with this name, from what Zoro told the model."""
    return re.findall(r'(d\d+e\d+) \w+ "' + name + '"', said.replace("\\", ""))[-1]


def answer(body: dict) -> dict:
    said = json.dumps(body["messages"])
    if len(asked) == 1:
        step = {"action": "set_text", "element_id": element(said, "Title"), "text": TITLE}
        return {"tool": "desktop_steps", "arguments": {"steps": [step]}}
    if len(asked) == 2:
        step = {"action": "invoke", "element_id": element(said, "Send")}
        return {"tool": "desktop_steps", "arguments": {"steps": [step]}}
    return {"tool": "fail", "arguments": {"reason": "The title is in. Sending waits for you."}}


class Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, value) -> None:
        data = json.dumps(value).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"data": [{"id": "made-up"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        asked.append(body)
        step = answer(body)
        function = {"name": step["tool"], "arguments": json.dumps(step["arguments"])}
        call = {"id": "c1", "type": "function", "function": function}
        message = {"role": "assistant", "content": "", "tool_calls": [call]}
        self.reply({"choices": [{"index": 0, "message": message, "finish_reason": "tool_calls"}]})


def main(folder: Path) -> None:
    done = folder / "app.txt"
    done.touch()
    settings = Path.home() / ".local/share/Zoro/settings.json"
    settings.parent.mkdir(parents=True)
    save(settings, Companion().replace(widget="on", onboarded=True))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    here = f"http://127.0.0.1:{server.server_address[1]}/v1"
    start = "from zoro.shell.app import main; main()"
    options = ["--model", "compatible:made-up", "--base-url", here, "--no-voice", "--no-keys"]
    log = (folder / "zoro.log").open("w")
    report: dict = {}

    def shot(name: str) -> None:
        subprocess.run(["grim", str(folder / f"{name}.png")], check=False, capture_output=True)

    def until(check, limit: float) -> bool:
        end = time.monotonic() + limit
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.1)
        return False

    zoro = subprocess.Popen([sys.executable, "-c", start, *options], stdout=log, stderr=log)
    time.sleep(6)
    shot("1-open")
    subprocess.run([sys.executable, "-c", start, "--toggle"], check=False, timeout=15)
    # A name of its own: Zoro never works alone in a Python program, which could be anything.
    slides = folder / "slides"
    shutil.copy(Path(sys.executable).resolve(), slides)
    libraries = {"PYTHONHOME": sys.base_prefix, "PYTHONPATH": site.getsitepackages()[0]}
    libraries["LD_LIBRARY_PATH"] = sys.base_prefix + "/lib"
    app = subprocess.Popen([slides, "-c", APP, str(done)], env={**os.environ, **libraries})
    time.sleep(2)
    screen = json.loads(sys.argv[2])
    mouse = Mouse((0, 0, *screen), lambda: None)
    click(mouse, screen[0] - 74, screen[1] - 74, lambda: True)
    time.sleep(1.5)
    shot("2-clicked")
    subprocess.run(["wtype", "Write a title and send it"], check=False)
    time.sleep(0.7)
    shot("3-typed")
    spot = json.loads(sys.argv[3])
    click(mouse, screen[0] - spot[0], screen[1] - spot[1], lambda: True)
    time.sleep(1.2)
    shot("3b-started")
    report["title"] = until(lambda: "Kerala" in done.read_text(), 15)
    time.sleep(2.5)
    shot("4-waiting")
    report["app"] = done.read_text().split("\n")
    report["asked"] = len(asked)
    (folder / "asked.json").write_text(json.dumps(asked, indent=1))
    subprocess.run([sys.executable, "-c", start, "--stop"], check=False, timeout=15)
    time.sleep(1.5)
    shot("5-stopped")
    report["after"] = done.read_text().split("\n")
    print(json.dumps(report))
    app.kill()
    zoro.terminate()


main(Path(sys.argv[1]))
