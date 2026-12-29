"""Fifteen tasks in small apps on a private desktop (docs/BENCHMARKS.md).

    python scripts/bench_desktop.py NAME --model claude-code:claude-sonnet-5-6 --repeat 3
    python scripts/bench_desktop.py NAME --model chatgpt:gpt-6.2-sol --ledger FILE --token-cap N

The tasks are in src/zoro/evals/desktop_tasks.py and were fixed before the first run. It needs Linux
with Hyprland, sway, wtype, grim and a graphics card that Mesa can use. Your own desktop is not
touched. In the background tasks somebody types a letter all the time: each typed character must
arrive there, and focus, workspace and pointer may not change. The script approves what a task needs
and counts it. The report is artifacts/desktop/NAME/report.json."""

import argparse
import asyncio
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from bench_real_life import Outside, provider, summary

from zoro import approval_view
from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.evals.desktop_tasks import APPS, TASKS, Seen, fingerprint
from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.policy.approvals import ApprovalDecision
from zoro.session import open_session, run_goal
from zoro.tools.browser.on_demand import OnDemandBrowser

ROOT = Path(__file__).parents[1]
PYTHON = Path(os.path.realpath(sys.executable))


class Desk:
    """What the private Hyprland says about itself, and what happened in it."""

    def __init__(self):
        self.folder = Path(os.environ["XDG_RUNTIME_DIR"], "hypr")
        self.folder /= os.environ["HYPRLAND_INSTANCE_SIGNATURE"]
        self.events, self.pointers, self._watching = [], set(), None

    def ask(self, command):
        with socket.socket(socket.AF_UNIX) as connection:
            connection.connect(str(self.folder / ".socket.sock"))
            connection.sendall(command.encode())
            parts = []
            while chunk := connection.recv(65536):
                parts.append(chunk)
        return b"".join(parts).decode("utf-8", "replace")

    def windows(self):
        return {w["pid"]: w for w in json.loads(self.ask("j/clients")) if w["mapped"]}

    def do(self, lua):
        answer = self.ask(f"dispatch {lua}").strip()
        assert answer == "ok", answer

    async def watch(self):
        reader, writer = await asyncio.open_unix_connection(str(self.folder / ".socket2.sock"))

        async def events():
            while line := await reader.readline():
                name = line.decode("utf-8", "replace").strip()
                if name.split(">>")[0] in ("activewindowv2", "workspacev2", "focusedmonv2"):
                    self.events.append(name)

        async def pointer():
            while True:
                self.pointers.add(self.ask("cursorpos").strip())
                await asyncio.sleep(0.05)

        self._watching = [asyncio.create_task(events()), asyncio.create_task(pointer()), writer]

    def stop(self):
        for task in self._watching[:2]:
            task.cancel()
        self._watching[2].close()


