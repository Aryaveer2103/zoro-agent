"""The saved Phase 7 settings (D98): strict, bounded, atomic and never rewritten when damaged.

The file holds the write gate's mode and the person's gate rules, and the two switches that are off
until the person turns them on (unattended schedules, proactive suggestions). Observation is never
stored: it is off at every start (rule 26). Nothing here grants anything. The rules can only add a
refusal: the model has no field that names an allow, a risk or a policy outcome, and unknown keys
are refused when the file is read.
"""

import contextlib
import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import Field, ValidationError, field_validator

from zoro.contracts import Model
from zoro.platform import local_data
from zoro.product import DATA_FOLDER

MAX_CONFIG_BYTES = 64 * 1024
MAX_RULES = 50
_TOOL = re.compile(r"[a-z][a-z0-9_]{0,39}(?:\.[a-z][a-z0-9_]{0,39}){0,2}")
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?")


class ConfigRefused(ValueError):
    """The settings file could not be read safely. It is left exactly as it was."""


def _printable(value: str, name: str) -> str:
    if not value or any(not c.isprintable() for c in value):
        raise ValueError(f"{name} must be plain printable text")
    return value


class GateRules(Model):
    """Refusals the person added. A rule can only stop an action; there is nothing to allow."""

    block_tools: list[str] = Field(default_factory=list, max_length=MAX_RULES)
    block_paths: list[str] = Field(default_factory=list, max_length=MAX_RULES)
    block_words: list[str] = Field(default_factory=list, max_length=MAX_RULES)
    block_sites: list[str] = Field(default_factory=list, max_length=MAX_RULES)
    max_writes_per_task: int | None = Field(default=None, ge=0, le=1000)

    @field_validator("block_tools")
    @classmethod
    def _tools(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _TOOL.fullmatch(value):
                raise ValueError("a tool rule must be a tool name such as workspace.edit")
        return values

    @field_validator("block_paths")
    @classmethod
    def _paths(cls, values: list[str]) -> list[str]:
        for value in values:
            _printable(value, "a path rule")
            if len(value) > 128:
                raise ValueError("a path rule is at most 128 characters")
        return values

    @field_validator("block_words")
    @classmethod
    def _words(cls, values: list[str]) -> list[str]:
        for value in values:
            _printable(value, "a word rule")
            if len(value) > 40:
                raise ValueError("a word rule is at most 40 characters")
        return values

    @field_validator("block_sites")
    @classmethod
    def _sites(cls, values: list[str]) -> list[str]:
        for value in values:
            if not _HOST.fullmatch(value):
                raise ValueError("a site rule is a host name such as bank.example.com")
        return values


class GateConfig(Model):
    mode: Literal["off", "advisory", "enforcing"] = "advisory"
    rules: GateRules = Field(default_factory=GateRules)


class Switch(Model):
    enabled: bool = False


class Unattended(Switch):
    """Routines. `background`: also with the window closed (D182, Linux). `model`: what they think
    with; empty is the model of the window, if that is not a subscription program."""

    background: bool = False
    model: str = Field(default="", max_length=200)
    daily_tokens: int = Field(default=200_000, ge=1_000, le=10_000_000)


class WaitingConfig(Model):
    """Waiting steps (D104). A step still waiting after `expiry_days` is shown as expired and
    never runs; 14 days is the v0.8 default, not a product guarantee."""

    expiry_days: int = Field(default=14, ge=1, le=365)


class AutonomyConfig(Model):
    version: Literal[1] = 1
    gate: GateConfig = Field(default_factory=GateConfig)
    unattended: Unattended = Field(default_factory=Unattended)
    suggestions: Switch = Field(default_factory=Switch)
    waiting: WaitingConfig = Field(default_factory=WaitingConfig)


def loosens(old: GateRules, new: GateRules) -> bool:
    """True if `new` drops a restriction `old` had. Adding a rule never loosens anything."""
    for name in ("block_tools", "block_paths", "block_words", "block_sites"):
        before = {value.casefold() for value in getattr(old, name)}
        after = {value.casefold() for value in getattr(new, name)}
        if not before <= after:
            return True
    if old.max_writes_per_task is not None:
        return new.max_writes_per_task is None or new.max_writes_per_task > old.max_writes_per_task
    return False


def data_dir() -> Path | None:
    """%LOCALAPPDATA%/Zoro/autonomy, or None. ZORO_AUTONOMY=off runs with none of it (Phase T)."""
    if os.environ.get("ZORO_AUTONOMY", "").strip().casefold() == "off":
        return None
    override = os.environ.get("ZORO_AUTONOMY_DIR")
    if override:
        path = Path(override)
        if not path.is_absolute():
            raise ValueError("ZORO_AUTONOMY_DIR must be an absolute folder path")
        return path
    local = local_data()  # D127: LOCALAPPDATA on Windows; XDG data dir on Linux
    return Path(local) / DATA_FOLDER / "autonomy" if local else None


def load_config(path: Path) -> AutonomyConfig:
    """Defaults when there is no file; otherwise the validated file. Reading creates nothing."""
    try:
        if not path.exists():
            return AutonomyConfig()
        if path.stat().st_size > MAX_CONFIG_BYTES:
            raise ConfigRefused("The autonomy settings file is too large to read safely")
        from zoro.storage import read_document

        return AutonomyConfig.model_validate(read_document(path, MAX_CONFIG_BYTES))
    except ConfigRefused:
        raise
    except (OSError, ValueError, ValidationError, RecursionError) as exc:
        from zoro.storage import FormatRefused

        if isinstance(exc, FormatRefused):
            raise ConfigRefused(str(exc)) from exc
        raise ConfigRefused(
            "The autonomy settings file could not be read; it was left as it is"
        ) from exc


def save_config(path: Path, config: AutonomyConfig) -> None:
    """Write the whole file to a temporary name in the same folder, flush it, then replace."""
    from zoro.storage import before_write, encoded

    before_write(path, limit=MAX_CONFIG_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = encoded(config.model_dump(mode="json")).decode()
    handle, name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise
