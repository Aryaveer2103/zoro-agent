"""Phase 5 measurements on this machine (Windows): uv run python tests/measure_desktop.py

Prints one JSON object: worker start, observe latency (median and max of 20 on one window),
process working-set delta for the zoro-uia worker, catalog and snapshot bytes.
"""

import asyncio
import ctypes
import json
import statistics
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from test_desktop_real import ALLOW, App  # noqa: E402

from zoro.desktop.apps import AllowList  # noqa: E402
from zoro.desktop.service import DesktopController  # noqa: E402
from zoro.desktop.tools import register_desktop_tools  # noqa: E402
from zoro.tools.base import ToolCall  # noqa: E402
from zoro.tools.registry import ToolRegistry  # noqa: E402


class Counters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def memory_mib() -> dict[str, float]:
    psapi = ctypes.WinDLL("psapi")
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    counters = Counters(cb=ctypes.sizeof(Counters))
    psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb)
    return {
        "working_set": counters.WorkingSetSize / 2**20,
        "private": counters.PrivateUsage / 2**20,
    }


async def main() -> None:
    with tempfile.TemporaryDirectory() as folder:
        app = await asyncio.to_thread(App, Path(folder))
        try:
            before = memory_mib()
            started = time.perf_counter()
            async with DesktopController(AllowList.parse(ALLOW)) as controller:
                start_ms = (time.perf_counter() - started) * 1000
                registry = ToolRegistry()
                register_desktop_tools(registry, controller)
                windows = await controller.list_windows()
                window = next(w for w in windows.windows if w.pid == app.pid)
                timings, snapshot = [], None
                for _ in range(20):
                    begin = time.perf_counter()
                    snapshot = await controller.observe(window.id)
                    timings.append((time.perf_counter() - begin) * 1000)
                after = memory_mib()
                assert snapshot is not None
                catalog = [
                    spec.model_dump(
                        mode="json", include={"name", "description", "arguments", "risk"}
                    )
                    for spec in registry.specs()
                ]
                prepared = registry.prepare(
                    ToolCall(name="desktop.observe", arguments={"window_id": window.id})
                )
                observation = (await prepared.execute()).model_dump(mode="json")
            print(
                json.dumps(
                    {
                        "worker_start_ms": round(start_ms, 1),
                        "observe_ms_median_of_20": round(statistics.median(timings), 2),
                        "observe_ms_max_of_20": round(max(timings), 2),
                        "observe_ms_first": round(timings[0], 2),
                        "elements": len(snapshot.elements),
                        "snapshot_bytes": len(json.dumps(observation).encode()),
                        "catalog_bytes_11_tools": len(json.dumps(catalog).encode()),
                        "working_set_delta_mib": round(
                            after["working_set"] - before["working_set"], 1
                        ),
                        "private_delta_mib": round(after["private"] - before["private"], 1),
                    }
                )
            )
        finally:
            await asyncio.to_thread(app.close)


if __name__ == "__main__":
    asyncio.run(main())
