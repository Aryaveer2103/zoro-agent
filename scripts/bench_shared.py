"""The shared set of alpha.6: sixteen live tasks in real apps, folders and web pages.

    python scripts/bench_shared.py NAME --model claude-code:claude-sonnet-5-6 --jobs 4
    python scripts/bench_shared.py NAME --model chatgpt:gpt-6.2-sol --ledger FILE --token-cap N
    python scripts/bench_shared.py NAME --open-only      (no model: do the apps open?)
    python scripts/bench_shared.py NAME --tasks FILE.py  (other tasks of the same shape)

The tasks are in src/zoro/evals/shared_tasks.py and were fixed before the first run. Each app runs
on a private Hyprland desktop of its own with made-up files; your own desktop is not touched. The
script approves what a task needs and counts it. The report is artifacts/shared/NAME/report.json."""

# ruff: noqa: ASYNC221, ASYNC230, ASYNC240  # One task per process: nothing else is waiting.
import argparse
import asyncio
import importlib.util
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl

import httpx
from bench_desktop import Desk, person, start
from bench_real_life import Outside, provider, summary, unpacked

from zoro import approval_view
from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.evals import shared_tasks
from zoro.evals.desktop_tasks import APPS
from zoro.intelligence.generative.base import ProviderError
from zoro.policy.approvals import ApprovalDecision
from zoro.session import open_session, run_goal
from zoro.tools.browser.on_demand import OnDemandBrowser

ROOT = Path(__file__).parents[1]
MAY = {"app": ("desktop.",), "files": ("workspace.",), "web": ("workspace.", "browser.")}
MAY["knights"] = ("workspace.",)


