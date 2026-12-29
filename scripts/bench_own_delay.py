"""Zoro's own delay, without a real model (docs/BENCHMARKS.md).

    python scripts/bench_own_delay.py --runs 10

A stand-in for the model answers after exactly one second. It is a fixed program: it searches in a
small local shop whose results arrive a moment after the click, as on most real sites, and it only
says what it sees. Everything else is Zoro as it runs for a person: the loop, the policy, the
approval (answered at once) and a real browser. The time left after taking away the model's
seconds is Zoro's own.

- `search`: open, type, click, answer. If the results are not in the view yet it must look again.
- `ticking`: the same shop with a clock, a blinking cursor and a moving picture.
- `plan`: two pages to read in one answer. The first is complete after 0.4 of the second."""

import argparse
import asyncio
import json
import statistics
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.contracts import Usage
from zoro.intelligence.generative.base import Generation
from zoro.policy.approvals import ApprovalDecision
from zoro.session import open_session, run_goal

try:
    from zoro.intelligence.generative.writing import FIRST_STEP
except ImportError:  # Before D183.
    FIRST_STEP = None

THINKS_S = 1.0
RESULTS_AFTER_S = 0.4
TICKING = """<p id=clock></p><input id=note autofocus><canvas id=film width=80 height=40></canvas>
<script>setInterval(() => clock.textContent = Date.now(), 50);
setInterval(() => note.classList.toggle('blink'), 200);
const c = film.getContext('2d'); (function draw() { c.fillRect(Math.random() * 80, 0, 2, 40);
requestAnimationFrame(draw); })();</script>"""
SHOP = """<!doctype html><title>Shop</title><h1>Shop</h1>EXTRA
<label>Search <input id=q></label><button id=go>Search</button><ul id=results></ul>
<script>go.onclick = async () => { const r = await fetch('/find?q=' + encodeURIComponent(q.value));
for (const name of await r.json()) { const li = document.createElement('li');
li.textContent = name; results.append(li); } };</script>"""


class Shop(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def do_GET(self):
        asked = urlsplit(self.path)
        kind = "text/html"
        if asked.path == "/find":
            time.sleep(RESULTS_AFTER_S)
            word = parse_qs(asked.query).get("q", [""])[0]
            body, kind = (
                json.dumps([f"{word} number {n} for {n + 3} euros" for n in (1, 2)]),
                "text/json",
            )
        elif asked.path == "/slow":
            time.sleep(RESULTS_AFTER_S)
            body = "<!doctype html><title>Page</title><p>The opening hours are 9 to 5.</p>"
        else:
            body = SHOP.replace("EXTRA", TICKING if asked.path == "/ticking" else "")
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def tool(name, **arguments):
    return {"name": name, "arguments": arguments}


class Model:
    """Reads the newest page in its request, as a model does, and knows nothing else."""

    def __init__(self, base, task):
        self.base, self.task, self.calls = base, task, 0

    async def generate(self, request):
        self.calls += 1
        data = self.decide(request.context.get("observations") or [])
        early = FIRST_STEP.get() if FIRST_STEP is not None else None
        if data["kind"] == "plan" and early is not None:
            await asyncio.sleep(THINKS_S * 0.4)
            early({"kind": "tool", "call": data["calls"][0]})
            await asyncio.sleep(THINKS_S * 0.6)
        else:
            await asyncio.sleep(THINKS_S)
        usage = Usage(provider="stand-in", model="fixed", input_tokens=1, output_tokens=1)
        return Generation(data=data, usage=usage)

    def decide(self, seen):
        text = json.dumps(seen[-1].get("data") if seen else "")
        if self.task == "plan":
            if not seen:
                pages = [tool("browser.navigate", url=f"{self.base}/slow?{n}") for n in (1, 2)]
                return {"kind": "plan", "calls": pages}
            return {"kind": "finish", "result": "Open from 9 to 5."}
        if not seen:
            page = "ticking" if self.task == "ticking" else ""
            return {"kind": "tool", "call": tool("browser.navigate", url=f"{self.base}/{page}")}
        if "lamp number 1" in text:
            return {"kind": "finish", "result": "lamp number 1 for 4 euros"}
        if self.calls > 3:
            return {"kind": "tool", "call": tool("browser.get_page_state")}
        elements = next(
            o["data"]["elements"] for o in reversed(seen) if o.get("data", {}).get("elements")
        )
        want = "Search"
        role = "textbox" if self.calls == 2 else "button"
        found = next(e["id"] for e in elements if e["name"].startswith(want) and e["role"] == role)
        if self.calls == 2:
            return {"kind": "tool", "call": tool("browser.type", element_id=found, text="lamp")}
        return {"kind": "tool", "call": tool("browser.click", element_id=found)}


async def yes(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=True)


async def one(base, task, folder):
    model = Model(base, task)

    async def provider(_):
        return model

    config = RuntimeConfig(max_iterations=12, timeout_seconds=60)
    async with open_session(
        config, model="", base_url="", api_key="", provider_factory=provider,
        artifact_root=Path(folder), headless=True,
        trusted_destinations=(base,),
    ) as session:  # fmt: skip
        state = AgentState(goal="Find a lamp in the shop and say its price.")
        began = time.perf_counter()
        await run_goal(session, state, yes)
        took = time.perf_counter() - began
    if state.status.value != "completed":
        raise SystemExit(f"{task}: {state.status} {state.failures}")
    return {
        "calls": model.calls,
        "seconds": took,
        "own": took - model.calls * THINKS_S,
        "actions": len(state.tool_calls),
        "slowest_action": max(r.elapsed_ms or 0 for r in state.tool_calls),
    }


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    runs = parser.parse_args().runs
    server = ThreadingHTTPServer(("127.0.0.1", 0), Shop)
    server.daemon_threads = True
    Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    with tempfile.TemporaryDirectory(prefix="zoro-bench-") as folder:
        for task in ("search", "ticking", "plan"):
            rows = [await one(base, task, folder) for _ in range(runs)]
            middle = {k: round(statistics.median(r[k] for r in rows), 3) for k in rows[0]}
            print(task, json.dumps(middle), flush=True)
    server.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
