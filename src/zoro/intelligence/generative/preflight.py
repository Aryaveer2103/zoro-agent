"""Startup check shared by `zoro` and `zoro-shell`: a hosted choice needs a stored key (D48)."""

import asyncio
import os
import sys

from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.intelligence.generative.registry import ModelChoice
from zoro.platform import PlatformUnavailable
from zoro.platform.secrets import store_name


def api_key_notice() -> str:
    return (
        "ZORO_API_KEY is set but ignored by zoro and zoro-shell; keys come from "
        f"{store_name()} (zoro-models add <provider>)."
    )


def store_unavailable() -> str:
    return f"Cannot read {store_name()}; model keys are unavailable."


# The texts for the running platform (on Windows exactly the pre-D127 constants).
API_KEY_NOTICE = api_key_notice()
STORE_UNAVAILABLE = store_unavailable()


def missing_key_message(provider: str) -> str:
    return f"No key stored for {provider}. Run: zoro-models add {provider}"


def startup_check(model: str, base_url: str) -> None:
    """Exits with status 2 before any session opens. Never reads the ZORO_API_KEY value."""
    if "ZORO_API_KEY" in os.environ:
        print(api_key_notice(), file=sys.stderr)
    choice = ModelChoice.parse(model, base_url=base_url)
    if not choice.needs_key:
        return
    try:
        key = asyncio.run(CredentialStore().get(choice.credential_id))
    except CredentialError as exc:
        print(
            str(exc) if isinstance(exc, PlatformUnavailable) else store_unavailable(),
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    if not key:
        print(missing_key_message(choice.provider.id), file=sys.stderr)
        raise SystemExit(2)
