"""What routines did while the window was closed (D182): kept until the window has shown it."""

from datetime import datetime
from pathlib import Path
from typing import Any

from zoro.autonomy.files import append_line, one_at_a_time, read_lines
from zoro.contracts import Model

MAX_BYTES = 256 * 1024
MAX_SHOWN = 30
MAX_TEXT = 2000


class Report(Model):
    at: str
    name: str
    status: str  # done | unchanged | failed | refused | limit | paused | missed
    text: str = ""
    waiting: int = 0
    tokens: int = 0


class Reports:
    def __init__(self, folder: Path):
        self._path, self._lock = folder / "reports.jsonl", folder / ".lock"

    def add(self, report: Report) -> None:
        with one_at_a_time(self._lock):
            line = report.model_copy(update={"text": report.text[:MAX_TEXT]}).model_dump()
            try:
                append_line(self._path, line, MAX_BYTES)
            except OSError:  # Full or damaged: the newest counts more than the old ones.
                self._path.unlink(missing_ok=True)
                append_line(self._path, line, MAX_BYTES)

    def take(self) -> list[Report]:
        """The newest, and the file is empty afterwards."""
        with one_at_a_time(self._lock):
            try:
                rows, _ = read_lines(self._path, MAX_BYTES)
                found = [Report.model_validate(row) for row in rows[-MAX_SHOWN:]]
            except (OSError, ValueError):
                found = []
            self._path.unlink(missing_ok=True)
        return found


def now_text(moment: datetime) -> str:
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


def row(report: Report) -> dict[str, Any]:
    return report.model_dump()
