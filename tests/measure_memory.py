"""Offline Phase 6.1 measurements at the history cap (no model, no network, no live resource).

    .venv\\Scripts\\python tests\\measure_memory.py [--runs 5200] [--steps 20] [--repeat 3]

Prints one JSON object. Times are wall-clock milliseconds on the machine it runs on; they are
measurements of this machine, not guarantees. tracemalloc sees Python
allocations only, not the SQLite page cache.
"""

import argparse
import asyncio
import json
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from memory_fixtures import Step, make_state, view  # noqa: E402

from zoro.memory import runs, schema  # noqa: E402
from zoro.memory.service import MemoryService  # noqa: E402

TOPICS = [
    "invoices",
    "receipts",
    "calendar",
    "weather",
    "flights",
    "recipes",
    "taxes",
    "photos",
    "notebook",
    "schedule",
    "payroll",
    "contracts",
    "drivers",
    "backup",
    "survey",
    "garden",
]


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


def make_run(index: int, steps: int):
    page = view(
        f"https://shop{index % 7}.example.com/catalog/{index}?session=abc",
        ("e1", "button", "Send order"),
        ("e2", "link", "Next page"),
        title=f"Catalog {index}",
    )
    page["text"] = "catalogue text " * 400  # About 6 KB of page text that must not be stored.
    plan = [Step("browser.navigate", {"url": f"https://shop.example.com/{index}"}, data=page)]
    plan += [Step("browser.click", {"element_id": "e1"}, data=page) for _ in range(steps - 1)]
    topic = TOPICS[index % len(TOPICS)]
    return make_state(
        f"task {index} about {topic} and {TOPICS[(index * 7) % len(TOPICS)]}",
        plan,
        answer=("answer about " + topic + " ") * 30,
    )


async def one(total: int, steps: int) -> dict:
    out: dict = {"cap": schema.MAX_RUNS, "recorded": total, "steps_per_run": steps}
    with tempfile.TemporaryDirectory(prefix="zoro-measure-memory-") as folder:
        service = await MemoryService.open(Path(folder) / "zoro-memory.db")
        prepare, record, gaps = [], [], []
        stop = False

        async def ticker():
            last = time.perf_counter()
            while not stop:
                await asyncio.sleep(0.005)
                now = time.perf_counter()
                gaps.append((now - last) * 1000)
                last = now

        watcher = asyncio.create_task(ticker())
        started = time.perf_counter()
        for index in range(total):
            state = make_run(index, steps)
            t0 = time.perf_counter()
            runs.prepare_run(state, None)
            prepare.append((time.perf_counter() - t0) * 1000)
            t1 = time.perf_counter()
            await service.record_run(state)
            record.append((time.perf_counter() - t1) * 1000)
        out["record_total_s"] = round(time.perf_counter() - started, 2)
        stop = True
        await watcher
        out["prepare_on_loop"] = summary(prepare)
        out["record_await"] = summary(record)
        out["record_when_full"] = summary(record[schema.MAX_RUNS :] or record[-200:])
        out["loop_gap_during_recording_ms"] = {
            "median": round(statistics.median(gaps), 2),
            "p99": round(percentile(gaps, 0.99), 2),
            "max": round(max(gaps), 2),
        }

        tracemalloc.start()
        queries = {"rare": "task 4999", "common": "invoices", "three": "invoices receipts task"}
        for label, query in queries.items():
            times = []
            for _ in range(30):
                t0 = time.perf_counter()
                await service.search_runs(query)
                times.append((time.perf_counter() - t0) * 1000)
            out[f"search_{label}"] = summary(times)
        times = []
        for _ in range(30):
            t0 = time.perf_counter()
            await service.list_runs()
            times.append((time.perf_counter() - t0) * 1000)
        out["list_first_page"] = summary(times)
        deep = (await service.list_runs())["runs"]
        before = None
        for _ in range(100):  # 100 pages = 2,500 rows deep
            page = await service.list_runs(before=before)
            before = page["next_before"]
            if before is None:
                break
        times = []
        for _ in range(30):
            t0 = time.perf_counter()
            await service.list_runs(before=before)
            times.append((time.perf_counter() - t0) * 1000)
        out["list_deep_page"] = summary(times)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        out["python_peak_kib_search_and_list"] = round(peak / 1024, 1)
        out["first_page_rows"] = len(deep)

        ids = [r["id"] for r in (await service.list_runs())["runs"]]
        times = []
        for run_id in ids[:20]:
            t0 = time.perf_counter()
            await service.delete_run(run_id)
            times.append((time.perf_counter() - t0) * 1000)
        out["delete_one_with_index_merge"] = summary(times)

        t0 = time.perf_counter()
        await service.close()
        out["close_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        path = Path(folder) / "zoro-memory.db"
        out["db_bytes_after_close"] = path.stat().st_size
        wal = path.with_name(path.name + "-wal")
        out["wal_bytes_after_close"] = wal.stat().st_size if wal.exists() else 0
    return out


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=schema.MAX_RUNS + 200)
    parser.add_argument("--steps", type=int, default=20)
    parser.add_argument("--repeat", type=int, default=3)
    args = parser.parse_args()
    results = [await one(args.runs, args.steps) for _ in range(args.repeat)]
    print(json.dumps({"python": sys.version.split()[0], "repeats": results}, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
