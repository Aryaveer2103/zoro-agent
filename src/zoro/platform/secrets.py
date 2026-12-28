"""Linux key storage (D127 L1a): the Secret Service over D-Bus, through keyring's own backend.

Only `keyring.backends.SecretService.Keyring` is ever constructed. keyring's backend selection
(`keyring.get_keyring`, keyringrc, PYTHON_KEYRING_BACKEND) is never consulted, so nothing can
redirect a key to a plaintext, encrypted-file, null or environment backend. If no Secret Service
answers on the session bus the caller gets a typed refusal; there is no fallback.

Imported only on Linux, and only on a worker thread (the D-Bus calls block)."""

from contextlib import closing
from typing import Any

from zoro.platform import Feature, PlatformUnavailable, System, current

MAX_KEYS = 256  # The model hub's bound, as on Windows.
MAX_SCANNED = 4096  # Items whose attributes are examined during one enumeration.
UNREACHABLE = "no Secret Service answered on the session D-Bus (start gnome-keyring or KWallet)"

_STORE_NAMES = {
    System.WINDOWS: "Windows Credential Manager",
    System.LINUX: "the Secret Service keyring",
    System.OTHER: "the key store",
}


def store_name() -> str:
    """The key store's name for messages; on Windows exactly the text used before D127."""
    return _STORE_NAMES[current()]


def _real_keyring_class() -> Any:
    from keyring.backends.SecretService import Keyring

    return Keyring


_keyring_class = _real_keyring_class  # Tests replace this; see tests/conftest.py.


class SecretServiceVault:
    """The backend interface CredentialStore and GraphCredentials use, plus `keys(prefix)`."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    def get_password(self, service: str, username: str) -> Any:
        return self._backend.get_password(service, username)

    def set_password(self, service: str, username: str, password: str) -> None:
        self._backend.set_password(service, username, password)

    def delete_password(self, service: str, username: str) -> None:
        self._backend.delete_password(service, username)

    def keys(self, prefix: str, username: str = "api_key") -> dict[str, str]:
        """Secrets of `username` items whose service starts with `prefix`, keyed by the rest.
        Only matching items' secrets are read; other applications' secrets never are."""
        collection = self._backend.get_preferred_collection()
        found: dict[str, str] = {}
        with closing(collection.connection):
            for scanned, item in enumerate(collection.search_items({"username": username}), 1):
                if scanned > MAX_SCANNED:
                    raise ValueError("Secret Service item count exceeds the scan bound")
                service = item.get_attributes().get("service", "")
                if not isinstance(service, str) or not service.startswith(prefix):
                    continue
                if len(found) >= MAX_KEYS:
                    raise ValueError("Credential count exceeds the model hub bound")
                self._backend.unlock(item)
                found[service.removeprefix(prefix)] = item.get_secret().decode("utf-8")
        return found


def open_secret_service(feature: Feature) -> SecretServiceVault:
    """The Secret Service vault, or PlatformUnavailable(feature) naming why there is none."""
    try:
        cls = _keyring_class()
        # keyring's probe: SecretStorage present, session bus reachable, service answers.
        cls.priority  # noqa: B018
    except PlatformUnavailable as exc:
        raise PlatformUnavailable(feature, reason=exc.reason) from exc
    except Exception as exc:
        raise PlatformUnavailable(feature, reason=UNREACHABLE) from exc
    return SecretServiceVault(cls())
