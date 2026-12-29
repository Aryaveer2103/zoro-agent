"""Runs INSIDE the private Hyprland desktop of tests/test_first_minutes_linux.py: a real Chromium
window, once as people start it and once with the flag that the doctor names."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

from zoro import doctor
from zoro.desktop.compositor import detect

assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1"
with sync_playwright() as play:
    chromium = play.chromium.executable_path
report = {}
for name, flags in (("plain", []), ("open", [doctor._FLAG])):
    if name == "open":  # What the named gsettings command does; this session keeps no settings.
        subprocess.run(
            "gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus --method "
            "org.freedesktop.DBus.Properties.Set org.a11y.Status IsEnabled <true>".split(),
            check=True,
            stdout=subprocess.DEVNULL,
        )
    with tempfile.TemporaryDirectory(dir=sys.argv[1], ignore_cleanup_errors=True) as profile:
        page = "data:text/html,<title>Shop</title>" + "".join(
            f"<button>Button {n}</button>" for n in range(6)
        )
        command = [chromium, f"--user-data-dir={profile}", "--no-first-run", "--no-sandbox"]
        command += ["--password-store=basic", "--ozone-platform=wayland", *flags, page]
        program = subprocess.Popen(
            command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
        )
        try:
            end = time.monotonic() + 20
            while not detect().windows() and time.monotonic() < end:
                time.sleep(0.2)
            time.sleep(3)
            found = asyncio.run(doctor.desktop())
            while name == "open" and found[0].state != "ok" and time.monotonic() < end:
                time.sleep(0.5)  # A busy computer: Chromium is still drawing.
                found = asyncio.run(doctor.desktop())
            report[name] = [line for f in found for line in f.lines()]
        finally:
            program.terminate()
            program.wait(10)
        while detect().windows() and time.monotonic() < end + 10:
            time.sleep(0.2)
Path(sys.argv[1], "report.json").write_text(json.dumps(report))
