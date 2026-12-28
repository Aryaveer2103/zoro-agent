"""D118 owner readiness proof: the pinned Chromium really runs inside Phase 8 isolation and Zoro's
knight browser backend really drives it. No model, no internet: two local origins on host
loopback, one trusted for this proof only.

  python scripts/helper_browser_proof.py --phase8-config <owner Phase 8 config.json>

Checks (exit 0 only if every one holds): the pinned record verifies inside isolation; a knight
browser session starts; the page reports a Linux headless browser (it runs in WSL, not on
Windows); Zoro reads, types, clicks and extracts through the bridge; a hostname subresource
(`.invalid`) is handed by the sandboxed browser to the relay and refused by the knight's gate
(never resolved inside the sandbox); the untrusted origin is refused and never receives a
request; after closing, the session's unit is inactive. Writes a JSON
summary to stdout. says what to do with the result.
"""

import argparse
import asyncio
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from zoro.execution.config import load_config  # noqa: E402
from zoro.isolation.backend import WslIsolation  # noqa: E402
from zoro.isolation.browser import IsolatedBrowserSession, check_runtime  # noqa: E402
from zoro.tools.base import ToolError  # noqa: E402
from zoro.tools.browser.isolated import IsolatedPlaywrightBackend  # noqa: E402
from zoro.tools.browser.trust import Destination  # noqa: E402

PAGE = (
    b"<!doctype html><title>proof</title><h1>Isolated browser proof</h1>"
    b"<label>Name <input type=text></label>"
    b"<button onclick=\"document.body.append('clicked')\">Go</button>"
    b"<p id=ua></p><script>ua.textContent=navigator.userAgent</script>"
    b'<img alt="" src="http://zoro-proof.invalid/pixel.png">'
)
NAMED = "http://zoro-proof.invalid/pixel.png"  # A hostname (RFC 6761 .invalid): never resolvable.


def origin() -> tuple[ThreadingHTTPServer, list[str]]:
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(PAGE)))
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, seen


async def prove(config_path: Path) -> dict[str, object]:
    config = load_config(config_path)
    if config.browser is None:
        return {"ok": False, "reason": "no browser record in the Phase 8 configuration"}
    exchange = Path(config.exchange) / "knights" / ("proof-" + uuid4().hex)
    exchange.mkdir(parents=True)
    controller = WslIsolation(exchange, distro=config.distro)
    checks: dict[str, object] = {}
    try:
        await check_runtime(controller, config.browser)
        checks["pin_verified_in_isolation"] = True
    except ToolError as exc:
        return {"ok": False, "checks": {"pin_verified_in_isolation": exc.code}}
    trusted, trusted_seen = origin()
    other, other_seen = origin()
    trusted_url = f"http://127.0.0.1:{trusted.server_port}"
    sessions: list[IsolatedBrowserSession] = []

    def open_session(egress: tuple[str, int]) -> IsolatedBrowserSession:
        session = IsolatedBrowserSession(controller, config.browser, config.browser_limits, egress)
        sessions.append(session)
        return session

    backend = IsolatedPlaywrightBackend(
        open_session=open_session,
        artifact_dir=exchange / "shots",
        trusted_destinations=(trusted_url,),
    )
    # What this knight's own gate decided for each URL the sandboxed browser handed to the relay.
    gate_saw: list[tuple[str, str]] = []
    assert backend._gate is not None
    trust = backend._gate.trust
    check = trust.check

    async def recording_check(url: str) -> Destination:
        try:
            destination = await check(url)
        except ToolError as exc:
            gate_saw.append((url, exc.code))
            raise
        gate_saw.append((url, "allowed"))
        return destination

    trust.check = recording_check  # type: ignore[method-assign]
    try:
        async with backend:
            checks["session_started"] = True
            view = await backend.navigate(trusted_url + "/")
            text = await backend.extract_text()
            checks["runs_as_linux_headless"] = "Linux" in text and "Headless" in text
            ids = {e.get("name") or e.get("role"): e["id"] for e in view.model_dump()["elements"]}
            view = await backend.type(ids["Name"], "proof")
            ids = {e.get("name") or e.get("role"): e["id"] for e in view.model_dump()["elements"]}
            await backend.click(ids["Go"])
            await backend.wait_for_text("clicked", gone=False, timeout_s=10)
            checks["read_type_click_extract"] = True
            for _ in range(50):  # The page's subresource; the gate's own lookup is bounded at 3 s.
                if any(url == NAMED for url, _ in gate_saw):
                    break
                await asyncio.sleep(0.2)
            checks["hostname_relayed_and_refused_by_gate"] = (
                NAMED,
                "network_trust_blocked",
            ) in gate_saw and all(code != "allowed" for url, code in gate_saw if url == NAMED)
            try:
                await backend.navigate(f"http://127.0.0.1:{other.server_port}/")
                checks["untrusted_refused"] = False
            except ToolError as exc:
                checks["untrusted_refused"] = exc.code == "network_trust_blocked"
    except Exception as exc:  # The proof reports; it never hides a failure.
        checks["error"] = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        trusted.shutdown()
        other.shutdown()
    checks["untrusted_never_contacted"] = other_seen == []
    checks["trusted_contacted"] = bool(trusted_seen)
    if sessions and sessions[0].unit:
        process = await asyncio.create_subprocess_exec(
            *controller._prefix(), "/usr/bin/systemctl", "is-active", "--quiet", sessions[0].unit
        )
        checks["unit_gone_after_close"] = await process.wait() in {3, 4}
    ok = all(value is True for value in checks.values())
    return {"ok": ok, "version": config.browser.version, "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--phase8-config", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(prove(args.phase8_config))
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