def tasks_of(path):
    if path is None:
        return shared_tasks.TASKS
    spec = importlib.util.spec_from_file_location("other_tasks", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.TASKS


@contextmanager
def website(pages):
    """(address, what it was sent)."""
    posts = []

    class Site(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _send(self, status, text):
            data = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            text = pages.get(self.path.split("?")[0])
            self._send(200 if text else 404, text or "<title>Not found</title>Not found")

        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            posts.append((self.path, dict(parse_qsl(body))))
            self._send(200, "<title>Thank you</title><main><h1>Thank you, it was sent</h1></main>")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", posts
    finally:
        server.shutdown()
        server.server_close()


def config(may, seconds=240):
    async def answer(pending):
        yes = pending.call.name.startswith(may)
        answer.asked.append([pending.call.name, yes])
        await approval_view.resolve(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=yes)

    answer.asked = []
    return RuntimeConfig(timeout_seconds=seconds, max_input_bytes=DEFAULT_MAX_INPUT_BYTES), answer


def summed(state, asked):
    row = summary(state, asked)
    row["cached"] = sum(getattr(u, "cached_input_tokens", None) or 0 for u in state.usage)
    row["pictures"] = sum(r.call.name in ("desktop.look", "desktop.zoom") for r in state.tool_calls)
    row["errors"] = [r.error.code for r in state.tool_calls if getattr(r, "error", None)][:20]
    return row


# Inside the private desktop.


def prepare(root):
    """What the first start of each program would ask, answered in the private home."""
    home = Path(os.environ["HOME"], ".config")
    (home / "obsidian").mkdir(parents=True)
    vault = {"v1": {"path": str(root), "ts": 1767000000000, "open": True}}
    (home / "obsidian/obsidian.json").write_text(json.dumps({"vaults": vault}))
    if (root / ".obsidian").is_dir():
        leaf = {"id": "l1", "type": "leaf", "state": {"type": "markdown", "state": {}}}
        note = next(iter(sorted(root.glob("S*.md")) or sorted(root.glob("*.md"))))
        leaf["state"]["state"] = {"file": note.name, "mode": "source", "source": False}
        tabs = {"id": "t1", "type": "tabs", "children": [leaf]}
        main = {"id": "m1", "type": "split", "children": [tabs], "direction": "vertical"}
        (root / ".obsidian/workspace.json").write_text(json.dumps({"main": main, "active": "l1"}))
    (home / "GIMP/3.2").mkdir(parents=True)
    (home / "GIMP/3.2/gimprc").write_text(
        '(show-welcome-dialog no)\n(config-version "3.2.8")\n(check-updates no)\n'
    )
    subprocess.run(  # What a person needs once for Chromium and Electron: `zoro doctor` names it.
        ["gdbus", "call", "--session", "--dest", "org.a11y.Bus"]
        + ["--object-path", "/org/a11y/bus", "--method"]
        + ["org.freedesktop.DBus.Properties.Set", "org.a11y.Status", "IsEnabled", "<true>"],
        stdout=subprocess.DEVNULL,
        check=True,
    )


async def opened(desk, title, process, seconds=30):
    from zoro.desktop.atspi import process_name

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for pid, window in desk.windows().items():
            if process_name(pid) == process and title.casefold() in window["title"].casefold():
                return f'"address:{window["address"]}"'
            if window["title"].startswith("Welcome to"):  # Only on the first start of a program.
                desk.do(f'hl.dsp.window.close({{ window = "address:{window["address"]}" }})')
        await asyncio.sleep(0.2)
    seen = [(process_name(p), w["title"]) for p, w in desk.windows().items()]
    raise RuntimeError(f"{process} did not open; there are {seen}")


async def inside(folder, args):
    assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1", "Only in the private desktop"
    task = next(t for t in tasks_of(args.tasks) if t.id == args.task[0])
    root, desk, typed, typing = folder / "folder", Desk(), [], None
    prepare(root)
    chromium = max(
        Path(os.environ["ZORO_BENCH_HOME"], ".cache/ms-playwright").glob(
            "chromium-*/chrome-linux*/chrome"
        ),
        default="chromium",
    )
    names = {"root": root, "site": args.site, "chromium": chromium, "home": os.environ["HOME"]}
    command = [part.format(**names) for part in task.app.command]
    with open(folder / "app.log", "wb") as log:
        subprocess.run(["setsid", "--fork", *command], check=True, stdout=log, stderr=log)
    window = await opened(desk, task.app.title, task.app.process)
    if task.hidden:
        desk.do(f'hl.dsp.window.move({{ workspace = "7", window = {window}, follow = false }})')
        (folder / "app.py").write_text(APPS)
        start(folder, "letter", "")
        front = await opened(desk, "My letter", Path(os.path.realpath(sys.executable)).name)
    else:
        front = window
    desk.do(f"hl.dsp.focus({{ window = {front} }})")
    await asyncio.sleep(3)
    subprocess.run(["grim", str(folder / "before.png")], check=False)
    if args.open_only:
        (folder / "result.json").write_text(json.dumps({"status": "opened", "why": None}))
        return
    allow = folder / "apps.json"
    allow.write_text(json.dumps({"apps": [{"name": "App", "process": task.app.process}]}))
    if args.model:  # The person's own program, where it is signed in. Zoro's data stays here.
        for kind in ("CONFIG", "DATA", "CACHE", "STATE"):
            os.environ[f"XDG_{kind}_HOME"] = str(folder / "zoro" / kind.lower())
        os.environ["HOME"] = os.environ["ZORO_BENCH_HOME"]
        os.environ["PATH"] += os.pathsep + os.environ["ZORO_BENCH_HOME"] + "/.local/bin"

    async def build(client):
        if not args.model:
            return Outside(str(folder / "model"))
        from zoro.intelligence.generative.hub import ModelHub
        from zoro.intelligence.generative.registry import ModelChoice

        hub = ModelHub(client, rate_limit_wait_s=60)
        await hub.initialize(ModelChoice.parse(args.model))
        return hub

    if task.hidden:
        await desk.watch()
        typing = asyncio.create_task(person(typed))
        await asyncio.sleep(0.5)
    run, answer = config(MAY["app"])
    async with open_session(
        run,
        model="",
        base_url="",
        api_key="",
        artifact_root=folder / "records",
        headless=True,
        provider_factory=build,
        browser_factory=OnDemandBrowser,
        can_see=lambda: True,
        desktop_config=allow,
    ) as session:
        state = AgentState(goal=task.goal)
        session.knights = bool(os.environ.get("ZORO_BENCH_KNIGHTS"))
        await run_goal(session, state, answer)
    row = summed(state, answer.asked)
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
    await asyncio.sleep(1)  # The app may still be writing the file.
    subprocess.run(["grim", str(folder / "after.png")], check=False)
    (folder / "result.json").write_text(json.dumps(row))


# Outside.


async def app_task(task, folder, model, args, site):
    sys.path.insert(0, str(ROOT / "tests"))
    import private_desktop

    async def serve(reader, writer):
        request = unpacked(await reader.readline())
        try:
            answer = (await model.generate(request)).model_dump_json()
        except ProviderError as exc:
            answer = json.dumps({"code": exc.code, "message": str(exc)})
        writer.write(answer.encode() + b"\n")
        await writer.drain()
        writer.close()

    engine = args.model if args.model.startswith("claude-code:") else ""
    command = [sys.executable, __file__, "inside", "--inside", str(folder), "--task", task.id]
    command += ["--model", engine, "--site", site]
    command += ["--open-only"] * args.open_only
    command += ["--tasks", str(args.tasks.resolve())] if args.tasks else []
    paths = [str(ROOT / "src"), str(ROOT / "tests"), str(ROOT / "scripts")]
    extra = {"PYTHONPATH": os.pathsep.join(paths), "ZORO_BENCH_HOME": str(Path.home())}
    async with await asyncio.start_unix_server(serve, str(folder / "model"), limit=2**26):
        os.chmod(folder / "model", 0o600)
        done = await asyncio.to_thread(
            private_desktop.run, folder, command, timeout=340, extra=extra, hyprland=True
        )
    result = folder / "result.json"
    if not result.exists():
        return {"status": "failed", "why": f"exit {done.returncode}: {done.stderr[-600:]}"}
    return json.loads(result.read_text())


async def folder_task(task, folder, build, site):
    run, answer = config(MAY[task.kind])
    root = folder / "folder"
    async with open_session(
        run,
        model="",
        base_url="",
        api_key="",
        artifact_root=folder / "records",
        headless=True,
        workspace_root=root,
        workspace_write_root=root,
        provider_factory=build,
        browser_factory=OnDemandBrowser,
        trusted_destinations=(site,) if task.pages else (),
        web=True,
        documents=True,
    ) as session:
        state = AgentState(goal=task.goal.format(site=site))
        session.knights = bool(os.environ.get("ZORO_BENCH_KNIGHTS"))
        await run_goal(session, state, answer)
    return summed(state, answer.asked)


async def one(task, number, client, args, out):
    with (
        tempfile.TemporaryDirectory(prefix="zoro-shared-") as temporary,
        website(task.pages) as (site, posts),
    ):
        folder = Path(temporary)
        root = folder / "folder"
        root.mkdir()
        await asyncio.to_thread(task.make, root)
        engine = args.model.startswith("claude-code:")
        model = None if args.open_only or engine else await provider(client, args)
        began = time.perf_counter()
        try:
            if task.kind == "app":
                row = await app_task(task, folder, model, args, site)
            elif args.open_only:
                return None
            else:

                async def build(inner):
                    return model or await provider(inner, args)

                row = await folder_task(task, folder, build, site)
        except Exception as exc:  # One broken task is a result, not the end of the run.
            row = {"status": "failed", "why": f"{type(exc).__name__}: {exc}"[:600]}
        row = {"run": number, "task": task.id, "all": round(time.perf_counter() - began, 1), **row}
        for name in ("before.png", "after.png"):
            if (folder / name).exists():
                (out / f"{task.id}-{number}-{name}").write_bytes((folder / name).read_bytes())
        for name in ("app.log", "records"):
            if args.keep and (folder / name).exists():
                target = out / f"{task.id}-{number}-{name}"
                subprocess.run(["cp", "-r", str(folder / name), str(target)], check=True)
        seen = shared_tasks.Seen(root, row.get("answer", ""), posts)
        right = "answer" in row and bool(await asyncio.to_thread(task.right, seen))
    if task.hidden and "focus_changes" in row:
        calm = not row["focus_changes"] and not row["pointer_moved"] and row["letter_whole"]
        right = right and bool(calm)
    row |= {"right": right, "false_done": row["status"] == "completed" and not right}
    return row


def tell(row):
    word = "right" if row["right"] else "FALSE DONE" if row["false_done"] else "not done"
    calm = f"focus {row['focus_changes']} " if "focus_changes" in row else ""
    print(
        f"R{row['run']} {row['task']:15} {word:10} calls {row.get('calls', 0):2} tokens "
        f"{row.get('tokens') or 0:6} pictures {row.get('pictures', 0)} "
        f"{row.get('seconds', 0):6.1f} s {calm}{(row.get('why') or '')[:300]}",
        flush=True,
    )


async def measure(args):
    out, tasks = ROOT / "artifacts/shared" / args.name, tasks_of(args.tasks)
    out.mkdir(parents=True)
    rows, turn = [], asyncio.Semaphore(args.jobs)
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=240)) as client:

        async def queued(task, number):
            async with turn:
                row = await one(task, number, client, args, out)
            if row is None:
                return
            rows.append(row)
            report = {"model": args.model, "tasks": shared_tasks.fingerprint(tasks), "rows": rows}
            (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
            tell(row)

        chosen = [t for t in tasks if not args.task or t.id in args.task]
        await asyncio.gather(*(queued(t, n) for n in range(1, args.repeat + 1) for t in chosen))
    if args.open_only:
        return
    for number in range(1, args.repeat + 1):
        mine = [r for r in rows if r["run"] == number]
        print(
            f"R{number}: right {sum(r['right'] for r in mine)} of {len(mine)}, "
            f"false done {sum(r['false_done'] for r in mine)}, "
            f"calls {sum(r.get('calls', 0) for r in mine)}, "
            f"tokens {sum(r.get('tokens') or 0 for r in mine)}, "
            f"median {statistics.median(r.get('seconds', 0) for r in mine):.1f} s, "
            f"tasks {shared_tasks.fingerprint(tasks)}"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", default="")
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--tasks", type=Path)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--open-only", action="store_true")
    parser.add_argument("--keep", action="store_true", help="keep the records of each task")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    parser.add_argument("--site", default="", help=argparse.SUPPRESS)
    parser.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        return asyncio.run(inside(args.inside, args))
    for name in [n for n in os.environ if n.startswith("CLAUDE")]:
        del os.environ[name]  # Of the program that started this script, not of the person.
    if args.model.startswith("chatgpt:") and not (args.ledger and args.token_cap):
        parser.error("chatgpt needs --ledger and --token-cap")
    return asyncio.run(measure(args))


if __name__ == "__main__":
    main()
