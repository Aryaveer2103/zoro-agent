"""Phase 7.3: the queue of writes that waited for the person (D101). It holds proposals, not
permissions: an item can only be opened, and opening it prepares the step again."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from zoro.autonomy import queue as queue_module
from zoro.autonomy.queue import ApprovalQueue, NewItem, QueueDamaged, QueueFull


def item(key="k1", tool="workspace.create", **extra):
    base = dict(
        key=key,
        schedule_id="a" * 32,
        schedule_name="Morning check",
        run_id="b" * 32,
        tool=tool,
        risk="local_write",
        summary='{"path": "a.txt"}',
        resumable=True,
        why=None,
        args={"path": "a.txt", "content": "x"},
        target=None,
        page=None,
    )
    base.update(extra)
    return NewItem(**base)


class Clock:
    def __init__(self):
        self.now = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)

    def __call__(self):
        return self.now


async def test_add_list_get_and_the_item_carries_no_authority(tmp_path):
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    added, new = await queue.add(item())
    assert new and len(added.id) == 32
    assert [i.id for i in await queue.list()] == [added.id]
    got = await queue.get(added.id)
    assert got.tool == "workspace.create" and got.status == "waiting"
    fields = set(vars(got))
    assert not any(word in name for name in fields for word in ("approved", "allow", "grant"))
    await queue.close()


async def test_the_same_key_is_one_item_even_after_a_restart(tmp_path):
    path = tmp_path / "queue.jsonl"
    queue = ApprovalQueue(path)
    first, new1 = await queue.add(item("same"))
    again, new2 = await queue.add(item("same"))
    assert new1 and not new2 and first.id == again.id
    await queue.close()
    reopened = ApprovalQueue(path)
    third, new3 = await reopened.add(item("same"))
    assert not new3 and third.id == first.id and len(await reopened.list()) == 1
    await reopened.close()


async def test_settling_removes_an_item_and_a_settled_key_may_come_again(tmp_path):
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    added, _ = await queue.add(item("x"))
    await queue.settle(added.id, "done")
    assert await queue.list() == []
    with pytest.raises(KeyError):
        await queue.settle(added.id, "done")  # not waiting any more
    fresh, new = await queue.add(item("x"))
    assert new and fresh.id != added.id
    await queue.close()


async def test_bad_statuses_and_ids_are_refused(tmp_path):
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    added, _ = await queue.add(item())
    with pytest.raises(ValueError):
        await queue.settle(added.id, "approved")
    with pytest.raises(ValueError):
        await queue.get("../../x")
    await queue.close()


async def test_items_expire_after_two_weeks_and_are_shown_as_expired(tmp_path):
    clock = Clock()
    queue = ApprovalQueue(tmp_path / "queue.jsonl", now=clock)
    await queue.add(item("old"))
    clock.now += timedelta(days=queue_module.EXPIRY_DAYS, minutes=1)
    await queue.add(item("new"))
    # D104: an expired step is surfaced as expired (never hidden, never "done") until dropped.
    assert [i.status for i in await queue.list()] == ["expired", "waiting"]
    assert await queue.expire() == 1
    await queue.close()


async def test_the_queue_is_bounded_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_module, "MAX_PENDING", 6)
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    for number in range(queue_module.MAX_PENDING):
        await queue.add(item(f"k{number}"))
    with pytest.raises(QueueFull):
        await queue.add(item("one more"))
    await queue.close()


async def test_the_file_is_compacted_and_pending_items_survive(tmp_path, monkeypatch):
    monkeypatch.setattr(queue_module, "COMPACT_AFTER", 12)
    path = tmp_path / "queue.jsonl"
    queue = ApprovalQueue(path)
    keep, _ = await queue.add(item("keep"))
    for number in range(queue_module.COMPACT_AFTER + 5):
        added, _ = await queue.add(item(f"t{number}"))
        await queue.settle(added.id, "declined")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) < queue_module.COMPACT_AFTER
    assert [i.id for i in await queue.list()] == [keep.id]
    await queue.close()


async def test_a_torn_last_line_is_ignored_and_damage_elsewhere_is_reported(tmp_path):
    path = tmp_path / "queue.jsonl"
    queue = ApprovalQueue(path)
    added, _ = await queue.add(item())
    await queue.close()
    with path.open("ab") as stream:
        stream.write(b'{"e":"settle","id":"')
    reopened = ApprovalQueue(path)
    assert [i.id for i in await reopened.list()] == [added.id]
    await reopened.close()
    path.write_bytes(b"{bad}\n" + path.read_bytes())
    broken = ApprovalQueue(path)
    with pytest.raises(QueueDamaged):
        await broken.list()
    assert path.read_bytes().startswith(b"{bad}\n")  # left alone
    await broken.close()


async def test_wipe_deletes_the_file_and_the_worker_is_released(tmp_path):
    path = tmp_path / "queue.jsonl"
    queue = ApprovalQueue(path)
    await queue.add(item())
    assert await queue.wipe() == 1 and not path.exists()
    await queue.close()
    assert not queue.worker_alive
    with pytest.raises(queue_module.QueueClosed):
        await queue.list()


async def test_oversized_fields_are_cut_and_nothing_unbounded_is_written(tmp_path):
    queue = ApprovalQueue(tmp_path / "queue.jsonl")
    added, _ = await queue.add(item(summary="s" * 5000, schedule_name="n" * 500))
    assert len(added.summary) <= 600 and len(added.schedule_name) <= 60
    raw = (tmp_path / "queue.jsonl").read_text(encoding="utf-8")
    assert all(len(line) < 70_000 for line in raw.splitlines())
    assert json.loads(raw.splitlines()[0])["e"] == "add"
    await queue.close()
