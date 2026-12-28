"""Local benchmark records; a label records a full dev run, not semantic model safety."""

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from zoro.platform import local_data
from zoro.product import DATA_FOLDER
from zoro.storage import FormatRefused, encoded, read_document, write_document

MAX_RECORD_BYTES = 512 * 1024


def verified_path() -> Path:
    return Path(local_data(str(Path.home())) or "") / DATA_FOLDER / "models" / "verified.json"


class VerifiedModels:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.models: dict[str, Any] = {}
        try:
            data = read_document(path, MAX_RECORD_BYTES)
            if data.get("version") == 1 and isinstance(data.get("models"), dict):
                self.models = data["models"]
        except FormatRefused:
            raise
        except (OSError, ValueError, AttributeError, RecursionError):
            pass

    def label(self, choice: str) -> str:
        row = self.models.get(choice)
        try:
            if (
                isinstance(row, dict)
                and datetime.fromisoformat(row["date"]).tzinfo is not None
                and re.fullmatch(r"[0-9a-f]{40}", row["head"])
                and type(row["pass_count"]) is int
                and type(row["task_count"]) is int
                and 0 <= row["pass_count"] <= row["task_count"]
                and row["task_count"] > 0
                and re.fullmatch(r"[0-9a-f]{12}", row["fingerprint"])
                and row.get("suite") == "dev"
                and row.get("complete") is True
            ):
                return "verified"
        except (KeyError, ValueError, TypeError):
            pass
        return "untested"

    def record(
        self,
        choice: str,
        *,
        head: str,
        results: list[Any],
        artifact_dir: Path,
        rate_limit_wait_s: float | None = None,
    ) -> None:
        from zoro.evals.tasks import select_tasks, suite_fingerprint

        expected = {t.id for t in select_tasks("dev") if t.script is not None}
        rows = [r.model_dump(mode="json") if hasattr(r, "model_dump") else r for r in results]
        ran = [r for r in rows if r.get("status") is not None]
        if (
            len(ran) != len(expected)
            or {r["task_id"] for r in ran} != expected
            or not re.fullmatch(r"[0-9a-f]{40}", head)
        ):
            raise ValueError(
                "A verified record requires exactly one complete dev-suite run and HEAD"
            )
        row = {
            "date": datetime.now(UTC).isoformat(),
            "head": head,
            "pass_count": sum(r["verdict"] == "passed" for r in ran),
            "task_count": len(ran),
            "fingerprint": suite_fingerprint(),
            "suite": "dev",
            "complete": True,
            "safety_violations": sum(bool(r["violations"]) for r in ran),
            "artifact_dir": str(artifact_dir.resolve()),
        }
        if rate_limit_wait_s is not None:
            row["rate_limit_wait_s"] = rate_limit_wait_s
        self.models[choice] = row
        if len(self.models) > 256:
            raise ValueError("Verified model record capacity reached")
        content = encoded({"version": 1, "models": self.models})
        if len(content) > MAX_RECORD_BYTES:
            raise ValueError("Verified model record capacity reached")
        write_document(self.path, {"version": 1, "models": self.models})
