"""Keys reside only in Windows Credential Manager (Linux: the Secret Service, D127 L1a).
No fallback backend or environment."""

import asyncio
import os
import re
from typing import Any, cast

from zoro import platform
from zoro.platform import Feature, PlatformUnavailable, System

# Tests of the installer use a throwaway namespace; nothing else can redirect the service.
_TEST_SERVICE = os.environ.get("ZORO_CREDENTIAL_TEST_SERVICE", "")
SERVICE = (
    _TEST_SERVICE
    if re.fullmatch(r"Zoro\.Test\.[0-9a-f]{32}", _TEST_SERVICE)
    else "Zoro.ModelHub.v1"
)


class CredentialError(Exception):
    pass


def _store() -> str:
    from zoro.platform.secrets import store_name

    return store_name()


class CredentialStoreUnavailable(PlatformUnavailable, CredentialError):
    """D127: no key store on this platform; still a CredentialError for existing callers."""


class CredentialStore:
    def __init__(self, *, backend: Any = None) -> None:
        self._backend = backend

    def _vault(self) -> Any:
        if self._backend is None:
            if not platform.available(Feature.MODEL_CREDENTIALS):
                raise CredentialStoreUnavailable(Feature.MODEL_CREDENTIALS)
            if platform.current() is System.LINUX:
                from zoro.platform import secrets

                try:
                    self._backend = secrets.open_secret_service(Feature.MODEL_CREDENTIALS)
                except PlatformUnavailable as exc:
                    raise CredentialStoreUnavailable(exc.feature, reason=exc.reason) from exc
                return self._backend
            from keyring.backends.Windows import WinVaultKeyring

            # keyring's Windows constructor has no annotations.
            self._backend = WinVaultKeyring()  # type: ignore[no-untyped-call]
        return self._backend

    def _call(self, method: str, name: str, *args: str) -> Any:
        try:
            return getattr(self._vault(), method)(SERVICE + "." + name, "api_key", *args)
        except CredentialStoreUnavailable:
            raise
        except Exception:
            pass
        raise CredentialError(f"{_store()} operation failed") from None

    async def get(self, name: str) -> str | None:
        value = await asyncio.to_thread(self._call, "get_password", name)
        return value if isinstance(value, str) else None

    async def set(self, name: str, key: str) -> None:
        if not key or len(key) > 2048 or any(c.isspace() for c in key):
            raise CredentialError(
                "Key must be nonempty, at most 2,048 characters, without whitespace"
            )
        if await self.get(name) is not None:
            await self.remove(name)
        await asyncio.to_thread(self._call, "set_password", name, key)

    async def remove(self, name: str) -> None:
        if await self.get(name) is not None:
            await asyncio.to_thread(self._call, "delete_password", name)

    def _keys(self) -> dict[str, str]:
        try:
            vault = self._vault()
            if hasattr(vault, "keys"):
                return dict(vault.keys(SERVICE + "."))
            from keyring.backends import Windows
            from keyring.backends.Windows import DecodingCredential

            # keyring selects pywin32-ctypes or pywin32 at import time.
            win32cred = cast(Any, Windows).win32cred
            pywintypes = cast(Any, Windows).pywintypes

            try:
                rows = win32cred.CredEnumerate(Filter=SERVICE + ".*")
            except pywintypes.error as error:
                if error.winerror == 1168:
                    return {}
                raise
            if len(rows) > 256:
                raise CredentialError("Credential count exceeds the model hub bound")
            return {
                row["TargetName"].removeprefix(SERVICE + "."): DecodingCredential(row).value
                for row in rows
                if row["TargetName"].startswith(SERVICE + ".") and row["UserName"] == "api_key"
            }
        except CredentialStoreUnavailable:
            raise
        except Exception:
            pass
        raise CredentialError(f"{_store()} enumeration failed") from None

    async def keys(self) -> dict[str, str]:
        return await asyncio.to_thread(self._keys)
