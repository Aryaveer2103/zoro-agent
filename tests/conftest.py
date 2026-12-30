"""Default tests never access the owner's model credentials."""

import faulthandler
import os
import sys

import pytest

# These need a working sandbox: Bubblewrap with user namespaces and a systemd user session on Linux,
# the WSL distribution on Windows. ZORO_TEST_WITHOUT_ISOLATION=1 leaves them out on a machine that
# has none. Without it they fail there: a broken sandbox must not look like a skipped test.
ISOLATED = {
    "test_agent_isolation_real",
    "test_agent_split_plane_real",
    "test_connector_mcp_real",
    "test_g8_gate",
    "test_gk_gate",
    "test_isolated_browser_real",
    "test_isolation_real",
    "test_knight_isolation_real",
    "test_p8_review",
    "test_tsuite_runner_real",
}


def pytest_collection_modifyitems(items):
    # Windows cannot hold such a name, and a log cannot show it: give the parameter an `id`.
    huge = [item.nodeid[:100] for item in items if len(item.nodeid) > 8000]
    assert not huge, f"Test names over 8,000 characters: {huge}"
    if os.environ.get("ZORO_TEST_WITHOUT_ISOLATION") != "1":
        return
    for item in items:
        if item.path.stem in ISOLATED:
            item.add_marker(pytest.mark.skip(reason="no sandbox on this machine"))


@pytest.hookimpl(trylast=True)
def pytest_unconfigure():
    """A thread or a program that a test left behind must not keep the tests from ending."""
    if sys.__stderr__ is not None:
        faulthandler.dump_traceback_later(60, exit=True, file=sys.__stderr__)


@pytest.fixture(autouse=True)
def offline_hub_credentials(monkeypatch):
    from zoro.intelligence.generative import hub

    class EmptyStore:
        async def keys(self):
            return {}

        async def get(self, name):
            return None

    monkeypatch.setattr(hub, "CredentialStore", EmptyStore)


@pytest.fixture(autouse=True)
def offline_secret_service(request, monkeypatch):
    """D127 L1a: on Linux no default test reaches the owner's Secret Service. Only tests marked
    `linux_keyring` (run explicitly by the owner) use the real backend."""
    if request.node.get_closest_marker("linux_keyring") is not None:
        return
    from zoro.platform import Feature, PlatformUnavailable, secrets

    def disabled():
        raise PlatformUnavailable(
            Feature.MODEL_CREDENTIALS, reason="the real Secret Service is disabled in default tests"
        )

    monkeypatch.setattr(secrets, "_keyring_class", disabled)


@pytest.fixture(autouse=True)
def no_real_agent_program(monkeypatch, tmp_path):
    """D173: no default test starts the owner's own Claude Code. Tests give a stand-in's path."""
    from zoro.engines import orders
    from zoro.engines.claude_code import ClaudeCode

    real = ClaudeCode.find
    monkeypatch.setattr(ClaudeCode, "find", lambda self: real(self) if self._program else None)
    monkeypatch.setattr(orders, "record_path", lambda: tmp_path / "engines-left.json")


@pytest.fixture(autouse=True)
def no_real_notification(monkeypatch):
    """D228: a start that fails tells the person through the desktop; never the owner's here."""
    from zoro import notify

    monkeypatch.setattr(notify, "_show", lambda title, notice: False)
