"""Routing settings (D119.1, D119.4): the owner's file, all optional, OFF by default.

Only the owner's file sets these. Nothing a model, page, file, memory or command says can change a
route, a tier, a model or a cap: the router reads this frozen object and trusted code only.
"""

import re
from pathlib import Path
from typing import Literal

from pydantic import ConfigDict, Field, ValidationError, model_validator

from zoro.contracts import Model
from zoro.intelligence.generative.registry import valid_model
from zoro.storage import read_document

# Code ceilings: the file can lower a cap, never raise it past these.
CEILINGS = {
    "model_calls": 200,
    "machine_s": 1800,
    "tokens": 2_000_000,
    "cost_usd": 100.0,
    "output_reserve_tokens": 65_536,
}
MAX_FILE_BYTES = 16_384


class _Frozen(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class RouteBudget(_Frozen):
    """Task bounds and reported-cost threshold, shared across attempts (no reset)."""

    model_calls: int = Field(default=24, ge=1, le=CEILINGS["model_calls"])
    machine_s: float = Field(default=300, gt=0, le=CEILINGS["machine_s"], allow_inf_nan=False)
    tokens: int | None = Field(default=None, ge=1, le=CEILINGS["tokens"])
    cost_usd: float | None = Field(default=None, gt=0, le=CEILINGS["cost_usd"], allow_inf_nan=False)
    output_reserve_tokens: int = Field(default=4096, ge=1, le=CEILINGS["output_reserve_tokens"])

    @model_validator(mode="after")
    def _cost_bound(self) -> "RouteBudget":
        if self.cost_usd is not None and self.tokens is None:
            raise ValueError("A cost cap needs a token cap to bound the size of the crossing call")
        return self


def _choice(value: str | None) -> str | None:
    """A hub choice ID (`provider:model`, as the picker shows it). Whether it exists and has a
    key is the hub's answer at decision time; a missing one routes to the normal path."""
    if value is None:
        return None
    prefix, sep, model = value.partition(":")
    if not sep or not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", prefix) or not valid_model(model):
        raise ValueError("A route model must be a provider:model choice from the model picker")
    return value


class RoutingSettings(_Frozen):
    enabled: bool = False
    fast_path: bool = True  # Only when enabled.
    fast_model: str | None = Field(default=None, max_length=240)
    strong_model: str | None = Field(default=None, max_length=240)
    escalation: Literal["off", "offer"] = "off"
    budget: RouteBudget = Field(default_factory=RouteBudget)

    @model_validator(mode="after")
    def _choices(self) -> "RoutingSettings":
        _choice(self.fast_model)
        _choice(self.strong_model)
        if self.fast_model is not None and self.fast_model == self.strong_model:
            raise ValueError("fast_model and strong_model must differ")
        return self


def load(path: Path) -> RoutingSettings:
    """Defaults (off) when the file is absent; refuse a file that does not validate."""
    try:
        data = read_document(path, MAX_FILE_BYTES)
    except FileNotFoundError:
        return RoutingSettings()
    except OSError as exc:
        raise ValueError(f"{path} cannot be read ({exc.strerror})") from None
    try:
        return RoutingSettings.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"]) or "file"
        raise ValueError(f"{path}: {where}: {first['msg']}") from None
