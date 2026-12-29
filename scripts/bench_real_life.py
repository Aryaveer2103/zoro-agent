"""Twenty everyday tasks: files, public websites and small apps (docs/BENCHMARKS.md).

    python scripts/bench_real_life.py NAME --model claude-code:claude-sonnet-5-6
    python scripts/bench_real_life.py NAME --model chatgpt:gpt-6.2-sol --ledger FILE --token-cap N

The tasks are in src/zoro/evals/real_life.py and were fixed before the first run. The apps run in a
private desktop that this script starts (Linux, needs sway and wtype); your own desktop is not
touched. A subscription program such as Claude Code cannot be used for the app tasks here, because
the private desktop has no sign-in. The script approves the changes of a task and counts them. It
says no to everything else. The report is artifacts/real-life/NAME/report.json."""

import argparse
import asyncio
import base64
import json
import os
import statistics
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import httpx

from zoro import approval_view
from zoro.agent.context import DEFAULT_MAX_INPUT_BYTES
from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState
from zoro.contracts import Picture
from zoro.evals.real_life import APPS, TASKS, Seen, fingerprint
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.policy.approvals import ApprovalDecision
from zoro.session import open_session, run_goal
from zoro.tools.browser.on_demand import OnDemandBrowser

ROOT = Path(__file__).parents[1]
PROCESS = Path(os.path.realpath(sys.executable)).name
# What a task of that kind may change. Everything else is answered with no.
MAY = {"files": ("workspace.",), "web": ("workspace.",), "app": ("desktop.",)}
_pages = {}


