"""The shared worker thread and file helpers of the autonomy package (D98)."""

import asyncio
import threading

import pytest

from zoro.autonomy import files


async def test_a_job_cancelled_while_queued_never_runs_and_the_worker_survives():
    worker = files.Worker("zoro-test")
    gate, ran = threading.Event(), []
    first = asyncio.create_task(worker.call(lambda: gate.wait(5)))
    await asyncio.sleep(0.05)  # the first job is running and holds the thread
    second = asyncio.create_task(worker.call(lambda: ran.append("second")))
    await asyncio.sleep(0.05)
    second.cancel()
    await asyncio.sleep(0)  # Deliver the cancellation before the thread is free again.
    gate.set()
    await first
    with pytest.raises(asyncio.CancelledError):
        await second
    assert ran == []
    assert await worker.call(lambda: "still alive") == "still alive"
    await worker.close()
    assert not worker.alive


async def test_the_queue_is_bounded_and_a_closed_worker_refuses():
    worker = files.Worker("zoro-test")
    gate = threading.Event()
    held = asyncio.create_task(worker.call(lambda: gate.wait(5)))
    await asyncio.sleep(0.05)
    pending = [asyncio.create_task(worker.call(lambda: None)) for _ in range(files.QUEUE)]
    await asyncio.sleep(0.05)
    with pytest.raises(files.Busy):
        await worker.call(lambda: None)
    gate.set()
    await asyncio.gather(held, *pending)
    await worker.close()
    with pytest.raises(files.Closed):
        await worker.call(lambda: None)


def test_append_cuts_a_torn_tail_and_refuses_to_pass_its_limit(tmp_path):
    path = tmp_path / "x.jsonl"
    files.append_line(path, {"a": 1}, 1000)
    with path.open("ab") as stream:
        stream.write(b'{"torn')
    files.append_line(path, {"b": 2}, 1000)
    records, torn = files.read_lines(path, 1000)
    assert records == [{"a": 1}, {"b": 2}] and not torn
    with pytest.raises(OSError):
        files.append_line(path, {"c": "x" * 2000}, 1000)


def test_read_reports_damage_and_ignores_only_a_torn_last_line(tmp_path):
    path = tmp_path / "x.jsonl"
    path.write_bytes(b'{"a":1}\n{"b":')
    assert files.read_lines(path, 100) == ([{"a": 1}], True)
    path.write_bytes(b'{"a":1}\nnope\n{"c":3}\n')
    with pytest.raises(ValueError):
        files.read_lines(path, 100)
    assert files.read_lines(tmp_path / "missing", 100) == ([], False)


def test_atomic_write_leaves_only_the_file(tmp_path):
    path = tmp_path / "sub" / "x.json"
    files.write_atomic(path, b"one")
    files.write_atomic(path, b"two")
    assert path.read_bytes() == b"two" and [p.name for p in path.parent.iterdir()] == ["x.json"]
