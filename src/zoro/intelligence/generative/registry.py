"""Provider metadata only at import; HTTP and adapter imports are deferred."""

import re
from dataclasses import dataclass
from hashlib import sha256
from ipaddress import ip_address
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

if TYPE_CHECKING:
    import httpx


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    kind: Literal["compatible", "native"]
    base_url: str
    auth_kind: Literal["none", "api_key", "oauth", "engine"]
    model_list_source: Literal["static", "/models endpoint"]
    models: tuple[str, ...] = ()


PROVIDERS = (
    ProviderSpec(
        "openai", "compatible", "https://api.openai.com/v1", "api_key", "/models endpoint"
    ),
    ProviderSpec(
        "anthropic",
        "compatible",
        "https://api.anthropic.com/v1",
        "api_key",
        "static",
        ("claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"),
    ),
    ProviderSpec("xai", "compatible", "https://api.x.ai/v1", "api_key", "/models endpoint"),
    ProviderSpec(
        "google",
        "compatible",
        "https://generativelanguage.googleapis.com/v1beta/openai",
        "api_key",
        "/models endpoint",
    ),
    ProviderSpec(
        "groq", "compatible", "https://api.groq.com/openai/v1", "api_key", "/models endpoint"
    ),
    ProviderSpec(
        "openrouter", "compatible", "https://openrouter.ai/api/v1", "api_key", "/models endpoint"
    ),
    ProviderSpec("compatible", "compatible", "", "api_key", "/models endpoint"),
    ProviderSpec("ollama", "compatible", "http://localhost:11434/v1", "none", "/models endpoint"),
    ProviderSpec("lmstudio", "compatible", "http://localhost:1234/v1", "none", "/models endpoint"),
    # D146: "Continue with ChatGPT". Last, so that the URL alone still means an OpenAI key.
    ProviderSpec("chatgpt", "native", "https://api.openai.com/v1", "oauth", "/models endpoint"),
    # D173: the person's own agent program, a whole assistant and never a plain model. No address
    # and no key: it signs in by itself.
    ProviderSpec("claude-code", "native", "", "engine", "static"),
    ProviderSpec("grok-build", "native", "", "engine", "static"),  # D225
    ProviderSpec("antigravity", "native", "", "engine", "static"),
)
BY_ID = {p.id: p for p in PROVIDERS}
MAX_MODELS = 128
MAX_DISCOVERY_BYTES = 512 * 1024


def valid_model(value: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_./:@+-]{0,199}", value))


def endpoint(value: str) -> str:
    try:
        url = urlsplit(value)
        _ = url.port
        if (
            not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or any(c.isspace() for c in value)
            or url.scheme not in ("http", "https")
        ):
            raise ValueError
    except ValueError:
        raise ValueError(
            "Model endpoint needs HTTP(S) without credentials/query/fragment"
        ) from None
    return value.rstrip("/")


def _by_base_url(base_url: str) -> ProviderSpec:
    normalized = endpoint(base_url).casefold()
    for spec in PROVIDERS:
        if spec.base_url and spec.base_url.casefold() == normalized:
            return spec
    return BY_ID["compatible"]


@dataclass(frozen=True)
class ModelChoice:
    provider: ProviderSpec
    model: str
    base_url: str
    adapter: Literal["compatible", "anthropic", "responses", "chatgpt", "engine"] = "compatible"

    @classmethod
    def parse(cls, value: str, *, base_url: str | None = None) -> "ModelChoice":
        prefix, sep, model = value.partition(":")
        adapter: Literal["compatible", "anthropic", "responses", "chatgpt", "engine"]
        if prefix == "anthropic-messages":
            provider, adapter = BY_ID["anthropic"], "anthropic"
        elif prefix == "openai-responses":
            provider, adapter = BY_ID["openai"], "responses"
        elif prefix in BY_ID and sep:
            provider = BY_ID[prefix]
            adapter = (
                "chatgpt"
                if prefix == "chatgpt"
                else "engine"
                if provider.auth_kind == "engine"
                else "compatible"
            )
        elif base_url is not None:
            # D48: a legacy bare model string with a registered provider's URL uses its key.
            provider, adapter, model = _by_base_url(base_url), "compatible", value
        else:
            raise ValueError("Use provider:model from zoro-models list")
        if not valid_model(model):
            raise ValueError("Model name is empty or invalid")
        url = endpoint(base_url or "") if provider.id == "compatible" else provider.base_url
        return cls(provider, model, url, adapter)

    @property
    def id(self) -> str:
        prefix = self.provider.id
        if self.adapter == "responses":
            prefix = "openai-responses"
        elif self.adapter == "anthropic":
            prefix = "anthropic-messages"
        return f"{prefix}:{self.model}"

    @property
    def record_id(self) -> str:
        if self.provider.id == "compatible":
            return f"{self.credential_id}:{self.model}"
        return self.id

    @property
    def credential_id(self) -> str:
        if self.provider.id == "compatible":
            return "compatible-" + sha256(self.base_url.encode()).hexdigest()[:32]
        return self.provider.id

    @property
    def needs_key(self) -> bool:
        if self.provider.auth_kind in ("none", "engine") or self.provider.id == "compatible":
            return False
        url = urlsplit(self.base_url)
        if url.hostname == "localhost":
            return False
        try:
            return not ip_address(url.hostname or "").is_loopback
        except ValueError:
            return True


async def discover_models(
    client: "httpx.AsyncClient", choice: ModelChoice, key: str = ""
) -> tuple[str, ...]:
    if choice.provider.model_list_source == "static":
        return choice.provider.models
    import asyncio
    import json

    import httpx

    from zoro.intelligence.generative.base import ProviderError

    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async with client.stream(
                "GET",
                f"{choice.base_url}/models",
                headers={"Authorization": f"Bearer {key}"} if key else {},
            ) as response:
                response.raise_for_status()
                async for chunk in response.aiter_bytes(65536):
                    if len(body) + len(chunk) > MAX_DISCOVERY_BYTES:
                        raise ValueError
                    body.extend(chunk)
        data = json.loads(body)
        rows = data.get("data", [])
        if not isinstance(rows, list):
            raise ValueError
        models: list[str] = []
        for row in rows[:MAX_MODELS]:
            name = row.get("id") if isinstance(row, dict) else None
            if isinstance(name, str) and valid_model(name) and name not in models and name != key:
                models.append(name)
        return tuple(models)
    except (httpx.HTTPError, TimeoutError, ValueError, RecursionError, TypeError, AttributeError):
        raise ProviderError("provider_unavailable", "Model discovery unavailable") from None
