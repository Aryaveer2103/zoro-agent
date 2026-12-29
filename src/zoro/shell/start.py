"""The saved look and model of the window. Also for a routine that runs without it (D182)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import httpx

from zoro.intelligence.generative.registry import ModelChoice
from zoro.persona import settings as persona_settings
from zoro.persona.settings import Companion


def load_companion() -> tuple[Companion, Path | None]:
    try:
        path = persona_settings.settings_path()
    except ValueError:
        return Companion(), None
    return persona_settings.load(path), path


async def start_hub(hub: Any, choice: ModelChoice | None) -> str | None:
    """Open the model hub with the remembered model. A key that cannot be read must not keep the
    window from opening: the person chooses again. Returns what to tell them, or None."""
    from zoro.intelligence.generative.credentials import CredentialError

    try:
        await hub.initialize(choice)
    except (CredentialError, ValueError) as exc:
        await hub.initialize(None)
        if not isinstance(exc, CredentialError):
            return "The last model could not be opened. Check its key or choose another model."
    return cast("str | None", hub.key_problem)


@asynccontextmanager
async def routine_model(base: Any, name: str) -> AsyncIterator[Any]:
    """The model the person chose for routines, next to the one of the window (D182)."""
    from zoro.intelligence.generative.hub import ModelHub

    timeout = httpx.Timeout(30.0, read=120.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        hub = ModelHub(
            client, store=base.store, verified_path=base.record_path, rate_limit_wait_s=30
        )
        await hub.initialize(ModelChoice.parse(name))
        yield hub
