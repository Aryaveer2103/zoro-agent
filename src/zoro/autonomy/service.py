"""The Phase 7 service the shell holds (D98): the saved settings, the write gate and every store.

It owns no policy and grants nothing. It opens the person's autonomy folder, loads the saved
settings (a damaged settings file is reported and the defaults run: advisory gate, everything else
off, the file left as it is), builds the write gate, and holds the journal, the queue, the
schedules, the ledger, the observer and the suggester that the shell panel drives.
"""

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from zoro.autonomy.config import (
    AutonomyConfig,
    ConfigRefused,
    GateRules,
    load_config,
    save_config,
)
from zoro.autonomy.files import one_at_a_time
from zoro.autonomy.gate import GateMode, ModelAlignmentProvider, WriteGate
from zoro.autonomy.journal import ActionJournal
from zoro.autonomy.ledger import Ledger
from zoro.autonomy.observe import Observer
from zoro.autonomy.queue import ApprovalQueue
from zoro.autonomy.schedules import ScheduleStore
from zoro.autonomy.suggest import Suggester
from zoro.intelligence.generative.base import GenerativeModelProvider


class AutonomyService:
    def __init__(
        self,
        directory: Path,
        config: AutonomyConfig,
        model: Callable[[], GenerativeModelProvider],
        *,
        problem: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.directory = directory
        self.config = config
        self._saved = config.model_copy(deep=True)  # What the file held when we last saw it.
        self.problem = problem
        self.clock = clock or (lambda: datetime.now(UTC))
        self.config_path = directory / "config.json"
        self.gate = WriteGate(
            GateMode(config.gate.mode), config.gate.rules, ModelAlignmentProvider(model)
        )
        self.journal = ActionJournal(directory / "actions")
        self.queue = ApprovalQueue(
            directory / "queue.jsonl", now=self.clock, expiry_days=config.waiting.expiry_days
        )
        self.schedules = ScheduleStore(directory / "schedules.json")
        self.ledger = Ledger(directory / "ledger.jsonl", now=self.clock)
        self.observer = Observer(now=self.clock)
        self.suggester = Suggester(enabled=lambda: self.config.suggestions.enabled, now=self.clock)
        self.observer.listeners.append(self.suggester.feed)

    @classmethod
    async def open(
        cls,
        directory: Path,
        model: Callable[[], GenerativeModelProvider],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> "AutonomyService":
        problem = None
        try:
            config = await asyncio.to_thread(load_config, directory / "config.json")
        except ConfigRefused as exc:
            config, problem = AutonomyConfig(), str(exc)
        return cls(directory, config, model, problem=problem, clock=clock)

    async def save(self) -> None:
        """Write the settings. A damaged file is never replaced by a save of the defaults."""
        if self.problem is not None:
            raise ConfigRefused("The settings file is damaged, so I won't overwrite it")
        await asyncio.to_thread(self._save)

    def _save(self) -> None:
        """Only what changed here since the last look: `zoro background on` in a terminal and the
        open window write the same file."""
        with one_at_a_time(self.directory / ".lock"):
            if self.config_path.exists():
                there = load_config(self.config_path)
                for name in ("gate", "unattended", "suggestions", "waiting"):
                    mine, before = getattr(self.config, name), getattr(self._saved, name)
                    for field in type(mine).model_fields:
                        if getattr(mine, field) == getattr(before, field):
                            setattr(mine, field, getattr(getattr(there, name), field))
                self.gate.mode = GateMode(self.config.gate.mode)
                self.gate.rules = self.config.gate.rules
            save_config(self.config_path, self.config)
            self._saved = self.config.model_copy(deep=True)

    def set_mode(self, mode: str) -> None:
        self.config.gate.mode = mode  # type: ignore[assignment]
        self.gate.mode = GateMode(mode)

    def set_rules(self, rules: GateRules) -> None:
        self.config.gate.rules = rules
        self.gate.rules = rules

    async def wipe(self) -> dict[str, int]:
        """Delete every record Zoro keeps for autonomy (rule 20). Settings stay."""
        self.observer.stop()
        cleared = self.suggester.clear()
        journals = await self.journal.wipe()
        waiting = await self.queue.wipe()
        await self.schedules.wipe()
        await self.ledger.wipe()
        for name in ("reports.jsonl", "pages.json", "folders.json", "spent.json"):  # D182
            await asyncio.to_thread((self.directory / name).unlink, True)
        return {"journals": journals, "waiting": waiting, "suggestions": cleared}

    async def close(self) -> None:
        self.observer.stop()
        self.gate.close()
        for part in (self.journal, self.queue, self.schedules, self.ledger):
            await part.close()
