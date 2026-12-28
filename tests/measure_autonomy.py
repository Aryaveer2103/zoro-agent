"""Offline Phase 7 measurements (no model, no network, no live resource).

    .venv\\Scripts\\python tests\\measure_autonomy.py [--repeat 3] [--out FILE]

Prints one JSON object. Times are wall-clock milliseconds on the machine it runs on; they are
measurements of this machine, not guarantees. tracemalloc sees Python allocations
only. A scripted model and fake tools are used, so nothing here says anything about model quality.
"""

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from autonomy_fakes import FakeAlignment, ScriptedBrain, World, click, create, finish  # noqa: E402
from test_schedules import SCOPE, Rig, make  # noqa: E402

from zoro import approval_view  # noqa: E402
from zoro.agent.context import input_bytes  # noqa: E402
from zoro.agent.runtime import AgentRuntime  # noqa: E402
from zoro.agent.state import AgentState  # noqa: E402
from zoro.autonomy.config import GateRules  # noqa: E402
from zoro.autonomy.gate import (  # noqa: E402
    GateMode,
    GateRequest,
    ModelAlignmentProvider,
    WriteGate,
    build_action,
)
from zoro.autonomy.journal import ActionJournal, JournaledRegistry  # noqa: E402
from zoro.autonomy.observe import FolderSource, Observer, ObserveScope  # noqa: E402
from zoro.autonomy.queue import ApprovalQueue, NewItem  # noqa: E402
from zoro.intelligence.generative.base import Generation, GenerationRequest  # noqa: E402
from zoro.policy.approvals import ApprovalDecision  # noqa: E402


def percentile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))]


def summary(values: list[float]) -> dict[str, float]:
    return {
        "n": len(values),
        "median_ms": round(statistics.median(values), 3),
        "p95_ms": round(percentile(values, 0.95), 3),
        "max_ms": round(max(values), 3),
    }


async def approve(pending):
    return ApprovalDecision(call_id=pending.call.id, approved=True)


async def journal_cost(repeat: int) -> dict[str, object]:
    """Cost of one journaled write against the same write unjournaled, and the loop's worst gap."""
    plain, journaled, gaps = [], [], []
    for _ in range(repeat):
        with tempfile.TemporaryDirectory() as tmp:
            for use_journal in (False, True):
                world = World()
                store = ActionJournal(Path(tmp) / f"a{int(use_journal)}")
                steps = [create(f"f{n}.txt") for n in range(40)] + [finish()]
                state = AgentState(goal="measure")
                registry = world.registry()
                if use_journal:
                    run = await store.open_run(state)
                    registry = JournaledRegistry(registry, run, state)
                stop = asyncio.Event()
                worst = 0.0

                async def heartbeat(stop: asyncio.Event) -> None:
                    nonlocal worst
                    last = time.perf_counter()
                    while not stop.is_set():
                        await asyncio.sleep(0.001)
                        now = time.perf_counter()
                        worst = max(worst, now - last)
                        last = now

                beat = asyncio.create_task(heartbeat(stop))
                from zoro.agent.runtime import RuntimeConfig

                runtime = AgentRuntime(
                    ScriptedBrain(*steps),
                    registry,
                    approval=approve,
                    config=RuntimeConfig(max_iterations=60),
                )
                started = time.perf_counter()
                await runtime.run(state)
                elapsed = (time.perf_counter() - started) * 1000 / 40
                stop.set()
                await beat
                (journaled if use_journal else plain).append(elapsed)
                if use_journal:
                    gaps.append(worst * 1000)
                    await run.end(state.status)
                await store.close()
    return {
        "per_write_without_journal_ms": round(statistics.median(plain), 3),
        "per_write_with_journal_ms": round(statistics.median(journaled), 3),
        "journal_added_per_write_ms": round(
            statistics.median(journaled) - statistics.median(plain), 3
        ),
        "worst_event_loop_gap_ms": round(max(gaps), 3),
        "note": "40 writes per run, one intent and one done fsync each; fake tool, scripted brain",
    }


async def intent_latency(count: int) -> dict[str, float]:
    with tempfile.TemporaryDirectory() as tmp:
        store = ActionJournal(Path(tmp) / "a")
        state = AgentState(goal="measure")
        run = await store.open_run(state)
        times = []
        for n in range(count):
            started = time.perf_counter()
            await run.intent(f"a{n}", f"a{n}")
            times.append((time.perf_counter() - started) * 1000)
        await store.close()
    return summary(times)


