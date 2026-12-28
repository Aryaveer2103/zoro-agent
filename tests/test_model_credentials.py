import threading
from uuid import uuid4

import pytest

from zoro.intelligence.generative.credentials import CredentialError, CredentialStore


class Vault:
    def __init__(self):
        self.data = {}
        self.threads = []

    def get_password(self, service, name):
        self.threads.append(threading.get_ident())
        return self.data.get((service, name))

    def set_password(self, service, name, key):
        self.threads.append(threading.get_ident())
        self.data[service, name] = key

    def keys(self, prefix):
        return {
            service.removeprefix(prefix): key
            for (service, name), key in self.data.items()
            if service.startswith(prefix)
        }

    def delete_password(self, service, name):
        self.threads.append(threading.get_ident())
        self.data.pop((service, name), None)


async def test_credential_lifecycle_uses_workers_and_never_represents_keys():
    vault = Vault()
    store = CredentialStore(backend=vault)
    key = uuid4().hex
    await store.set("groq", key)
    assert await store.get("groq") == key
    assert key not in repr(store)
    assert all(t != threading.get_ident() for t in vault.threads)
    await store.remove("groq")
    assert await store.get("groq") is None
    assert not vault.data


async def test_backend_failure_is_sanitized_with_no_exception_cause():
    key = uuid4().hex

    class Bad(Vault):
        def set_password(self, *args):
            raise RuntimeError(key)

    with pytest.raises(CredentialError) as error:
        await CredentialStore(backend=Bad()).set("groq", key)
    assert key not in str(error.value)
    assert error.value.__suppress_context__


async def test_cli_key_input_not_in_args_or_output(monkeypatch, capsys):
    from zoro.intelligence.generative import models_cli

    vault = Vault()
    key = uuid4().hex
    monkeypatch.setattr(models_cli, "CredentialStore", lambda: CredentialStore(backend=vault))
    monkeypatch.setattr(models_cli.getpass, "getpass", lambda prompt: key)
    assert await models_cli.run(["add", "groq"]) == 0
    assert await models_cli.run(["list"]) == 0
    assert await models_cli.run(["remove", "groq"]) == 0
    assert key not in str(capsys.readouterr())
    assert not vault.data


async def test_credential_exception_has_no_hidden_secret_context():
    key = uuid4().hex

    class Bad(Vault):
        def set_password(self, *args):
            raise RuntimeError(key)

    with pytest.raises(CredentialError) as error:
        await CredentialStore(backend=Bad()).set("groq", key)
    assert error.value.__context__ is None


async def test_purge_removes_every_zoro_key_and_prints_only_a_count(monkeypatch, capsys):
    # U.3 (D81): the uninstaller's "remove stored keys" option.
    from zoro.intelligence.generative import models_cli

    vault = Vault()
    store = CredentialStore(backend=vault)
    keys = [uuid4().hex, uuid4().hex]
    await store.set("groq", keys[0])
    await store.set("openai", keys[1])
    vault.data[("Other.App", "api_key")] = "kept"
    monkeypatch.setattr(models_cli, "CredentialStore", lambda: CredentialStore(backend=vault))
    assert await models_cli.run(["purge"]) == 0
    assert list(vault.data) == [("Other.App", "api_key")]
    out = capsys.readouterr()
    assert "Removed 2 Zoro keys" in out.out and not any(k in out.out + out.err for k in keys)


def test_only_a_test_namespace_can_replace_the_credential_service(monkeypatch):
    import importlib

    from zoro.intelligence.generative import credentials

    try:
        monkeypatch.setenv("ZORO_CREDENTIAL_TEST_SERVICE", "Zoro.Test." + "a" * 32)
        assert importlib.reload(credentials).SERVICE == "Zoro.Test." + "a" * 32
        monkeypatch.setenv("ZORO_CREDENTIAL_TEST_SERVICE", "Other.App")
        assert importlib.reload(credentials).SERVICE == "Zoro.ModelHub.v1"
    finally:
        monkeypatch.delenv("ZORO_CREDENTIAL_TEST_SERVICE")
        importlib.reload(credentials)
