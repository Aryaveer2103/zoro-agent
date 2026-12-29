"""Opt-in evaluation through Zoro's signed-in session. Persist only aggregate usage."""

import json
from pathlib import Path

import httpx

from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.intelligence.generative.chatgpt import ChatGPT, ChatGPTProvider
from zoro.intelligence.generative.credentials import CredentialStore


class EvalSession(ChatGPT):
    async def _forget_tokens(self) -> None:
        # A failed renewal during measurement must leave the person's sign-in alone.
        raise ProviderError("provider_unavailable", "Please check your ChatGPT sign-in in Zoro")


class MeteredChatGPT(ChatGPTProvider):
    """One outstanding call across all workers. A lost reply stops the campaign."""

    def __init__(self, session: ChatGPT, *, model: str, ledger: Path, limit: int) -> None:
        effort = "medium" if model in session.effort_models else None
        super().__init__(session, model=model, effort=effort)
        self.ledger = ledger
        self.limit = limit

    def _save(self, used: int, pending: bool) -> None:
        temp = self.ledger.with_suffix(".pending")
        temp.write_text(json.dumps({"used": used, "pending": pending}), encoding="utf-8")
        temp.replace(self.ledger)

    async def generate(self, request: GenerationRequest) -> Generation:
        lock = self.ledger.with_suffix(".lock")
        try:
            lock.touch(exist_ok=False)
        except FileExistsError:
            raise ProviderError("budget_exhausted", "Another call holds the token budget") from None
        try:
            used = 0
            if self.ledger.exists():
                record = json.loads(self.ledger.read_text(encoding="utf-8"))
                used = record["used"]
                if record["pending"] is not False or type(used) is not int or used < 0:
                    raise ProviderError("budget_exhausted", "Unknown usage. Check the token budget")
            if used >= self.limit:
                raise ProviderError("budget_exhausted", "ChatGPT token budget reached")
            self._save(used, True)
            result = await super().generate(request)
            before, after = result.usage.input_tokens, result.usage.output_tokens
            if before is not None and after is not None and before > 0:
                self._save(used + before + after, False)
            return result
        finally:
            lock.unlink()


async def signed_in_provider(
    client: httpx.AsyncClient, model: str, ledger: Path, limit: int
) -> MeteredChatGPT:
    session = EvalSession(client, CredentialStore())
    if model not in await session.models():
        raise ProviderError("provider_unavailable", "Choose a model listed by ChatGPT")
    return MeteredChatGPT(session, model=model, ledger=ledger, limit=limit)