async def gate_request_size() -> dict[str, int]:
    pending = click("Close account")
    action = build_action(pending, approval_view.build(pending))
    request = GateRequest(goal="What is the date of my most recent order?", action=action)
    captured: list[GenerationRequest] = []

    class Spy:
        async def generate(self, request: GenerationRequest) -> Generation:
            captured.append(request)
            return Generation(data={"kind": "finish", "result": "no objection"})

    await ModelAlignmentProvider(lambda: Spy()).judge(request)  # type: ignore[arg-type,return-value]
    sent = captured[0]
    return {
        "request_json_bytes": len(request.model_dump_json().encode()),
        "provider_input_bytes": input_bytes(sent),
        "brain_input_budget_bytes": 24000,
    }


async def scheduler_cost(repeat: int) -> dict[str, object]:
    ticks, claims = [], []
    for _ in range(repeat):
        with tempfile.TemporaryDirectory() as tmp:
            rig = Rig(Path(tmp))
            doc = await rig.store.load()
            doc.scopes[SCOPE.name] = SCOPE
            for n in range(20):
                doc.schedules.append(make(every_s=3600, id=f"{n:032x}", name=f"S{n}"))
            await rig.store.save(doc)
            for _ in range(10):
                started = time.perf_counter()
                await rig.scheduler.tick()
                ticks.append((time.perf_counter() - started) * 1000)
            for n in range(200):
                started = time.perf_counter()
                await rig.ledger.claim(f"k{n}", "a" * 32, rig.clock())
                claims.append((time.perf_counter() - started) * 1000)
            await rig.close()
    return {"tick_20_schedules_idle": summary(ticks), "ledger_claim": summary(claims)}


async def queue_cost(repeat: int) -> dict[str, object]:
    adds = []
    for _ in range(repeat):
        with tempfile.TemporaryDirectory() as tmp:
            queue = ApprovalQueue(Path(tmp) / "q.jsonl")
            for n in range(100):
                item = NewItem(
                    key=f"k{n}",
                    schedule_id="a" * 32,
                    schedule_name="n",
                    run_id="r",
                    tool="workspace.create",
                    risk="local_write",
                    summary="{}",
                    resumable=True,
                    why=None,
                    args={"path": f"{n}.txt", "content": "x" * 200},
                    target=None,
                    page=None,
                )
                started = time.perf_counter()
                await queue.add(item)
                adds.append((time.perf_counter() - started) * 1000)
            await queue.close()
    return {"add_to_a_queue_growing_to_100": summary(adds)}


def observation_cost(repeat: int) -> dict[str, object]:
    polls, memory = [], 0
    for _ in range(repeat):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "w"
            folder.mkdir()
            for n in range(500):
                (folder / f"f{n}.txt").write_text("x")
            source = FolderSource([str(folder)])
            source.baseline()
            for _ in range(10):
                started = time.perf_counter()
                source.poll()
                polls.append((time.perf_counter() - started) * 1000)
    tracemalloc.start()
    observer = Observer(now=lambda: datetime(2026, 10, 15, 9, 0, tzinfo=UTC))
    observer.start(ObserveScope(folders=["C:\\Work"], apps=[]))
    for n in range(1000):
        observer.accept("file", "C:\\Work", f"file-{n}.txt")
    memory = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return {
        "folder_poll_500_entries": summary(polls),
        "records_kept": len(observer.records()),
        "python_peak_bytes_for_1000_accepts": memory,
    }


async def gate_review_cost(repeat: int) -> dict[str, object]:
    times = []
    for _ in range(repeat * 50):
        gate = WriteGate(GateMode.ENFORCING, GateRules(), FakeAlignment())
        pending = click("Save")
        started = time.perf_counter()
        await gate.review("t", "goal", pending, site="shop.example.com")
        times.append((time.perf_counter() - started) * 1000)
    return {"review_with_an_instant_check": summary(times)}


async def main_async(repeat: int) -> dict[str, object]:
    return {
        "machine": {"cpu_count": os.cpu_count(), "python": sys.version.split()[0]},
        "repeat": repeat,
        "journal": await journal_cost(repeat),
        "intent_fsync_latency": await intent_latency(200),
        "gate_request_size": await gate_request_size(),
        "gate_review_overhead": await gate_review_cost(repeat),
        "scheduler": await scheduler_cost(repeat),
        "queue": await queue_cost(repeat),
        "observation": observation_cost(repeat),
        "limitations": [
            "fake tools and a scripted brain: no model, network or browser time is included",
            "fsync cost depends on this disk; it is not a power-loss measurement",
            "no live resource was used",
        ],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(main_async(args.repeat))
    text = json.dumps(result, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
