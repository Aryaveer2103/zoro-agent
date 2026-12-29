"""How many tokens routines used today (D182). One small file under the folder's lock.

A run takes its whole allowance first and gives back what it did not use, so a crash can only make
the rest of the day smaller, never larger."""

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from zoro.autonomy.files import one_at_a_time, write_atomic


class Spent:
    def __init__(self, folder: Path, now: Callable[[], datetime]):
        self._path, self._lock, self._now = folder / "spent.json", folder / ".lock", now

    def _today(self) -> str:
        return self._now().astimezone().date().isoformat()

    def _used(self) -> int:
        try:
            told = json.loads(self._path.read_bytes())
            return max(0, int(told["used"])) if told["day"] == self._today() else 0
        except FileNotFoundError:
            return 0
        except (OSError, ValueError, KeyError, TypeError):
            return 10**9  # Damaged: nothing more today, instead of everything again.

    def _write(self, used: int) -> None:
        body = {"day": self._today(), "used": max(0, used)}
        write_atomic(self._path, json.dumps(body).encode())

    def used(self) -> int:
        with one_at_a_time(self._lock):
            return self._used()

    def take(self, daily: int, most: int) -> int:
        """An allowance for one run, or 0 when too little is left."""
        with one_at_a_time(self._lock):
            used = self._used()
            allowance = min(most, daily - used)
            if allowance < 1000:
                return 0
            self._write(used + allowance)
            return allowance

    def give_back(self, tokens: int) -> None:
        with one_at_a_time(self._lock):
            self._write(self._used() - max(0, tokens))
