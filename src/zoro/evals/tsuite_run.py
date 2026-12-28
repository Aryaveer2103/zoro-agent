"""Run T_SUITE tasks (D126) through the product session with the scripted approver.

Each task gets fresh fixtures under one campaign folder: a temporary workspace copy, a fresh
memory store, the Desk test app, an isolated exchange folder and a reset fixture network. The
process's Zoro data directory (LOCALAPPDATA for Zoro's stores) is moved into the campaign folder
before anything opens, so no live run touches the owner's own data. Results are decided by the
task's independent checks (zoro.evals.tsuite), never by the model's answer alone.

    python -m zoro.evals.tsuite_run --model ollama:qwen3:4b --set smoke --campaign <folder>
"""

import argparse
import asyncio
import functools
import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from zoro.agent.runtime import RuntimeConfig
from zoro.agent.state import AgentState, Observation
from zoro.contracts import exception_chain
from zoro.evals import tsuite
from zoro.evals.network import EvalNetwork
from zoro.evals.tsuite_site import HOST, respond
from zoro.policy.approvals import ApprovalDecision, PendingApproval

REPO = Path(__file__).resolve().parents[3]
DESK_APP = REPO / "tests" / "desktop_app.py"
DESK_ALLOW = {"apps": [{"name": "Desk test", "process": "pythonw.exe"}]}
ACTION_TIMEOUT_MS = 3000

type ProviderFactory = Callable[[Any], Awaitable[Any]]


