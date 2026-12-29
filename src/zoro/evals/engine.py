"""The person's own agent program in a measurement (D173), with one token budget for all workers."""

import json
import os
import time
from pathlib import Path

from zoro.contracts import Usage
from zoro.engines.base import EngineModel


class MeteredEngine(EngineModel):
    """`spend` counts every message, cached tokens too. False stops the program: the budget is
    used up. Several workers may share one file."""

    ledger: Path
    limit: int

    def spend(self, usage: Usage) -> bool:
        count = (usage.input_tokens or 0) + (usage.output_tokens or 0)
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        lock = self.ledger.with_suffix(".lock")
        for _ in range(500):  # Held for a moment only. A lock that stays stops the campaign.
            try:
                os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                break
            except FileExistsError:
                time.sleep(0.01)
        else:
            return False
        try:
            used = _used(self.ledger) + count
            fresh = self.ledger.with_suffix(".new")
            fresh.write_text(json.dumps({"used": used}), encoding="utf-8")
            fresh.replace(self.ledger)
        finally:
            lock.unlink()
        return used < self.limit


def _used(ledger: Path) -> int:
    return int(json.loads(ledger.read_text("utf-8"))["used"]) if ledger.exists() else 0


def metered(model: str, ledger: Path, limit: int, effort: str | None = None) -> MeteredEngine:
    from zoro.engines.claude_code import ClaudeCode

    name, _, chosen = model.partition(":")
    engine = ClaudeCode()
    if name != engine.id or chosen not in engine.models:
        raise ValueError(f"Choose one of: {', '.join(f'{engine.id}:{m}' for m in engine.models)}")
    if _used(ledger) >= limit:
        raise ValueError("The token budget is used up")
    made = MeteredEngine(engine, chosen, effort)  # type: ignore[arg-type]
    object.__setattr__(made, "ledger", ledger)
    object.__setattr__(made, "limit", limit)
    return made
