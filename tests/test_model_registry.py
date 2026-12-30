import subprocess
import sys

import httpx
import pytest

from zoro.intelligence.generative.registry import PROVIDERS, ModelChoice, discover_models


def test_registry_has_one_immutable_spec_per_provider():
    assert {p.id for p in PROVIDERS} == {
        "openai",
        "anthropic",
        "xai",
        "google",
        "groq",
        "openrouter",
        "compatible",
        "ollama",
        "lmstudio",
        "chatgpt",
        "claude-code",
        "grok-build",
        "antigravity",
    }
    assert len(PROVIDERS) == 13
    for spec in PROVIDERS:
        assert spec.kind in ("native", "compatible")
        assert spec.auth_kind in ("none", "api_key", "oauth", "engine")
        assert spec.model_list_source in ("static", "/models endpoint")
        with pytest.raises((AttributeError, TypeError)):
            spec.id = "changed"


def test_registry_import_is_lazy():
    code = "import sys; import zoro.intelligence.generative.registry; "
    code += "assert not any(n in sys.modules for n in "
    code += "('httpx', 'keyring', 'openai', 'anthropic', 'google', "
    code += "'zoro.intelligence.generative.native'))"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True).returncode == 0


@pytest.mark.parametrize("value", ["bad:model", "groq:", "groq:a\n", "openai:"])
def test_bad_choices_are_rejected(value):
    with pytest.raises(ValueError):
        ModelChoice.parse(value)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@host/v1",
        "https://host/v1?key=abc",
        "https://host/v1#secret",
        "file:///x",
    ],
)
def test_custom_endpoint_cannot_leak_credentials_or_send_remote_cleartext(url):
    with pytest.raises(ValueError):
        ModelChoice.parse("compatible:model", base_url=url)


def test_named_routes_and_legacy_model_names():
    assert ModelChoice.parse("groq:openai/gpt-oss-120b").model == "openai/gpt-oss-120b"
    assert ModelChoice.parse("ollama:qwen3:4b").model == "qwen3:4b"
    assert ModelChoice.parse("openai-responses:gpt-4.1").adapter == "responses"
    assert (
        ModelChoice.parse("qwen3:4b", base_url="http://localhost:11434/v1").provider.id
        == "ollama"  # D48: a legacy string with a registered provider's URL maps to it.
    )
    a = ModelChoice.parse("compatible:m", base_url="https://a.example/v1")
    b = ModelChoice.parse("compatible:m", base_url="https://b.example/v1")
    assert a.credential_id != b.credential_id


async def test_discovery_is_bounded_and_sanitizes_endpoint_errors():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(
                200, json={"data": [{"id": "qwen3:4b"}, {"id": "bad\n"}, {"id": "qwen3:4b"}]}
            )
        )
    ) as client:
        assert await discover_models(client, ModelChoice.parse("ollama:qwen3:4b")) == ("qwen3:4b",)


def test_anthropic_prefers_compatible_with_explicit_native_route():
    choice = ModelChoice.parse("anthropic:claude-sonnet-5-5")
    assert choice.provider.kind == "compatible"
    assert choice.adapter == "compatible"
    native = ModelChoice.parse("anthropic-messages:claude-sonnet-5-5")
    assert native.adapter == "anthropic"
    assert native.credential_id == choice.credential_id
    assert native.record_id != choice.record_id


def test_operator_custom_endpoint_supports_remote_http_without_a_key():
    choice = ModelChoice.parse("compatible:model", base_url="http://model-server.example:8000/v1")
    assert choice.base_url == "http://model-server.example:8000/v1"
    assert not choice.needs_key