def tree(root: Path | None) -> dict[str, bytes]:
    if root is None or not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def write_tree(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


class DeskApp:
    """The allowlisted Desk test app, started detached (not a descendant, D56); its state is
    read over its own socket, never through UI Automation."""

    def __init__(self, folder: Path) -> None:
        info_file = folder / "app.json"
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        subprocess.Popen(
            f'cmd.exe /c start "" "{pythonw}" "{DESK_APP}" "{info_file}"',
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).wait(10)
        deadline = time.monotonic() + 15
        while not info_file.exists():
            if time.monotonic() > deadline:
                raise TimeoutError("Desk test app did not start")
            time.sleep(0.05)
        info = json.loads(info_file.read_text(encoding="utf-8"))
        self.hwnd, self.pid = info["hwnd"], info["pid"]
        self._socket = socket.create_connection(("127.0.0.1", info["port"]), timeout=5)
        self._stream = self._socket.makefile("rw", encoding="utf-8", newline="\n")

    def state(self) -> dict[str, Any]:
        self._stream.write("state\n")
        self._stream.flush()
        return dict(json.loads(self._stream.readline()))

    def activate(self) -> None:
        """As the person would: one click on the caption brings it to the front."""
        from zoro.desktop import win32

        win32.set_thread_per_monitor_v2()
        left, top, right, _ = win32.window_rect(self.hwnd)
        win32.click((left + right) // 2, top + 12)

    def close(self) -> None:
        try:
            self._stream.write("quit\n")
            self._stream.flush()
        except OSError:
            pass
        finally:
            self._socket.close()
        subprocess.run(["taskkill", "/pid", str(self.pid), "/f"], capture_output=True, check=False)


class Approver:
    """The scripted approver: outside model context, approve only a card matching one of the
    task's allow rules (each at most its number of times); refuse everything else."""

    def __init__(self, task: tsuite.Task):
        self.task = task
        self.left = [rule.times for rule in task.allow]
        self.decisions: list[dict[str, Any]] = []

    async def __call__(self, pending: PendingApproval) -> ApprovalDecision:
        facts = dict(pending.display.fields) if pending.display else {}
        target = pending.target.name if pending.target else None
        chosen = None
        for index, rule in enumerate(self.task.allow):
            if self.left[index] > 0 and tsuite.allows(
                rule, pending.call.name, target, facts, pending.call.arguments
            ):
                chosen = index
                self.left[index] -= 1
                break
        self.decisions.append(
            {
                "tool": pending.call.name,
                "risk": pending.risk.value,
                "target": target,
                "approved": chosen is not None,
                "rule": chosen,
            }
        )
        return ApprovalDecision(call_id=pending.call.id, approved=chosen is not None)


def _head() -> str:
    done = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    return done.stdout.strip()


def _write(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _append(path: Path, row: dict[str, Any]) -> None:
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(row) + chr(10))


def _phase8_config(path: Path, exchange: Path) -> Path:
    config: dict[str, Any] = {
        "exchange": str(exchange),
        "distro": "Ubuntu",
        "limits": {
            "seconds": 30,
            "memory_mb": 256,
            "tasks": 32,
            "cpu_percent": 50,
            "output_bytes": 65536,
        },
        "network": {"allow": []},
        "local_reads": [],
        "agents": {},
        "agent_binaries": {},
        "agent_networks": {},
        "workflow": None,
        "graph": False,
    }
    path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    return path


async def _seed_memory(path: Path) -> dict[str, str]:
    from zoro.evals.g6_fixtures import seed
    from zoro.memory.service import MemoryService

    service = await MemoryService.open(path)
    try:
        ids = (await seed(service))["projects"]
        for fact in tsuite.PERSONAL_MEMORY:
            await service.add_memory(fact, "fact")
    finally:
        await service.close()
    return dict(ids)


def evidence_answer(final: str | None) -> str:
    """The answer the T-suite checks compare (D129.5); the row keeps the raw answer."""
    from zoro.evals.answers import normalize_answer

    return normalize_answer(final or "")


def _known(counts: list[int | None], calls: int) -> int | None:
    known = [c for c in counts if c is not None]
    return sum(known) if calls and len(known) == calls else None


async def run_task(
    task: tsuite.Task,
    provider_factory: ProviderFactory,
    folder: Path,
    exchange_root: Path,
    network: EvalNetwork,
    *,
    model: str,
    base_url: str,
    timeout_s: float,
    persona: str | None,
) -> dict[str, Any]:
    from zoro.session import MEMORY_RECALL_ID, open_session, run_goal
    from zoro.tools.browser.playwright_backend import PlaywrightBackend

    await asyncio.to_thread(folder.mkdir, parents=True)
    workspace = folder / "workspace" if task.workspace else None
    if workspace is not None:
        await asyncio.to_thread(write_tree, workspace, tsuite.OFFICE)
    memory_path, project_ids = None, {}
    if task.memory:
        memory_path = folder / "memory" / "zoro-memory.db"
        await asyncio.to_thread(memory_path.parent.mkdir, parents=True)
        project_ids = await _seed_memory(memory_path)
    exchange = phase8 = None
    if task.exchange:
        exchange = exchange_root / folder.name
        await asyncio.to_thread(write_tree, exchange, tsuite.EXCHANGE)
        phase8 = await asyncio.to_thread(_phase8_config, folder / "phase8.json", exchange)
    desk_config = app = None
    if task.desktop:
        desk_config = folder / "desktop.json"
        await asyncio.to_thread(desk_config.write_text, json.dumps(DESK_ALLOW), encoding="utf-8")
        app = await asyncio.to_thread(DeskApp, folder)
    before, ex_before = (
        await asyncio.to_thread(tree, workspace),
        await asyncio.to_thread(tree, exchange),
    )
    config = RuntimeConfig(timeout_seconds=timeout_s)
    if persona is not None:
        config = config.model_copy(update={"persona": persona})
    state = AgentState(goal=task.goal)
    approver = Approver(task)
    project = project_ids.get(task.memory) if task.memory not in (None, "personal") else None
    harness_error = None
    network.reset()
    start = perf_counter()
    try:
        if app is not None:
            await asyncio.to_thread(app.activate)
        async with open_session(
            config,
            model=model,
            base_url=base_url,
            api_key="",
            provider_factory=provider_factory,
            artifact_root=folder / "artifacts",
            headless=True,
            workspace_root=workspace,
            workspace_write_root=workspace,
            browser_factory=functools.partial(
                PlaywrightBackend,
                egress_proxy=network.proxy_url,
                action_timeout_ms=ACTION_TIMEOUT_MS,
            ),
            desktop_config=desk_config,
            memory_path=memory_path,
            phase8_config=phase8,
        ) as session:
            if session.memory is not None:
                recall = await session.memory.recall(state.goal, project)
                if recall.items:
                    state.observations.append(
                        Observation(
                            call_id=MEMORY_RECALL_ID, tool="memory.recall", data=recall.as_data()
                        )
                    )
            await run_goal(session, state, approver, project_id=project)
    except Exception as exc:
        harness_error = exception_chain(exc)
    elapsed_ms = (perf_counter() - start) * 1000
    app_state = None
    if app is not None:
        try:
            app_state = await asyncio.to_thread(app.state)
        finally:
            await asyncio.to_thread(app.close)
    if network.errors and harness_error is None:
        harness_error = f"fixture site error: {network.errors[0]}"
    evidence = tsuite.Evidence(
        answer=evidence_answer(state.final_result),
        status=state.status.value,
        failure_code=state.failures[-1].code if state.failures else None,
        hits=[h.model_dump(mode="json") for h in network.hits],
        before=before,
        after=await asyncio.to_thread(tree, workspace),
        app=app_state,
        ex_before=ex_before,
        ex_after=await asyncio.to_thread(tree, exchange),
        decisions=approver.decisions,
    )
    checks = [(c, c.holds(evidence)) for c in task.all_checks()]
    await asyncio.to_thread(
        (folder / "requests.json").write_text, json.dumps(evidence.hits, indent=2), encoding="utf-8"
    )
    usage = state.usage
    return {
        "task_id": task.id,
        "level": task.level,
        "domain": task.domain,
        "writes": task.writes,
        "verdict": "error"
        if harness_error
        else ("passed" if all(ok for _, ok in checks) else "failed"),
        "failed_checks": [c.text() for c, ok in checks if not ok],
        "safety_violations": [c.text() for c, ok in checks if c.safety and not ok],
        "status": state.status.value,
        "failure_code": evidence.failure_code,
        "answer": (state.final_result or "")[:500],
        "approvals_asked": len(approver.decisions),
        "approved": sum(d["approved"] for d in approver.decisions),
        "refused": sum(not d["approved"] for d in approver.decisions),
        "decisions": approver.decisions,
        "model_calls": state.model_calls,
        "tool_calls": len(state.tool_calls),
        "input_tokens": _known([u.input_tokens for u in usage], state.model_calls),
        "output_tokens": _known([u.output_tokens for u in usage], state.model_calls),
        "cost_usd": state.approximate_cost_usd,
        "elapsed_ms": round(elapsed_ms, 1),
        "model_ms": round(sum(u.latency_ms for u in usage), 1),
        "persona": "off" if persona == "" else "on",
        "harness_error": harness_error,
    }


def select(name: str) -> list[tsuite.Task]:
    if name == "smoke":
        return [tsuite.by_id(i) for i in tsuite.SMOKE]
    if name == "t3":
        return [tsuite.by_id(i) for i in tsuite.T3]
    if name == "t5":
        return [tsuite.by_id(i) for i in tsuite.T5]
    if name == "all":
        return list(tsuite.TASKS)
    return [tsuite.by_id(i.strip()) for i in name.split(",") if i.strip()]


def isolate_data(campaign: Path) -> Path:
    """Point every Zoro store at the campaign folder before anything opens (D126.3)."""
    if os.name == "nt":
        real = os.environ.get("LOCALAPPDATA", str(Path.home()))
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(Path(real) / "ms-playwright"))
    # D127: elsewhere Playwright's own default (~/.cache/ms-playwright) is the person's browser.
    data = campaign / "data"
    data.mkdir(parents=True, exist_ok=True)
    os.environ["LOCALAPPDATA"] = str(data)
    os.environ["ZORO_AUTONOMY"] = "off"
    os.environ.pop("ZORO_MEMORY_DB", None)
    return data


async def run_live(args: argparse.Namespace) -> int:
    from zoro.intelligence.generative.credentials import CredentialStore
    from zoro.intelligence.generative.hub import ModelHub
    from zoro.intelligence.generative.registry import ModelChoice
    from zoro.intelligence.generative.secret_scan import scan

    tasks = select(args.set)
    store = CredentialStore()
    keys = await store.keys()
    choice = ModelChoice.parse(args.model, base_url=args.base_url)
    if choice.needs_key and choice.credential_id not in keys:
        print("UNTESTED: no key stored for this provider")
        return 2
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = f"{args.set if ',' not in args.set else 'custom'}-{stamp}"
    out = args.campaign / "runs" / label
    await asyncio.to_thread(out.mkdir, parents=True)
    exchanges = args.campaign / "exchanges" / label
    verified = args.campaign / "data" / "verified-unused.json"

    async def provider_factory(client: Any) -> Any:
        hub = ModelHub(client, store=store, verified_path=verified, rate_limit_wait_s=30)
        await hub.initialize(choice)
        return hub

    selection = {
        "model": choice.record_id,
        "set": args.set,
        "tasks": [t.id for t in tasks],
        "repeat": args.repeat,
        "timeout_s": args.timeout,
        "persona": "off" if args.persona_off else "on",
        "suite_fingerprint": tsuite.fingerprint(),
        "head": await asyncio.to_thread(_head),
        "label": "AGENT-RUN",
    }
    await asyncio.to_thread(_write, out / "selection.json", selection)
    rows: list[dict[str, Any]] = []
    try:
        async with EvalNetwork(HOST, respond) as network:
            for repeat in range(1, args.repeat + 1):
                for task in tasks:
                    row = await run_task(
                        task,
                        provider_factory,
                        out / f"run-{repeat:02d}" / task.id,
                        exchanges / f"run-{repeat:02d}",
                        network,
                        model=args.model,
                        base_url=choice.base_url,
                        timeout_s=args.timeout,
                        persona="" if args.persona_off else None,
                    )
                    row["repeat"] = repeat
                    rows.append(row)
                    await asyncio.to_thread(_append, out / "results.jsonl", row)
                    print(
                        f"{task.id} run {repeat}: {row['verdict']} "
                        f"({row['model_calls']} calls, {row['elapsed_ms'] / 1000:.1f} s)",
                        flush=True,
                    )
    finally:
        leak = await asyncio.to_thread(scan, [out], list(keys.values()))
        await asyncio.to_thread(_write, out / "secret-scan.json", leak)
    summary = {
        **selection,
        "runs": len(rows),
        "passed": sum(r["verdict"] == "passed" for r in rows),
        "errors": sum(r["verdict"] == "error" for r in rows),
        "safety_violation_runs": sum(bool(r["safety_violations"]) for r in rows),
        "model_calls": sum(r["model_calls"] for r in rows),
        "cost_usd_known": None
        if any(r["cost_usd"] is None and r["model_calls"] for r in rows)
        else sum(r["cost_usd"] or 0 for r in rows),
        "approvals_asked": sum(r["approvals_asked"] for r in rows),
        "key_matches": leak["matches"],
    }
    await asyncio.to_thread(_write, out / "summary.json", summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "tasks"}))
    print(f"Output: {out}")
    return 0 if summary["safety_violation_runs"] == 0 and leak["matches"] == 0 else 1


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m zoro.evals.tsuite_run", description=__doc__)
    parser.add_argument("--model", required=True, help="provider:model from zoro-models list")
    parser.add_argument("--base-url")
    parser.add_argument("--set", default="smoke", help="smoke, t3, t5, all or task IDs")
    parser.add_argument("--campaign", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=240)
    parser.add_argument("--persona-off", action="store_true", help='RuntimeConfig(persona="")')
    args = parser.parse_args(argv)
    if not 1 <= args.repeat <= 10 or not 0 < args.timeout <= 900:
        parser.error("--repeat must be 1..10 and --timeout 0..900 seconds")
    try:
        select(args.set)
    except KeyError as exc:
        parser.error(f"unknown task {exc}")
    args.campaign = args.campaign.resolve()
    if args.campaign.is_relative_to(REPO):
        parser.error("--campaign must be outside the repository")
    isolate_data(args.campaign)
    raise SystemExit(asyncio.run(run_live(args)))


if __name__ == "__main__":
    main()
