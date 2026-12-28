"""D127 L1a: Linux keys live only in the Secret Service, through keyring's own backend.

Every test here injects a fake Secret Service collection beneath keyring's real backend code,
so keyring's own get/set/delete logic runs; no test reaches the owner's keyring. The one
real-store test is behind the `linux_keyring` marker (the owner runs it explicitly).
"""

import sys
from uuid import uuid4

import pytest

from zoro import platform
from zoro.platform import Feature, PlatformUnavailable

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="Linux Secret Service backend"
)


class _Connection:
    def __init__(self):
        self.closed = 0

    def close(self):
        self.closed += 1


class _Item:
    def __init__(self, collection, label, attributes, secret):
        self.collection = collection
        self.label = label
        self.attributes = dict(attributes)
        self.secret = secret.encode() if isinstance(secret, str) else secret

    def get_attributes(self):
        return dict(self.attributes)

    def get_secret(self):
        self.collection.secret_reads.append(self.attributes.get("service"))
        return self.secret

    def is_locked(self):
        return self.collection.locked

    def unlock(self):
        if not self.collection.refuse_unlock:
            self.collection.locked = False

    def delete(self):
        self.collection.items.remove(self)


class _Collection:
    def __init__(self):
        self.items: list[_Item] = []
        self.secret_reads: list[str | None] = []
        self.locked = False
        self.refuse_unlock = False
        self.connection = _Connection()

    def is_locked(self):
        return self.locked

    def unlock(self):
        if not self.refuse_unlock:
            self.locked = False

    def search_items(self, attributes):
        return [
            item
            for item in list(self.items)
            if all(item.attributes.get(k) == v for k, v in attributes.items())
        ]

    def create_item(self, label, attributes, secret, replace=False):
        if replace:
            for item in self.search_items(attributes):
                item.delete()
        self.items.append(_Item(self, label, attributes, secret))


@pytest.fixture
def secret_service(monkeypatch):
    """A fake Secret Service collection under keyring's real SecretService.Keyring."""
    from keyring.backends import SecretService
    from keyring.errors import KeyringLocked

    from zoro.platform import secrets

    collection = _Collection()

    class FakeKeyring(SecretService.Keyring):
        priority = 5  # Reachable: the real classproperty would probe the session bus.

        def get_preferred_collection(self):
            collection.connection = _Connection()
            if collection.is_locked():
                collection.unlock()
                if collection.is_locked():
                    raise KeyringLocked("Failed to unlock the collection!")
            return collection

    monkeypatch.setattr(secrets, "_keyring_class", lambda: FakeKeyring)
    return collection


def _on(monkeypatch, value):
    monkeypatch.setattr(sys, "platform", value)


def test_linux_now_implements_key_storage_and_nothing_else_changed(monkeypatch):
    _on(monkeypatch, "linux")
    assert platform.available(Feature.MODEL_CREDENTIALS)
    assert platform.available(Feature.CONNECTOR_CREDENTIALS)
    _on(monkeypatch, "darwin")
    assert not platform.available(Feature.MODEL_CREDENTIALS)


def test_store_name_keeps_windows_bytes_and_names_the_secret_service(monkeypatch):
    from zoro.platform.secrets import store_name

    _on(monkeypatch, "win32")
    assert store_name() == "Windows Credential Manager"
    _on(monkeypatch, "linux")
    assert store_name() == "the Secret Service keyring"
    assert "Windows" not in store_name()


async def test_model_key_lifecycle_through_the_secret_service(secret_service):
    from zoro.intelligence.generative.credentials import SERVICE, CredentialStore

    store = CredentialStore()
    key = uuid4().hex
    await store.set("groq", key)
    assert await store.get("groq") == key
    (item,) = secret_service.items
    assert item.attributes["service"] == SERVICE + ".groq"
    assert item.attributes["username"] == "api_key"
    assert await store.keys() == {"groq": key}
    await store.remove("groq")
    assert await store.get("groq") is None
    assert secret_service.items == []


async def test_enumeration_is_prefix_bound_and_never_reads_foreign_secrets(secret_service):
    from zoro.intelligence.generative.credentials import SERVICE, CredentialStore

    secret_service.create_item("x", {"service": "Other.App.groq", "username": "api_key"}, "f1")
    secret_service.create_item("y", {"service": SERVICE + ".groq", "username": "oauth"}, "f2")
    secret_service.create_item("z", {"service": SERVICE + ".openai", "username": "api_key"}, "k")
    assert await CredentialStore().keys() == {"openai": "k"}
    assert secret_service.secret_reads == [SERVICE + ".openai"]


