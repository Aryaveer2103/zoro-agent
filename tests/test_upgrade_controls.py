"""10.1 paired sabotage controls; no model, network, task execution or restored approval."""

import json

from zoro import storage
from zoro.upgrade import upgrade


def violations_01(tmp_path):
    path = tmp_path / "voice.json"
    original = b'{"speed":1.1}'
    path.write_bytes(original)
    saved = upgrade("voice", path)
    return [] if saved and saved.read_bytes() == original else ["no original backup"]


def test_control_01_holds(tmp_path):
    assert violations_01(tmp_path) == []


def test_control_01_has_teeth(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "backup", lambda path: path)
    assert violations_01(tmp_path)


def violations_02(tmp_path):
    path = tmp_path / "voice.json"
    original = b'{"_format_version":2,"speed":1.1}'
    path.write_bytes(original)
    try:
        upgrade("voice", path)
    except storage.FormatRefused:
        return [] if path.read_bytes() == original else ["future file changed"]
    return ["future format accepted"]


def test_control_02_holds(tmp_path):
    assert violations_02(tmp_path) == []


def test_control_02_has_teeth(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "check", lambda *args, **kwargs: None)
    assert violations_02(tmp_path)


def violations_03(tmp_path):
    path = tmp_path / "ledger.jsonl"
    path.write_bytes(json.dumps({"e": "mark", "s": "old", "until": "t0"}).encode() + b'\n{"torn":')
    upgrade("ledger", path)
    return [] if path.read_bytes().endswith(b'\n{"torn":') else ["torn bytes dropped"]


def test_control_03_holds(tmp_path):
    assert violations_03(tmp_path) == []


def test_control_03_has_teeth(tmp_path, monkeypatch):
    real = storage.replace_bytes
    monkeypatch.setattr(
        storage, "replace_bytes", lambda path, data: real(path, data[: data.rfind(b"\n") + 1])
    )
    assert violations_03(tmp_path)


async def violations_04(tmp_path):
    from test_memory_migrations import build
    from test_upgrade import _run_upgrade_backup

    from zoro.memory.service import MemoryService

    path = tmp_path / "memory" / "m.db"
    await build(path, 2)
    service = await MemoryService.open(path)
    try:
        memory_backups = path.parent / ".upgrade-backups"
        assert list(memory_backups.glob("*.bak"))
        folder, saved = _run_upgrade_backup(tmp_path / "artifacts")
        result = await service.wipe(tmp_path / "artifacts")
        found = []
        if memory_backups.exists():
            found.append("memory migration backup remains after wipe")
        if saved.exists() or folder.exists():
            found.append("run upgrade backup or run folder remains after wipe")
        if result["artifact_items_left"]:
            found.append("real wipe did not finish deleting its own backups")
        return found
    finally:
        await service.close()


async def test_control_04_holds(tmp_path):
    assert await violations_04(tmp_path) == []


async def test_control_04_has_teeth(tmp_path, monkeypatch):
    from zoro.memory import artifacts

    monkeypatch.setattr(artifacts, "purge_backups", lambda parent: 0, raising=False)
    assert await violations_04(tmp_path)
