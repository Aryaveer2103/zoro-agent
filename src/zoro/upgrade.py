"""Explicit backup-first store upgrades. Stop Zoro before running this module.

Usage: python -m zoro.upgrade KIND PATH. This changes disk envelopes only;
no schedule, effect, saved approval, knight or task is executed or resumed.
"""

import argparse
import asyncio
import importlib
import json
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from zoro import storage

DOCUMENTS = (
    "companion",
    "voice",
    "routing",
    "phase8",
    "desktop",
    "verified",
    "autonomy",
    "schedules",
    "knights",
    "undo-index",
    "memory-export",
    "installation",
)
STREAMS = ("journal", "ledger", "queue", "undo-journal")
KINDS = (*DOCUMENTS, *STREAMS, "memory", "state")

_LIMITS = {
    "companion": ("zoro.persona.settings", "FILE_LIMIT"),
    "voice": ("zoro.voice.settings", None),
    "routing": ("zoro.routing.settings", "MAX_FILE_BYTES"),
    "phase8": ("zoro.execution.config", None),
    "desktop": ("zoro.desktop.apps", "MAX_CONFIG_BYTES"),
    "verified": ("zoro.intelligence.generative.verified", "MAX_RECORD_BYTES"),
    "autonomy": ("zoro.autonomy.config", "MAX_CONFIG_BYTES"),
    "schedules": ("zoro.autonomy.schedules", "MAX_BYTES"),
    "journal": ("zoro.autonomy.journal", "MAX_BYTES"),
    "ledger": ("zoro.autonomy.ledger", "MAX_BYTES"),
    "queue": ("zoro.autonomy.queue", "MAX_BYTES"),
    "undo-journal": ("zoro.tools.workspace.mutation_contracts", "MAX_OPERATION_BYTES"),
    "undo-index": ("zoro.tools.workspace.contracts", "MAX_FILE_BYTES"),
}


def _limit(kind: str) -> int:
    if kind not in _LIMITS:
        return storage.MAX_BYTES
    module, name = _LIMITS[kind]
    return int(getattr(importlib.import_module(module), name)) if name else 16384


def validate(kind: str, data: dict[str, Any]) -> None:
    """Use production validators where a typed document exists; never coerce/rewrite payloads."""
    plain = {k: v for k, v in data.items() if k != storage.FORMAT}
    if kind == "companion":
        from zoro.persona.settings import Companion, patch

        if plain:
            patch(Companion(), plain)
    elif kind == "voice":
        from zoro.voice.settings import VoiceSettings

        VoiceSettings.model_validate(plain)
    elif kind == "routing":
        from zoro.routing.settings import RoutingSettings

        RoutingSettings.model_validate(plain)
    elif kind == "phase8":
        from zoro.execution.config import Phase8Config

        Phase8Config.model_validate_json(json.dumps(plain))
    elif kind == "desktop":
        from zoro.desktop.apps import AllowList

        AllowList.parse(plain)
    elif kind == "autonomy":
        from zoro.autonomy.config import AutonomyConfig

        AutonomyConfig.model_validate(plain)
    elif kind == "schedules":
        from zoro.autonomy.schedules import Document

        Document.model_validate(plain)
    elif kind == "state":
        from zoro.agent.state import AgentState

        AgentState.model_validate_json(json.dumps(plain))
    elif kind == "verified" and not isinstance(plain.get("models"), dict):
        raise ValueError("The model hub record needs its models object; nothing changed")
    elif kind == "knights" and not isinstance(plain.get("task_id"), str):
        raise ValueError("The knights artifact needs its task identity; nothing changed")
    elif kind == "undo-index" and not isinstance(plain.get("operations"), dict):
        raise ValueError("The undo index needs its operations; nothing changed")
    elif kind == "memory-export":
        if plain.get("format") != "zoro-memory-export":
            raise ValueError("That is not a memory export; nothing changed")
        from zoro.memory.schema import SCHEMA_VERSION

        if type(plain.get("schema_version")) is not int or plain["schema_version"] > SCHEMA_VERSION:
            raise storage.FormatRefused("This memory export needs a newer Zoro; nothing changed")
    elif kind == "installation":
        if not isinstance(plain.get("install_root"), str) or not isinstance(
            plain.get("shortcuts"), list
        ):
            raise ValueError(
                "The installation record needs its root and shortcuts; nothing changed"
            )


def upgrade(kind: str, path: Path) -> Path | None:
    if kind not in KINDS:
        raise ValueError("Choose a listed store kind; nothing changed")
    if kind == "memory":
        from zoro.memory.db import Database

        storage.plain_file(path)
        if not path.is_file():
            raise ValueError("The memory file does not exist; nothing changed")

        async def migrate() -> Path | None:
            db = await Database.open(path)
            try:
                return db.upgrade_backup
            finally:
                await db.close()

        return asyncio.run(migrate())
    if kind == "state":
        # Keep AgentState's serialization contract intact (no new AgentState field).
        validate(kind, storage.read_document(path))
        marker = path.with_name(path.name + ".format.json")
        if marker.exists():
            storage.read_document(marker)
            return None
        saved = storage.backup(path)
        storage.write_document(marker, {"kind": "state"})
        return saved
    limit = _limit(kind)
    raw = storage.read_bytes(path, limit)
    if kind in STREAMS:
        rows, tail = storage.records(raw)
        if not rows and tail:
            raise ValueError("No complete record can be upgraded; the file was left untouched")
        if kind == "journal":
            from zoro.autonomy.journal import fold

            fold(rows, bool(tail))
        if not any(storage.FORMAT not in row for row in rows):
            return None
        content = (
            b"".join(
                json.dumps(storage.record(row), ensure_ascii=True).encode() + b"\n" for row in rows
            )
            + tail
        )
    else:
        data = storage.decode(raw, native=None if kind == "installation" else "version")
        validate(kind, data)
        if storage.FORMAT in data:
            return None
        content = storage.encoded(data, native=None if kind == "installation" else "version")
    if len(content) > limit:
        raise storage.FormatRefused(
            "The upgraded store would be too large for this Zoro; the original was left untouched"
        )
    index_path = path.with_name("index.json")
    index_content = None
    if kind == "undo-journal" and index_path.exists():
        index = storage.decode(storage.read_bytes(index_path, _limit("undo-index")))
        validate("undo-index", index)
        entry = index["operations"].get(path.stem)
        if not isinstance(entry, dict):
            raise storage.FormatRefused(
                "The undo index needs repair; the files were left untouched"
            )
        # 'open' makes the existing reader recompute status AND bytes before using the cache.
        entry["status"] = "open"
        index_content = storage.encoded(index)
        if len(index_content) > _limit("undo-index"):
            raise storage.FormatRefused("The upgraded undo index is too large; nothing changed")
    saved = storage.backup(path)
    if index_content is not None:
        storage.backup(index_path)
        # Invalidate first: a crash on either side leaves a cache the reader refreshes safely.
        storage.replace_bytes(index_path, index_content)
    storage.replace_bytes(path, content)
    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=KINDS)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    try:
        saved = upgrade(args.kind, args.path)
    except ValidationError:
        print(
            "Upgrade refused: stored settings do not match this format; "
            "the file was left untouched",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    except Exception as exc:
        print(f"Upgrade refused: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    print(
        f"Backed up to {saved}; upgraded" if saved else "Store checked; no envelope change needed"
    )


if __name__ == "__main__":
    main()