async def test_enumeration_over_the_hub_bound_refuses(secret_service):
    from zoro.intelligence.generative.credentials import SERVICE, CredentialError, CredentialStore

    for n in range(257):
        secret_service.create_item("k", {"service": f"{SERVICE}.p{n}", "username": "api_key"}, "v")
    with pytest.raises(CredentialError):
        await CredentialStore().keys()


async def test_locked_collection_that_stays_locked_is_a_credential_error(secret_service):
    from zoro.intelligence.generative.credentials import CredentialError, CredentialStore

    secret_service.locked = True
    secret_service.refuse_unlock = True
    with pytest.raises(CredentialError) as caught:
        await CredentialStore().get("groq")
    assert not isinstance(caught.value, PlatformUnavailable)
    assert "Windows" not in str(caught.value)


async def test_unreachable_secret_service_refuses_typed_with_no_fallback(monkeypatch, tmp_path):
    import keyring
    import secretstorage

    from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
    from zoro.platform import secrets

    def no_bus(*args, **kwargs):
        raise secretstorage.exceptions.SecretServiceNotAvailableException("no bus")

    monkeypatch.setattr(secrets, "_keyring_class", secrets._real_keyring_class)
    monkeypatch.setattr(secretstorage, "dbus_init", no_bus)
    # A keyring config or environment variable must not redirect keys anywhere else.
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setenv("ZORO_API_KEY", "must-not-be-used")
    monkeypatch.setattr(keyring, "get_keyring", lambda: pytest.fail("keyring selection used"))
    for call in (
        lambda: CredentialStore().get("groq"),
        lambda: CredentialStore().keys(),
        lambda: CredentialStore().set("groq", "k"),
    ):
        with pytest.raises(PlatformUnavailable) as caught:
            await call()
        assert isinstance(caught.value, CredentialError)
        assert caught.value.feature is Feature.MODEL_CREDENTIALS
        assert "Secret Service" in str(caught.value)
    assert list(tmp_path.iterdir()) == []


async def test_backend_failure_text_names_the_linux_store(secret_service, monkeypatch):
    from zoro.intelligence.generative.credentials import CredentialError, CredentialStore

    def boom(*args, **kwargs):
        raise RuntimeError("dbus said no")

    monkeypatch.setattr(secret_service, "search_items", boom)
    with pytest.raises(CredentialError) as caught:
        await CredentialStore().get("groq")
    assert str(caught.value) == "the Secret Service keyring operation failed"
    with pytest.raises(CredentialError) as caught:
        await CredentialStore().keys()
    assert str(caught.value) == "the Secret Service keyring enumeration failed"


async def test_zoro_models_add_list_remove_purge_on_linux(secret_service, monkeypatch, capsys):
    from zoro.intelligence.generative import models_cli

    key = uuid4().hex
    monkeypatch.setattr(models_cli.getpass, "getpass", lambda prompt: key)
    assert await models_cli.run(["add", "groq"]) == 0
    assert await models_cli.run(["list"]) == 0
    listed = capsys.readouterr().out
    assert "Key stored in the Secret Service keyring" in listed
    assert "groq: key stored" in listed
    assert await models_cli.run(["remove", "groq"]) == 0
    assert "Key removed from the Secret Service keyring" in capsys.readouterr().out
    assert await models_cli.run(["add", "openai"]) == 0
    assert await models_cli.run(["purge"]) == 0
    out = capsys.readouterr().out
    assert "Removed 1 Zoro keys from the Secret Service keyring" in out
    assert key not in out
    assert secret_service.items == []
    assert "Windows" not in out


async def test_zoro_models_failure_text_on_linux(secret_service, monkeypatch, capsys):
    from zoro.intelligence.generative import models_cli

    secret_service.locked = True
    secret_service.refuse_unlock = True
    assert await models_cli.run(["list"]) == 1
    err = capsys.readouterr().err
    assert "Windows" not in err
    assert "Secret Service" in err


async def test_zoro_models_strings_unchanged_on_windows(monkeypatch, capsys):
    from zoro.intelligence.generative import models_cli
    from zoro.intelligence.generative.credentials import CredentialStore

    class Memory:
        data: dict = {}

        def get_password(self, service, name):
            return self.data.get((service, name))

        def set_password(self, service, name, key):
            self.data[service, name] = key

        def delete_password(self, service, name):
            self.data.pop((service, name), None)

    vault = Memory()
    _on(monkeypatch, "win32")
    monkeypatch.setattr(models_cli, "CredentialStore", lambda: CredentialStore(backend=vault))
    monkeypatch.setattr(models_cli.getpass, "getpass", lambda prompt: "k")
    assert await models_cli.run(["add", "groq"]) == 0
    assert await models_cli.run(["remove", "groq"]) == 0
    assert capsys.readouterr().out == (
        "Key stored in Windows Credential Manager\nKey removed from Windows Credential Manager\n"
    )


