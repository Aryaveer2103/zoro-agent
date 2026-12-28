"""D127 / L0: the one platform seam. Windows keeps every feature; elsewhere each refuses, typed."""

import asyncio
import sys

import pytest

from zoro import platform
from zoro.platform import Feature, PlatformUnavailable, System


def test_system_follows_sys_platform(monkeypatch):
    for value, expected in (("win32", System.WINDOWS), ("linux", System.LINUX)):
        monkeypatch.setattr(sys, "platform", value)
        assert platform.current() is expected
    monkeypatch.setattr(sys, "platform", "darwin")
    assert platform.current() is System.OTHER


def test_windows_keeps_every_feature(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    for feature in Feature:
        assert platform.available(feature)
        platform.require(feature)  # Never raises on Windows: its behaviour is unchanged.


# Each Linux port stage adds its features here together with their implementation (D127.4).
LINUX_IMPLEMENTED = {
    Feature.MODEL_CREDENTIALS,  # L1a
    Feature.CONNECTOR_CREDENTIALS,  # L1a
    Feature.WORKSPACE,  # L1b
    Feature.ISOLATION,  # L1c (the knight browser stays Windows-only)
    Feature.SHELL,  # L2 (no global hotkey on Wayland)
    Feature.VOICE,  # L3
    Feature.DESKTOP,  # L4 (D141)
}


def test_linux_implements_exactly_the_finished_stages(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert {f for f in Feature if platform.available(f)} == LINUX_IMPLEMENTED


@pytest.fixture
def no_implementation(monkeypatch):
    """A platform with no implementation of any feature, for the refusal paths themselves."""
    monkeypatch.setattr(sys, "platform", "darwin")


@pytest.mark.parametrize("value", ["linux", "darwin"])
def test_unimplemented_features_refuse_typed(monkeypatch, value):
    monkeypatch.setattr(sys, "platform", value)
    for feature in Feature:
        if value == "linux" and feature in LINUX_IMPLEMENTED:
            continue
        assert not platform.available(feature)
        with pytest.raises(PlatformUnavailable) as caught:
            platform.require(feature)
        assert caught.value.feature is feature
        assert caught.value.code == "platform_unavailable"
        assert str(caught.value).endswith(f"is unavailable on this platform ({value})")


def test_refusal_names_the_feature_and_the_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    refusal = platform.refusal(Feature.WORKSPACE)
    assert isinstance(refusal, PlatformUnavailable)
    assert str(refusal) == "workspace folder access is unavailable on this platform (linux)"
    assert refusal.system is System.LINUX


@pytest.mark.skipif(sys.platform == "win32", reason="checks the refusal off Windows")
class TestEntryPointsRefuseOffWindows:
    """Each Windows-only entry refuses with the seam's typed error, never a weaker fallback."""

    def test_model_key_store_refuses_typed_and_is_still_a_credential_error(self, no_implementation):
        from zoro.intelligence.generative.credentials import CredentialError, CredentialStore

        for call in (lambda: CredentialStore().get("openai"), lambda: CredentialStore().keys()):
            with pytest.raises(PlatformUnavailable) as caught:
                asyncio.run(call())
            assert isinstance(caught.value, CredentialError)
            assert caught.value.feature is Feature.MODEL_CREDENTIALS

    def test_injected_key_backend_is_not_a_platform_question(self):
        from zoro.intelligence.generative.credentials import CredentialStore

        class Memory:
            def get_password(self, service, user):
                return "k"

        assert asyncio.run(CredentialStore(backend=Memory()).get("openai")) == "k"

    def test_keyless_local_model_still_starts_without_a_key_store(
        self, no_implementation, tmp_path
    ):
        import httpx

        from zoro.intelligence.generative.credentials import CredentialStore
        from zoro.intelligence.generative.hub import ModelHub
        from zoro.intelligence.generative.registry import ModelChoice

        async def run():
            async with httpx.AsyncClient() as client:
                hub = ModelHub(
                    client, store=CredentialStore(), verified_path=tmp_path / "verified.json"
                )
                await hub.initialize(ModelChoice.parse("ollama:qwen3:4b"))
                return hub

        assert asyncio.run(run()) is not None

    def test_a_model_that_needs_a_key_refuses_typed(self, no_implementation, tmp_path):
        import httpx

        from zoro.intelligence.generative.credentials import CredentialStore
        from zoro.intelligence.generative.hub import ModelHub
        from zoro.intelligence.generative.registry import ModelChoice

        async def run():
            async with httpx.AsyncClient() as client:
                hub = ModelHub(
                    client, store=CredentialStore(), verified_path=tmp_path / "verified.json"
                )
                await hub.initialize(ModelChoice.parse("openai:gpt-5"))

        with pytest.raises(PlatformUnavailable) as caught:
            asyncio.run(run())
        assert caught.value.feature is Feature.MODEL_CREDENTIALS

    def test_startup_check_prints_the_platform_refusal(self, no_implementation, capsys):
        import importlib

        from zoro.intelligence.generative import preflight

        # test_model_credentials reloads the credentials module; rebind preflight to its classes.
        preflight = importlib.reload(preflight)
        with pytest.raises(SystemExit) as caught:
            preflight.startup_check("openai:gpt-5", "")
        assert caught.value.code == 2
        assert "unavailable on this platform" in capsys.readouterr().err

    def test_connector_sign_in_store_refuses_typed(self, no_implementation):
        from zoro.connectors.credentials import GraphCredentials
        from zoro.tools.base import ToolError

        with pytest.raises(ToolError) as caught:
            asyncio.run(GraphCredentials().token())
        assert caught.value.code == "platform_unavailable"
        assert isinstance(caught.value.__cause__, PlatformUnavailable)

    def test_workspace_grant_refuses_typed(self, no_implementation, tmp_path):
        from zoro.tools.workspace.capability import (
            WorkspaceCapability,
            WorkspaceConfigurationError,
        )

        with pytest.raises(PlatformUnavailable) as caught:
            asyncio.run(WorkspaceCapability.open(tmp_path))
        assert isinstance(caught.value, WorkspaceConfigurationError)
        assert caught.value.feature is Feature.WORKSPACE

    def test_workspace_write_grant_refuses_typed(self, no_implementation, tmp_path):
        from zoro.tools.workspace.capability import WorkspaceConfigurationError
        from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

        with pytest.raises(PlatformUnavailable) as caught:
            asyncio.run(WorkspaceWriteCapability.open(tmp_path))
        assert isinstance(caught.value, WorkspaceConfigurationError)

    def test_workspace_handle_layer_refuses_with_its_own_code(self, no_implementation):
        from zoro.tools.base import ToolError
        from zoro.tools.workspace import windows

        windows._api.cache_clear()
        with pytest.raises(ToolError) as caught:
            windows._api()
        assert caught.value.code == "workspace_unavailable"
        assert "unavailable on this platform" in str(caught.value)

    def test_isolation_never_launches_a_host_command(
        self, no_implementation, tmp_path, monkeypatch
    ):
        from zoro.isolation.backend import WslIsolation
        from zoro.tools.base import ToolError

        launched = []
        monkeypatch.setattr(asyncio, "create_subprocess_exec", lambda *a, **k: launched.append(a))
        with pytest.raises(ToolError) as caught:
            WslIsolation._prefix(object.__new__(WslIsolation))
        assert caught.value.code == "isolation_unavailable"
        assert "unavailable on this platform" in str(caught.value)
        assert launched == []

    def test_session_refuses_isolation_config_before_reading_it(self, no_implementation, tmp_path):
        from zoro.agent.runtime import RuntimeConfig
        from zoro.session import open_session

        async def run():
            async with open_session(
                RuntimeConfig(),
                model="ollama:qwen3:4b",
                base_url="",
                api_key="",
                artifact_root=tmp_path,
                headless=True,
                phase8_config=tmp_path / "absent.json",
                browser_factory=lambda **_: pytest.fail("browser must not open"),
            ):
                pass

        with pytest.raises(PlatformUnavailable) as caught:
            asyncio.run(run())
        assert caught.value.feature is Feature.ISOLATION

    def test_real_desktop_controller_refuses_but_an_injected_backend_does_not(
        self, no_implementation
    ):
        from zoro.desktop.apps import AllowList
        from zoro.desktop.backend import DesktopError
        from zoro.desktop.service import DesktopController

        async def enter(controller):
            async with controller:
                pass

        allow = AllowList(apps=())
        with pytest.raises(DesktopError) as caught:
            asyncio.run(enter(DesktopController(allow)))
        assert caught.value.code == "platform_unavailable"
        assert isinstance(caught.value.__cause__, PlatformUnavailable)

    def test_observation_of_programs_refuses(self):
        from zoro.autonomy.observe import real_foreground

        with pytest.raises(PlatformUnavailable) as caught:
            real_foreground()
        assert caught.value.feature is Feature.OBSERVATION

    @pytest.mark.parametrize(
        ("module", "feature"),
        [
            ("zoro.shell.app", Feature.SHELL),
            ("zoro.launch", Feature.SHELL),
            ("zoro.voice.models", Feature.VOICE),
            ("zoro.voice.evaluate", Feature.VOICE),
        ],
    )
    def test_windows_only_programs_exit_with_the_refusal(
        self, no_implementation, module, feature, monkeypatch, capsys
    ):
        import importlib

        monkeypatch.setattr(sys, "argv", [module])
        with pytest.raises(SystemExit) as caught:
            importlib.import_module(module).main()
        assert caught.value.code not in (0, None)
        assert str(platform.refusal(feature)) in capsys.readouterr().err

    def test_hotkey_refuses_before_loading_user32(self):
        from zoro.shell.hotkey import _user32

        with pytest.raises(PlatformUnavailable) as caught:
            _user32()
        assert caught.value.feature is Feature.HOTKEY

    def test_single_instance_refuses_before_loading_kernel32(self, no_implementation):
        from zoro.shell.instance import SingleInstance

        with pytest.raises(PlatformUnavailable) as caught:
            SingleInstance("Zoro.Test").acquire()
        assert caught.value.feature is Feature.SHELL
