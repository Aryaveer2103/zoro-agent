"""Runs INSIDE the private desktop of tests/private_desktop.py: the sign-in window (D150), closed
the way a person closes it. Never run it by hand on a real session."""

import asyncio
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from zoro import powers
from zoro.tools.browser.playwright_backend import PlaywrightBackend

assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1"
folder = Path(sys.argv[1])
seen: list[str] = []


class Site(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        seen.append(f"{self.path} {self.headers.get('Cookie', '')}")
        self.send_response(200)
        if self.path == "/login":
            self.send_header("Set-Cookie", "who=me; Max-Age=86400; HttpOnly")
        self.end_headers()
        self.wfile.write(b"<title>t</title>hello")

    def log_message(self, *_):
        pass


async def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{server.server_port}"
    window = asyncio.create_task(powers.sign_in(folder, f"{origin}/login"))
    async with asyncio.timeout(30):
        while not seen:  # noqa: ASYNC110 (test-only wait on another thread)
            await asyncio.sleep(0.1)
        await asyncio.sleep(1)
        while not window.done():
            await asyncio.to_thread(
                subprocess.run, ["swaymsg", "[title=.*] kill"], check=False, capture_output=True
            )
            await asyncio.sleep(0.3)
    await window
    visits = {}
    for headless in (True, False):
        async with PlaywrightBackend(
            artifact_dir=folder,
            headless=headless,
            trusted_destinations=(origin,),
            profile_dir=folder / "browser",
        ) as zoro:
            await zoro.navigate(f"{origin}/home{headless}")
        visits[str(headless)] = f"/home{headless} who=me" in seen
    (folder / "signin.json").write_text(json.dumps(visits))


asyncio.run(main())
