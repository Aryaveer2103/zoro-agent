"""Only Zoro's own OAuth slot, no enumeration, environment or foreign-app import."""

import asyncio
import json
import time
from typing import Any

from zoro import platform
from zoro.platform import Feature, PlatformUnavailable, System
from zoro.tools.base import ToolError

SERVICE = "Zoro.Connectors.v1.MicrosoftGraph"
SCOPES = frozenset({"Mail.ReadBasic", "Calendars.ReadBasic"})


class GraphCredentials:
    def __init__(self, backend: Any = None) -> None:
        self.backend = backend

    def _require(self) -> None:
        """D127: before any token work, so a missing store is never reported as "sign in"."""
        if self.backend is None and not platform.available(Feature.CONNECTOR_CREDENTIALS):
            refusal = platform.refusal(Feature.CONNECTOR_CREDENTIALS)
            raise ToolError(refusal.code, str(refusal)) from refusal

    async def _open_linux(self) -> None:
        """D127 L1a: the Secret Service, on a worker (D-Bus blocks); unreachable refuses typed."""
        if self.backend is not None or platform.current() is not System.LINUX:
            return
        from zoro.platform import secrets

        try:
            self.backend = await asyncio.to_thread(
                secrets.open_secret_service, Feature.CONNECTOR_CREDENTIALS
            )
        except PlatformUnavailable as exc:
            raise ToolError(exc.code, str(exc)) from exc

    def _vault(self) -> Any:
        if self.backend is None:
            from keyring.backends.Windows import WinVaultKeyring

            self.backend = WinVaultKeyring()  # type: ignore[no-untyped-call]
        return self.backend

    async def save_official_token(
        self, token: str, expires_in: int, scopes: frozenset[str]
    ) -> None:
        """Called only by Zoro's official authorization-code exchange, never a tool/result."""
        self._require()
        await self._open_linux()
        if (
            not token
            or len(token) > 8192
            or any(c.isspace() for c in token)
            or not 60 <= expires_in <= 86400
            or not scopes
            or not scopes <= SCOPES
        ):
            raise ToolError("connector_auth_required", "Invalid or over-scoped OAuth response")
        data = json.dumps(
            {
                "access_token": token,
                "expires_at": time.time() + expires_in,
                "scopes": sorted(scopes),
            }
        )
        try:
            await asyncio.to_thread(self._store, data)
        except Exception:
            raise ToolError(
                "connector_auth_required", "Cannot store Zoro OAuth credential"
            ) from None

    async def token(self) -> str:
        self._require()
        await self._open_linux()
        try:
            raw = await asyncio.to_thread(self._read)
            data = json.loads(raw or "{}")
            if time.time() + 30 >= data["expires_at"] or not frozenset(data["scopes"]) <= SCOPES:
                raise ValueError
            token = data["access_token"]
            if not isinstance(token, str) or not token or len(token) > 8192:
                raise ValueError
            return token
        except Exception:
            raise ToolError(
                "connector_auth_required", "Sign in through Zoro's official OAuth route"
            ) from None

    def _read(self) -> str | None:
        raw = self._vault().get_password(SERVICE, "oauth")
        return raw if isinstance(raw, str) and len(raw) <= 16384 else None

    def _store(self, data: str) -> None:
        self._vault().set_password(SERVICE, "oauth", data)
