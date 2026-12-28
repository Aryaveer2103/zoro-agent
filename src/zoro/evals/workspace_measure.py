"""Fixed local workload: 200 read/list calls and RSS across 1,000 further reads."""

import argparse
import asyncio
import ctypes
import gc
import hashlib
import json
import statistics
from ctypes import wintypes as w
from pathlib import Path
from time import perf_counter

from zoro.evals.tasks import suite_fingerprint
from zoro.policy.approvals import ApprovalDecision, Outcome, PolicyEngine
from zoro.tools.base import ToolCall
from zoro.tools.browser.tools import register_browser_tools
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace import windows
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.contracts import MAX_OBSERVATION_BYTES, observation_bytes
from zoro.tools.workspace.tools import register_workspace_create, register_workspace_tools
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

MAX_CATALOG_BYTES = 4165  # Measured eleven-tool projection; not the admission margin.


async def measure_creates(root: Path) -> dict[str, object]:
    """Twenty unique creates with fixed, scripted exact-call approvals; no model or artifacts."""
    values = []
    async with await WorkspaceWriteCapability.open(root) as writer:
        registry = ToolRegistry()
        register_workspace_create(registry, writer)
        for index in range(20):
            path = f"measured-{index}.txt"
            request = ToolCall(
                name="workspace.create", arguments={"path": path, "content": "fact\n"}
            )
            started = perf_counter()
            prepared = registry.prepare(request)
            fields = dict(prepared.approval_display.fields) if prepared.approval_display else {}
            if (
                PolicyEngine().evaluate(prepared.spec.risk) != Outcome.ASK_USER
                or fields.get("Path") != path
                or fields.get("Bytes") != "5"
            ):
                raise ValueError("Measurement approval differs from the exact scripted create")
            decision = ApprovalDecision(call_id=request.id, approved=True)
            if decision.call_id != request.id or not decision.approved:
                raise ValueError("Measurement create lacks exact-call approval")
            result = await prepared.execute()
            values.append((perf_counter() - started) * 1000)
            if observation_bytes(request.id, request.name, result) > MAX_OBSERVATION_BYTES:
                raise ValueError("Create receipt exceeds observation bound")
            actual = await asyncio.to_thread((root / path).read_bytes)
            if (
                actual != b"fact\n"
                or result.model_dump().get("content_sha256") != hashlib.sha256(actual).hexdigest()
            ):
                raise ValueError("Measured create differs from the scripted bytes")
            await asyncio.to_thread(probe, root / path)
    await asyncio.to_thread(probe, root)
    return {"calls": 20, "median_ms": statistics.median(values), "max_ms": max(values)}


def setup(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "inventory").mkdir()
    (root / "notes.txt").write_bytes(("Aé\n" * 8000).encode())
    for index in range(8):
        (root / "inventory" / f"entry-{index}.txt").write_bytes(b"item\n")


class _Memory(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD),
        ("faults", w.DWORD),
        ("peak_rss", ctypes.c_size_t),
        ("rss", ctypes.c_size_t),
        ("peak_paged", ctypes.c_size_t),
        ("paged", ctypes.c_size_t),
        ("peak_nonpaged", ctypes.c_size_t),
        ("nonpaged", ctypes.c_size_t),
        ("pagefile", ctypes.c_size_t),
        ("peak_pagefile", ctypes.c_size_t),
        ("private", ctypes.c_size_t),
    ]


def memory() -> tuple[int, int]:
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetCurrentProcess.restype = w.HANDLE
    api.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD]
    api.GetProcessHandleCount.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    value = _Memory()
    value.cb = ctypes.sizeof(value)
    handles = w.DWORD()
    process = api.GetCurrentProcess()
    if not api.K32GetProcessMemoryInfo(
        process, ctypes.byref(value), value.cb
    ) or not api.GetProcessHandleCount(process, ctypes.byref(handles)):
        raise RuntimeError("Python RSS/handle measurement unavailable")
    return value.rss, handles.value


def probe(path: Path) -> None:
    handle = windows.open_handle(str(path), share=0)
    handle.close()


async def measure(output: Path) -> dict[str, object]:
    root = output / "root"
    await asyncio.to_thread(setup, root)
    async with (
        await WorkspaceCapability.open(root) as capability,
        await WorkspaceWriteCapability.open(root) as writer,
    ):
        registry = ToolRegistry()
        register_browser_tools(registry, None)  # type: ignore[arg-type]  # Catalog only, no browser calls.
        register_workspace_tools(registry, capability)
        register_workspace_create(registry, writer)
        catalog = [
            s.model_dump(mode="json", include={"name", "description", "arguments", "risk"})
            for s in registry.specs()
        ]
        catalog_bytes = len(json.dumps(catalog).encode())
        maximum = 0

        async def call(name: str) -> float:
            nonlocal maximum
            path = "notes.txt" if name == "workspace.read" else "inventory"
            request = ToolCall(name=name, arguments={"path": path})
            started = perf_counter()
            result = await registry.prepare(request).execute()
            wall_ms = (perf_counter() - started) * 1000
            maximum = max(maximum, observation_bytes(request.id, name, result))
            await asyncio.to_thread(probe, root / path)
            return wall_ms

        await call("workspace.read")
        await call("workspace.list")
        timings = {}
        for name in ("workspace.read", "workspace.list"):
            values = [await call(name) for _ in range(200)]  # Exactly 200 bounded numeric records.
            timings[name] = {
                "calls": 200,
                "median_ms": statistics.median(values),
                "max_ms": max(values),
                "wall_ms": values,
            }
        await asyncio.to_thread(gc.collect)
        before, handles_before = await asyncio.to_thread(memory)
        for _ in range(1000):
            await call("workspace.read")
        await asyncio.to_thread(gc.collect)
        after, handles_after = await asyncio.to_thread(memory)
    await asyncio.to_thread(probe, root)
    timings["workspace.create"] = await measure_creates(root)
    if (
        len(catalog) != 11
        or catalog_bytes > MAX_CATALOG_BYTES
        or maximum > MAX_OBSERVATION_BYTES
        or handles_before != handles_after
    ):
        raise ValueError("Workspace measurement bound or handle-release check failed")
    result = {
        "alpha1_fingerprint": suite_fingerprint(),
        "catalog_tools": len(catalog),
        "catalog_bytes": catalog_bytes,
        "largest_observation_bytes": maximum,
        "timings": timings,
        "rss_reads": 1000,
        "python_rss_before_bytes": before,
        "python_rss_after_bytes": after,
        "python_rss_delta_bytes": after - before,
        "handles_before": handles_before,
        "handles_after": handles_after,
        "scope": "warm Python process working set; no browser/model/server; "
        "wall time includes prepare/worker/serialization, excludes exclusive release probe",
    }
    payload = json.dumps(result, indent=2)
    if len(payload.encode()) > 65536:
        raise ValueError("Measurement artifact exceeds fixed 64 KiB cap")
    await asyncio.to_thread((output / "measurements.json").write_text, payload, encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output = args.output.resolve()
    args.output.mkdir(parents=True, exist_ok=False)
    result = asyncio.run(measure(args.output))
    print(json.dumps({key: value for key, value in result.items() if key != "timings"}, indent=2))
    timings = result["timings"]
    if isinstance(timings, dict):
        for name, timing in timings.items():
            if isinstance(timing, dict):
                print(name, {key: value for key, value in timing.items() if key != "wall_ms"})


if __name__ == "__main__":
    main()