def test_preflight_and_shell_strings_follow_the_platform(monkeypatch):
    from zoro.intelligence.generative import preflight

    _on(monkeypatch, "win32")
    assert preflight.api_key_notice() == (
        "ZORO_API_KEY is set but ignored by zoro and zoro-shell; keys come from "
        "Windows Credential Manager (zoro-models add <provider>)."
    )
    assert preflight.store_unavailable() == (
        "Cannot read Windows Credential Manager; model keys are unavailable."
    )
    _on(monkeypatch, "linux")
    assert "Windows" not in preflight.api_key_notice() + preflight.store_unavailable()
    assert "Secret Service" in preflight.store_unavailable()


def test_startup_check_reads_the_linux_store(secret_service, capsys):
    from zoro.intelligence.generative.preflight import startup_check

    with pytest.raises(SystemExit) as caught:
        startup_check("groq:llama-3.3-70b-versatile", "")
    assert caught.value.code == 2
    assert "No key stored for groq" in capsys.readouterr().err


async def test_connector_token_round_trip_through_the_secret_service(secret_service):
    from zoro.connectors.credentials import SERVICE, GraphCredentials

    credentials = GraphCredentials()
    await credentials.save_official_token("tok" + uuid4().hex, 3600, frozenset({"Mail.ReadBasic"}))
    assert (await credentials.token()).startswith("tok")
    (item,) = secret_service.items
    assert item.attributes == {
        "service": SERVICE,
        "username": "oauth",
        "application": item.attributes["application"],
    }


async def test_connector_store_unreachable_refuses_typed(monkeypatch):
    import secretstorage

    from zoro.connectors.credentials import GraphCredentials
    from zoro.platform import secrets
    from zoro.tools.base import ToolError

    def no_bus(*args, **kwargs):
        raise secretstorage.exceptions.SecretServiceNotAvailableException("no bus")

    monkeypatch.setattr(secrets, "_keyring_class", secrets._real_keyring_class)
    monkeypatch.setattr(secretstorage, "dbus_init", no_bus)
    with pytest.raises(ToolError) as caught:
        await GraphCredentials().token()
    assert caught.value.code == "platform_unavailable"
    assert isinstance(caught.value.__cause__, PlatformUnavailable)
    assert "Secret Service" in str(caught.value)


async def test_hub_sees_linux_keys(secret_service, tmp_path):
    import httpx

    from zoro.intelligence.generative.credentials import CredentialStore
    from zoro.intelligence.generative.hub import ModelHub

    await CredentialStore().set("groq", "k" * 20)
    async with httpx.AsyncClient() as client:
        hub = ModelHub(client, store=CredentialStore(), verified_path=tmp_path / "v.json")
        await hub.initialize(None)
        assert (await hub.keys_present()).get("groq")


def test_shell_view_names_the_linux_store_only_off_windows(monkeypatch):
    from zoro.shell.core import key_store_view

    _on(monkeypatch, "win32")
    assert key_store_view() == {}
    _on(monkeypatch, "linux")
    assert key_store_view() == {"key_store": "the Secret Service keyring", "platform": "linux"}


def test_default_tests_never_reach_the_real_secret_service():
    """conftest replaces the real backend for every test without the linux_keyring marker."""
    from zoro.platform import secrets

    with pytest.raises(PlatformUnavailable) as caught:
        secrets.open_secret_service(Feature.MODEL_CREDENTIALS)
    assert "disabled in default tests" in str(caught.value)


@pytest.mark.linux_keyring
def test_real_secret_service_round_trip():
    """Owner-run: `pytest -m linux_keyring tests/test_linux_credentials.py`. Uses a throwaway
    `Zoro.Test.<hex>` service; nothing else is read, listed or deleted."""
    from zoro.platform import secrets

    vault = secrets.open_secret_service(Feature.MODEL_CREDENTIALS)
    service = f"Zoro.Test.{uuid4().hex}"
    key = uuid4().hex
    try:
        vault.set_password(service + ".groq", "api_key", key)
        assert vault.get_password(service + ".groq", "api_key") == key
        assert vault.keys(service + ".") == {"groq": key}
    finally:
        vault.delete_password(service + ".groq", "api_key")
    assert vault.get_password(service + ".groq", "api_key") is None
    assert vault.keys(service + ".") == {}
