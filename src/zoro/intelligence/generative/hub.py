"""Manual provider choice; the shell serializes switches against tasks."""

import asyncio
from collections.abc import Awaitable, Callable
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import httpx

from zoro.intelligence.generative.base import (
    Generation,
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)
from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.intelligence.generative.registry import PROVIDERS, ModelChoice, discover_models
from zoro.intelligence.generative.verified import VerifiedModels
from zoro.intelligence.generative.verified import verified_path as default_verified_path
from zoro.intelligence.generative.writing import FIRST_STEP
from zoro.platform import PlatformUnavailable

if TYPE_CHECKING:
    from zoro.engines.base import Engine, EngineStatus
    from zoro.intelligence.generative.chatgpt import ChatGPT

MAX_CHOICES = 256
KEYS_CLOSED = (
    "Your keyring does not answer, so no key can be read or saved. Start and unlock GNOME Keyring "
    "or KWallet, then start Zoro again. Models on this computer work without it."
)


EFFORT: dict[str, Literal["low", "medium", "high"]] = {
    "Fast": "low",
    "Balanced": "medium",
    "Deep": "high",
}


class ModelHub:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        store: CredentialStore | None = None,
        verified_path: Path | None = None,
        action_format: Literal["json_object", "tools"] = "tools",
        rate_limit_wait_s: float = 0,
    ) -> None:
        self.client = client
        self.store = store or CredentialStore()
        self.record_path = verified_path or default_verified_path()
        self.action_format = action_format
        self.rate_limit_wait_s = rate_limit_wait_s
        self._keys: dict[str, str] = {}
        self.key_problem: str | None = None
        self._choices: dict[str, ModelChoice] = {}
        self._selected: ModelChoice | None = None
        self._effort: str | None = None
        self._active: GenerativeModelProvider | None = None
        self._active_key: str | None = None
        self._verified: VerifiedModels | None = None
        self._engine_status: dict[str, EngineStatus] = {}

    async def initialize(self, choice: ModelChoice | None) -> None:
        """None (U.2, D78): the shell's first start before the person chose a model."""
        self._verified = await asyncio.to_thread(VerifiedModels, self.record_path)
        try:
            self._keys = await self.store.keys()
        except (CredentialError, PlatformUnavailable):
            # No key store here (D127), or it is locked. Keyless local models still run; choosing
            # a model that reads a key asks the store again and refuses with its typed error.
            self._keys = {}
            self.key_problem = KEYS_CLOSED
        for spec in PROVIDERS:
            for model in spec.models:
                candidate = ModelChoice.parse(f"{spec.id}:{model}")
                self._choices[candidate.id] = candidate
                if spec.id == "anthropic":
                    native = ModelChoice(spec, model, spec.base_url, "anthropic")
                    self._choices[native.id] = native
        if choice is None:
            return
        if self.scrub(choice.id) != choice.id or self.scrub(choice.base_url) != choice.base_url:
            raise ValueError("Model configuration contains secret material")
        if choice.adapter == "chatgpt":
            try:
                available = await self.chatgpt.models()
            except ProviderError:
                if not await self.chatgpt.signed_in():
                    raise ValueError("Choose a model after signing in to ChatGPT") from None
                # No connection yet: keep what the person chose. `discover` looks again.
                available = (choice.model,)
            if choice.model not in available:
                raise ValueError("Choose another model from your ChatGPT list")
        self._choices[choice.id] = choice
        await self.switch(choice.id)

    async def discover(self) -> None:
        async def one(choice: ModelChoice) -> None:
            try:
                if choice.adapter == "chatgpt":
                    models = await self.chatgpt.models()
                    self._clear_chatgpt_choices()
                else:
                    models = await discover_models(
                        self.client, choice, self._keys.get(choice.credential_id, "")
                    )
            except ProviderError:
                return
            for name in models:
                if len(self._choices) >= MAX_CHOICES:
                    break
                candidate = ModelChoice(choice.provider, name, choice.base_url, choice.adapter)
                # Providers cannot send credentials into model labels.
                if self.scrub(candidate.id) != candidate.id:
                    continue
                self._choices[candidate.id] = candidate
                if choice.provider.id == "openai" and len(self._choices) < MAX_CHOICES:
                    native = ModelChoice(choice.provider, name, choice.base_url, "responses")
                    self._choices[native.id] = native

        seeds = [
            ModelChoice.parse(f"{s.id}:placeholder")
            for s in PROVIDERS
            if s.id != "compatible"
            and s.auth_kind != "engine"
            and (s.auth_kind == "none" or s.id in self._keys)
        ]
        if self._selected is not None and self._selected.provider.id == "compatible":
            seeds.append(self._selected)
        await asyncio.gather(self.engine_status(), *(one(c) for c in seeds))
        self._clear_missing_selection()
        chosen = self._selected
        if chosen is not None and self._effort is None and self._supports_effort(chosen):
            await self.switch(chosen.id)  # Chosen before the list was known: Balanced from now on.

    async def switch(self, choice_id: str, *, effort: str | None = None) -> None:
        choice, key, provider = await self._build(choice_id, effort=effort)
        self._effort = (effort or "Balanced") if self._supports_effort(choice) else None
        self._active, self._selected, self._active_key = provider, choice, key

    def _supports_effort(self, choice: ModelChoice) -> bool:
        if choice.adapter == "engine":
            return not choice.model.startswith("claude-haiku")
        return choice.adapter == "chatgpt" and choice.model in self.chatgpt.effort_models

    @cached_property
    def engines(self) -> "dict[str, Engine]":
        """The person's own agent programs that Zoro may offer (docs/ENGINES.md)."""
        from zoro.engines.claude_code import ClaudeCode

        found: list[Engine] = [ClaudeCode()]
        return {engine.id: engine for engine in found}

    async def engine_status(self) -> "dict[str, EngineStatus]":
        """Asks each program, and lists the models of those that are ready."""
        told = {}
        for name, engine in self.engines.items():
            told[name] = status = await engine.status()
            if status.ready:
                for model in engine.models:
                    choice = ModelChoice.parse(f"{name}:{model}")
                    self._choices[choice.id] = choice
        self._engine_status = told
        return told

    @property
    def active(self) -> GenerativeModelProvider | None:
        return self._active

    async def _build(
        self, choice_id: str, *, effort: str | None = None
    ) -> tuple[ModelChoice, str | None, GenerativeModelProvider]:
        choice = self._choices.get(choice_id)
        if choice is None:
            raise ValueError("Choose a model from the picker")
        if effort is not None and (effort not in EFFORT or not self._supports_effort(choice)):
            raise ValueError("Choose an available effort")
        key = self._keys.get(choice.credential_id)
        if choice.provider.auth_kind not in ("none", "engine"):
            try:
                key = await self.store.get(choice.credential_id)
            except (CredentialError, PlatformUnavailable):
                if choice.needs_key:
                    raise
                key = None  # A model on this computer: a key is optional (D168).
            if key:
                self._keys[choice.credential_id] = key
            elif choice.needs_key:
                raise ValueError("No key stored; use zoro-models add for this provider")
        provider: GenerativeModelProvider
        if choice.adapter == "engine":
            from zoro.engines.base import EngineModel

            deep = EFFORT[effort or "Balanced"] if self._supports_effort(choice) else None
            provider = EngineModel(self.engines[choice.provider.id], choice.model, deep)
        elif choice.adapter == "chatgpt":
            from zoro.intelligence.generative.chatgpt import ChatGPTProvider

            level = EFFORT[effort or "Balanced"] if self._supports_effort(choice) else None
            provider = ChatGPTProvider(self.chatgpt, model=choice.model, effort=level)
        elif choice.adapter == "compatible":
            from zoro.intelligence.generative.compatible import CompatibleProvider

            provider = CompatibleProvider(
                self.client,
                base_url=choice.base_url,
                model=choice.model,
                api_key=key or "",
                action_format=self.action_format,
                tool_choice="auto" if choice.provider.id == "anthropic" else "required",
                rate_limit_wait_s=self.rate_limit_wait_s,
                # OpenAI's chat endpoint takes only this name for its newer models (D122).
                output_limit="max_completion_tokens"
                if choice.provider.id == "openai"
                else "max_tokens",
                # Only services known to stream function calls: an unknown server might refuse.
                streams=choice.provider.id in ("groq", "openrouter", "openai", "xai"),
            )
        else:
            from zoro.intelligence.generative.native import AnthropicProvider, ResponsesProvider

            cls = AnthropicProvider if choice.adapter == "anthropic" else ResponsesProvider
            provider = cls(
                self.client,
                base_url=choice.base_url,
                model=choice.model,
                api_key=key or "",
                action_format=self.action_format,
                rate_limit_wait_s=self.rate_limit_wait_s,
            )
        return choice, key, provider

    # Phase 9 (D119.3): a route's model, without switching the person's selection (D43).

    @property
    def bounds_output(self) -> bool:
        """D122: whether the selected model's adapter sends a request's output limit."""
        return getattr(self._active, "bounds_output", False) is True

    def available(self, choice_id: str) -> bool:
        """A known choice whose key, when it needs one, is stored. Presence only."""
        choice = self._choices.get(choice_id)
        if choice is None:
            return False
        return not choice.needs_key or choice.credential_id in self._keys

    async def provider_for(self, choice_id: str) -> GenerativeModelProvider:
        """The adapter for one choice, guarded exactly like `generate`: the key is checked again
        before every request, output is scrubbed, and errors keep no key-bearing context."""
        choice, key, provider = await self._build(choice_id)
        return _Routed(self, provider, choice, key)

    # U.2 (D78): keys from the shell's settings go straight to Credential Manager.

    @staticmethod
    def key_providers() -> tuple[str, ...]:
        return tuple(p.id for p in PROVIDERS if p.auth_kind == "api_key" and p.id != "compatible")

    async def add_key(self, provider: str, key: str) -> None:
        if provider not in self.key_providers():
            raise ValueError("Choose a hosted provider; custom endpoints use zoro-models")
        await self.store.set(provider, key)
        self._keys[provider] = key

    async def remove_key(self, provider: str) -> None:
        if provider not in self.key_providers():
            raise ValueError("Choose a hosted provider")
        await self.store.remove(provider)
        self._keys.pop(provider, None)

    # D146: Continue with ChatGPT.

    @cached_property
    def chatgpt(self) -> "ChatGPT":
        from zoro.intelligence.generative.chatgpt import ChatGPT

        return ChatGPT(self.client, self.store)

    async def chatgpt_sign_in(self, open_browser: Callable[[str], Awaitable[Any]]) -> str:
        """Returns the account's address, for the person to recognise."""
        account = await self.chatgpt.sign_in(open_browser)
        self._keys["chatgpt"] = await self.store.get("chatgpt") or ""
        return account.email

    async def chatgpt_sign_out(self, *, forget: bool = False) -> bool:
        confirmed = await self.chatgpt.sign_out(forget=forget)
        self._keys.pop("chatgpt", None)
        self._clear_chatgpt_choices()
        self._clear_missing_selection()
        return confirmed

    def _clear_chatgpt_choices(self) -> None:
        self._choices = {k: v for k, v in self._choices.items() if v.adapter != "chatgpt"}

    def _clear_missing_selection(self) -> None:
        if (
            self._selected
            and self._selected.adapter == "chatgpt"
            and self._selected.id not in self._choices
        ):
            self._active = self._selected = self._active_key = self._effort = None

    async def keys_present(self) -> dict[str, bool]:
        """Presence only; values never leave this object."""
        stored = await self.store.keys()
        return {provider: provider in stored for provider in (*self.key_providers(), "chatgpt")}

    def scrub(self, text: str) -> str:
        for key in self._keys.values():
            text = text.replace(key, "[redacted]")
        return text

    def _clean(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.scrub(value)
        if isinstance(value, dict):
            return {self.scrub(k): self._clean(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._clean(v) for v in value]
        return value

    async def generate(self, request: GenerationRequest) -> Generation:
        active = self._active
        if active is None:
            raise ProviderError(
                "provider_unavailable",
                "Choose a model first. Your previous choice may have been removed.",
            )
        return await self._guarded(active, self._selected, self._active_key, request)

    async def _guarded(
        self,
        active: GenerativeModelProvider,
        choice: ModelChoice | None,
        active_key: str | None,
        request: GenerationRequest,
    ) -> Generation:
        failure: tuple[str, str, str | None] | None = None
        limit = False
        try:
            if choice is not None and (choice.needs_key or active_key):
                current = await self.store.get(choice.credential_id)
                if current is None or current != active_key:
                    raise ProviderError(
                        "provider_unavailable",
                        "Model key was removed or changed; select the model again",
                    )
            early = FIRST_STEP.get()
            clean = (lambda data: early(self._clean(data))) if early is not None else None
            token = FIRST_STEP.set(clean)
            try:
                result = await active.generate(request)
            finally:
                FIRST_STEP.reset(token)
        except ProviderError as exc:
            failure, limit = (exc.code, self.scrub(str(exc)), exc.detail), exc.limit
        except Exception:
            failure = ("provider_bad_response", "Provider response could not be decoded", None)
        if failure is not None:
            # Raise outside except: neither cause nor hidden context retains key-bearing HTTP data.
            raise ProviderError(*failure, limit=limit) from None
        return Generation(data=self._clean(result.data), usage=result.usage)

    def view(self) -> dict[str, Any]:
        return {
            "selected": self.scrub(self._selected.id) if self._selected else None,
            "effort": self._effort,
            "choices": [
                {
                    "id": self.scrub(c.id),
                    "label": self.scrub(c.id),
                    "group": _group(c),
                    **({"efforts": list(EFFORT)} if self._supports_effort(c) else {}),
                    "status": self._verified.label(c.record_id) if self._verified else "untested",
                }
                for c in sorted(self._choices.values(), key=lambda c: _GROUPS.index(_group(c)))
            ],
            "engines": [
                {
                    "id": name,
                    "name": self.engines[name].name,
                    "installed": told.installed,
                    "signed_in": told.signed_in,
                    "version": told.version,
                    "next": told.next,
                    "left": list(told.left),
                }
                for name, told in self._engine_status.items()
            ],
        }


_GROUPS = ("Your subscriptions", "API keys", "On this computer")


def _group(choice: ModelChoice) -> str:
    """Whose allowance a choice uses: what matters most to the person who pays for it."""
    if choice.adapter in ("engine", "chatgpt"):
        return _GROUPS[0]
    return _GROUPS[2] if choice.provider.id in ("ollama", "lmstudio") else _GROUPS[1]


class _Routed:
    """One hub choice used by a route (D119.3). Same guard as the selected model."""

    def __init__(
        self,
        hub: ModelHub,
        provider: GenerativeModelProvider,
        choice: ModelChoice,
        key: str | None,
    ) -> None:
        self._hub, self._provider, self._choice, self._key = hub, provider, choice, key

    def __repr__(self) -> str:
        return f"_Routed({self._hub.scrub(self._choice.id)!r})"

    @property
    def active(self) -> GenerativeModelProvider:
        return self._provider

    @property
    def bounds_output(self) -> bool:
        return getattr(self._provider, "bounds_output", False) is True

    async def generate(self, request: GenerationRequest) -> Generation:
        return await self._hub._guarded(self._provider, self._choice, self._key, request)