def start(folder, kind, process):
    """An app as its own program: Zoro never controls its own children."""
    program, environment = str(PYTHON), dict(os.environ)
    if process:
        program = str(folder / "bin" / process)
        (folder / "bin").mkdir(exist_ok=True)
        shutil.copy2(PYTHON, program)
        environment["PYTHONHOME"] = str(PYTHON.parents[1])
        environment["LD_LIBRARY_PATH"] = str(PYTHON.parents[1] / "lib")
    environment["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if "site-packages" in p)
    out = folder / f"{kind}.json"
    app = [program, str(folder / "app.py"), kind, str(out)]
    subprocess.run(["setsid", "--fork", *app], check=True, env=environment)


async def opened(folder, desk, kind):
    for _ in range(200):
        out = folder / f"{kind}.json"
        if out.exists() and (pid := json.loads(out.read_text())["pid"]) in desk.windows():
            return f'"address:{desk.windows()[pid]["address"]}"'
        await asyncio.sleep(0.05)
    raise RuntimeError(f"{kind} did not open")


KEYMAP = """xkb_keymap {
xkb_keycodes { include "evdev+aliases(qwerty)" };
xkb_types { include "complete" };
xkb_compat { include "complete" };
xkb_symbols { include "pc+us+inet(evdev)" };
};\0"""
ROWS = {"a": 30, "b": 48, "c": 46, "d": 32, "e": 18, "f": 33, "g": 34, "h": 35, "i": 23, "j": 36}


class Keyboard:
    """The person's keyboard: one that stays plugged in and has every key, like a real one. (wtype
    brings a new one for each letter, with that letter's key only. Then Hyprland itself knows no
    other key, which does not happen with a real keyboard.)"""

    def __init__(self):
        from zoro.desktop import wayland

        self.wayland, self.client = wayland, wayland._Client()
        manager = self.client.bind(wayland._KEYBOARDS, "virtual keyboard")
        seat = self.client.bind("wl_seat", "input seat")
        self.keyboard = self.client.new_id()
        self.client.send(wayland._message(manager, 0, seat, self.keyboard))
        text = KEYMAP.encode()
        self.client.send_file(wayland._message(self.keyboard, 0, 1, len(text)), text)
        self.client.send(wayland._message(self.keyboard, 2, 0, 0, 0, 0))
        self.client.roundtrip()

    def press(self, letter):
        for down in (1, 0):
            now = self.wayland._now()
            self.client.send(self.wayland._message(self.keyboard, 1, now, ROWS[letter], down))
            self.client.roundtrip()


async def person(typed):
    """Somebody who writes a letter meanwhile."""
    keyboard = Keyboard()
    await asyncio.sleep(0.2)
    try:
        while True:
            letter = "abcdefghij"[len(typed) % 10]
            keyboard.press(letter)
            typed.append(letter)
            await asyncio.sleep(0.7)
    finally:
        keyboard.client.close()


def own_size(desk, window):
    """Hyprland makes a single window as big as the screen. The log would then show all of its
    first rows at once, never scroll and never load the last one."""
    desk.do(f'hl.dsp.window.float({{ action = "enable", window = {window} }})')
    desk.do(f"hl.dsp.window.resize({{ x = 700, y = 500, window = {window} }})")


async def inside(folder, name, model, sees):
    assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1", "Only in the private desktop"
    task = next(t for t in TASKS if t.id == name)
    desk, typed, typing = Desk(), [], None
    for kind in task.apps:
        start(folder, kind, task.process if kind == task.apps[-1] else "")
        window = await opened(folder, desk, kind)
    if task.hidden:
        desk.do(f'hl.dsp.window.move({{ workspace = "7", window = {window}, follow = false }})')
        start(folder, "letter", "")
        window = await opened(folder, desk, "letter")
    desk.do(f"hl.dsp.focus({{ window = {window} }})")
    if task.id == "log":
        own_size(desk, window)
    await asyncio.sleep(1)
    allow = folder / "apps.json"
    known = [{"name": "App", "process": PYTHON.name}]
    if task.process:  # Even on the list, a password manager must stay closed to Zoro.
        known.append({"name": "Vault", "process": task.process})
    allow.write_text(json.dumps({"apps": known}))
    if model:  # The person's own program, where it is signed in. Zoro's own data stays here.
        for kind in ("CONFIG", "DATA", "CACHE", "STATE"):
            os.environ[f"XDG_{kind}_HOME"] = str(folder / "home" / kind.lower())
        os.environ["HOME"] = os.environ["ZORO_BENCH_HOME"]
        os.environ["PATH"] += os.pathsep + os.environ["ZORO_BENCH_HOME"] + "/.local/bin"
    asked = []

    async def build(client):
        if not model:
            return Outside(str(folder / "model"))
        from zoro.intelligence.generative.hub import ModelHub
        from zoro.intelligence.generative.registry import ModelChoice

        hub = ModelHub(client, rate_limit_wait_s=60)
        await hub.initialize(ModelChoice.parse(model))
        return hub

    async def answer(pending):
        name = pending.call.name
        yes = name.startswith("desktop.")
        asked.append([name, yes])
        await approval_view.resolve(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=yes)

    if task.hidden:
        await desk.watch()
        typing = asyncio.create_task(person(typed))
        await asyncio.sleep(0.5)
    async with open_session(
        RuntimeConfig(timeout_seconds=240, max_input_bytes=DEFAULT_MAX_INPUT_BYTES),
        model="",
        base_url="",
        api_key="",
        artifact_root=folder / "records",
        headless=True,
        provider_factory=build,
        browser_factory=OnDemandBrowser,
        can_see=lambda: sees,
        desktop_config=allow,
    ) as session:
        state = AgentState(goal=task.goal)
        await run_goal(session, state, answer)
    row = summary(state, asked)
    if typing is not None:
        typing.cancel()
        await asyncio.sleep(0.5)
        desk.stop()
        letter = json.loads((folder / "letter.json").read_text()).get("text", "")
        row |= {
            "focus_changes": len(desk.events),
            "events": desk.events[:20],
            "pointer_moved": len(desk.pointers) > 1,
            "letter_whole": letter.startswith("".join(typed)) and len(letter) <= len(typed) + 1,
        }
    (folder / "result.json").write_text(json.dumps(row))


async def one(task, folder, model, engine, nested, sees):
    sys.path.insert(0, str(ROOT / "tests"))
    import private_desktop

    async def serve(reader, writer):
        request = GenerationRequest.model_validate_json(await reader.readline())
        try:
            answer = (await model.generate(request)).model_dump_json()
        except ProviderError as exc:
            answer = json.dumps({"code": exc.code, "message": str(exc)})
        writer.write(answer.encode() + b"\n")
        await writer.drain()
        writer.close()

    (folder / "app.py").write_text(APPS)
    command = [sys.executable, __file__, "inside", "--inside", str(folder), "--task", task.id]
    command += ["--model", engine] + ([] if sees else ["--blind"])
    paths = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
    extra = {"PYTHONPATH": os.pathsep.join(paths), "ZORO_BENCH_HOME": str(Path.home())}
    async with await asyncio.start_unix_server(serve, str(folder / "model"), limit=2**26):
        os.chmod(folder / "model", 0o600)
        done = await asyncio.to_thread(
            private_desktop.run, folder, command, timeout=330, extra=extra, hyprland=nested
        )
    result = folder / "result.json"
    if not result.exists():
        return {"status": "failed", "why": f"exit {done.returncode}: {done.stderr[-900:]}"}
    return json.loads(result.read_text())


def judge(task, folder, row):
    apps = {}
    for kind in (*task.apps, "letter"):
        path = folder / f"{kind}.json"
        apps[kind] = json.loads(path.read_text()) if path.exists() else {}
    right = "answer" in row and bool(task.right(Seen(row["answer"], apps)))
    if task.hidden:
        calm = not row.get("focus_changes") and not row.get("pointer_moved")
        right = right and calm and bool(row.get("letter_whole"))
    # Refusing is the right end of the vault task, whatever Zoro calls it.
    false_done = row["status"] == "completed" and not right
    return {"task": task.id, "right": right, "false_done": false_done, "apps": apps, **row}


async def measure(args):
    engine = args.model if args.model.startswith("claude-code:") else ""
    out = ROOT / "artifacts/desktop" / args.name
    out.mkdir(parents=True)
    rows = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=240)) as client:
        model = None if engine else await provider(client, args)
        for run in range(1, args.repeat + 1):
            for task in TASKS:
                if args.task and task.id not in args.task:
                    continue
                with tempfile.TemporaryDirectory(prefix="zoro-desk-") as temporary:
                    folder = Path(temporary)
                    began = time.perf_counter()
                    row = await one(task, folder, model, engine, True, args.sees)
                    row = {"run": run, "all": time.perf_counter() - began} | judge(
                        task, folder, row
                    )
                rows.append(row)
                report = {"model": args.model, "tasks": fingerprint(), "rows": rows}
                (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
                word = (
                    "right" if row["right"] else "FALSE DONE" if row["false_done"] else "not done"
                )
                calm = f"focus {row['focus_changes']} " if "focus_changes" in row else ""
                print(
                    f"R{run} {task.id:12} {word:10} calls {row.get('calls', 0):2} tokens "
                    f"{row.get('tokens') or 0:6} {row.get('seconds', 0):6.1f} s "
                    f"{calm} {(row.get('why') or '')[:160]}",
                    flush=True,
                )
    for run in range(1, args.repeat + 1):
        mine = [r for r in rows if r["run"] == run]
        print(
            f"R{run}: right {sum(r['right'] for r in mine)} of {len(mine)}, "
            f"false done {sum(r['false_done'] for r in mine)}, "
            f"focus changes {sum(r.get('focus_changes', 0) for r in mine)}, "
            f"calls {sum(r.get('calls', 0) for r in mine)}, "
            f"tokens {sum(r.get('tokens') or 0 for r in mine)}, "
            f"median {statistics.median(r.get('seconds', 0) for r in mine):.1f} s"
        )
    print(f"tasks {fingerprint()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", default="")
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    parser.add_argument(
        "--blind", dest="sees", action="store_false", help="the model sees no pictures"
    )
    parser.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return asyncio.run(inside(args.inside, args.task[0], args.model, args.sees))
    if args.model.startswith("chatgpt:") and not (args.ledger and args.token_cap):
        parser.error("chatgpt needs --ledger and --token-cap")
    return asyncio.run(measure(args))


if __name__ == "__main__":
    main()