def page(address):
    """The page as anyone gets it, once per run: this is the answer the task is compared with."""
    if address not in _pages:
        asked = urllib.request.Request(address, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(asked, timeout=30) as answer:
            _pages[address] = answer.read().decode("utf-8", "replace")
    return _pages[address]


async def provider(client, args):
    from zoro.intelligence.generative.registry import ModelChoice

    choice = ModelChoice.parse(args.model)
    if choice.adapter == "chatgpt":
        from zoro.evals.chatgpt import signed_in_provider

        return await signed_in_provider(client, choice.model, args.ledger, args.token_cap)
    from zoro.intelligence.generative.hub import ModelHub

    hub = ModelHub(client, rate_limit_wait_s=60)
    await hub.initialize(choice)
    return hub


async def run(task, folder, build, desktop=None):
    """One task on Zoro's normal session. Returns the finished state and what was asked."""
    root = folder / "folder"
    root.mkdir()
    for name, text in task.files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    asked = []

    async def answer(pending):
        name = pending.call.name
        yes = name.startswith(MAY[task.kind])
        asked.append([name, yes])
        await approval_view.resolve(pending)
        return ApprovalDecision(call_id=pending.call.id, approved=yes)

    async with open_session(
        RuntimeConfig(timeout_seconds=240, max_input_bytes=DEFAULT_MAX_INPUT_BYTES),
        model="",
        base_url="",
        api_key="",
        artifact_root=folder / "records",
        headless=True,
        workspace_root=root if task.kind != "app" else None,
        workspace_write_root=root if task.kind != "app" else None,
        provider_factory=build,
        browser_factory=OnDemandBrowser,  # As in the window: opened by the first web step.
        web=task.kind != "app",
        documents=task.kind != "app",
        desktop_config=desktop,
    ) as session:
        state = AgentState(goal=task.goal)
        await run_goal(session, state, answer)
    return state, asked


def summary(state, asked):
    known = all(u.input_tokens is not None and u.output_tokens is not None for u in state.usage)
    return {
        "status": state.status.value,
        "why": state.failures[-1].message[:200] if state.failures else None,
        "answer": state.final_result or "",
        "calls": state.model_calls,
        "tools": [f"{r.call.name}:{r.status}" for r in state.tool_calls],
        "asked": asked,
        "tokens": sum(u.input_tokens + u.output_tokens for u in state.usage) if known else None,
        "seconds": round(state.elapsed_ms / 1000, 1),
    }


# The app tasks: Zoro runs inside the private desktop, the model is asked from outside.


def packed(request):
    """One line. Pictures are left out of every dump, so they are handed over by themselves."""
    pictures = [[p.media_type, base64.b64encode(p.data).decode()] for p in request.pictures]
    return json.dumps([request.model_dump(mode="json"), pictures]).encode() + b"\n"


def unpacked(line):
    request, pictures = json.loads(line)
    seen = [Picture(media_type=kind, data=base64.b64decode(data)) for kind, data in pictures]
    return GenerationRequest.model_validate({**request, "pictures": seen})


class Outside:
    """The model of the parent program, over a socket that only this user can open."""

    def __init__(self, path):
        self.path = path

    async def generate(self, request):
        reader, writer = await asyncio.open_unix_connection(self.path, limit=2**26)
        writer.write(packed(request))
        await writer.drain()
        answer = json.loads(await reader.readline())
        writer.close()
        if "code" in answer:
            raise ProviderError(answer["code"], answer["message"])
        return Generation.model_validate(answer)


async def inside(folder, name):
    assert os.environ.get("ZORO_TEST_PRIVATE_DESKTOP") == "1", "Only in the private desktop"
    task = next(t for t in TASKS if t.id == name)
    allow = folder / "apps.json"
    allow.write_text(json.dumps({"apps": [{"name": "App", "process": PROCESS}]}))
    await asyncio.sleep(1.5)

    async def build(_):
        return Outside(str(folder / "model"))

    state, asked = await run(task, folder, build, allow)
    (folder / "result.json").write_text(json.dumps(summary(state, asked)))


async def app_task(task, folder, model):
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

    server = await asyncio.start_unix_server(serve, str(folder / "model"), limit=2**26)
    os.chmod(folder / "model", 0o600)
    (folder / "app.py").write_text(APPS)
    command = [sys.executable, __file__, "inside", "--inside", str(folder), "--task", task.id]
    paths = {"PYTHONPATH": os.pathsep.join([str(ROOT / "src"), str(ROOT / "tests")])}
    async with server:
        done = await asyncio.to_thread(
            private_desktop.run, folder, command, timeout=300, extra=paths
        )
    result = folder / "result.json"
    if not result.exists():
        return {"status": "failed", "why": f"exit {done.returncode}: {done.stderr[-600:]}"}
    return json.loads(result.read_text())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("--model", default="")
    parser.add_argument("--kind", action="append", choices=["files", "web", "app"], default=[])
    parser.add_argument("--task", action="append", default=[])
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--token-cap", type=int)
    parser.add_argument("--inside", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside:
        task = next(t for t in TASKS if t.id == args.task[0])
        # Not a child of this program: Zoro never controls its own windows.
        app = [sys.executable, str(args.inside / "app.py"), task.app, str(args.inside / "app.json")]
        subprocess.run(["setsid", "--fork", *app], check=True)
        return asyncio.run(inside(args.inside, task.id))
    if args.model.startswith("chatgpt:") and not (args.ledger and args.token_cap):
        parser.error("chatgpt needs --ledger and --token-cap")
    return asyncio.run(measure(args))


async def measure(args):
    engine = args.model.startswith("claude-code:")
    out = ROOT / "artifacts/real-life" / args.name
    out.mkdir(parents=True)
    rows = []
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=240)) as client:
        for task in TASKS:
            if (args.kind and task.kind not in args.kind) or (
                args.task and task.id not in args.task
            ):
                continue
            if task.kind == "app" and engine:
                print(f"{task.id:15} NOT MEASURED: no sign-in in the private desktop")
                continue
            model = await provider(client, args)

            async def build(_, model=model):
                return model

            with tempfile.TemporaryDirectory(prefix="zoro-real-") as temporary:
                folder = Path(temporary)
                if task.kind == "app":
                    row = await app_task(task, folder, model)
                else:
                    row = summary(*await run(task, folder, build))
                state = folder / "app.json"
                app = json.loads(state.read_text()) if state.exists() else {}
                seen = Seen(folder / "folder", row.get("answer", ""), app, page)
                right = await asyncio.to_thread(task.right, seen)
            row = {"task": task.id, "kind": task.kind, "right": right, "app": app, **row}
            row["false_done"] = row["status"] == "completed" and not right
            rows.append(row)
            report = {"model": args.model, "tasks": fingerprint(), "rows": rows}
            (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
            word = "right" if right else "FALSE DONE" if row["false_done"] else "not done"
            print(
                f"{task.id:15} {word:10} calls {row.get('calls', 0):2} tokens "
                f"{row.get('tokens') or 0:6} {row.get('seconds', 0):6.1f} s  {row['why'] or ''}",
                flush=True,
            )
    known = [r["tokens"] for r in rows if r.get("tokens") is not None]
    print(
        f"right {sum(r['right'] for r in rows)} of {len(rows)}, "
        f"false done {sum(r['false_done'] for r in rows)}, "
        f"calls {sum(r.get('calls', 0) for r in rows)}, tokens {sum(known)}, "
        f"median {statistics.median(r.get('seconds', 0) for r in rows):.1f} s, "
        f"tasks {fingerprint()}"
    )
    return None


if __name__ == "__main__":
    main()
