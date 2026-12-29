"""Continue with ChatGPT: the official sign-in for open-source apps (D146).

Built from https://developers.openai.com/siwc/token-sharing-open-source (read 2026-12-28): dynamic
registration, PKCE S256 and a loopback callback, then streamed Responses requests paid by the
person's own plan. Nothing here reads another program's sign-in. Tokens live only in the system's
key store. The ID token is checked and then dropped; no token or address is ever put in a URL.
"""

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from time import perf_counter
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from pydantic import Field, ValidationError

from zoro.contracts import Model, Usage
from zoro.intelligence.generative.base import Generation, GenerationRequest, ProviderError
from zoro.intelligence.generative.compatible import _one_call, _tool_action, _tool_functions
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.native import ResponsesProvider
from zoro.intelligence.generative.writing import WRITING, FirstCall, result_so_far
from zoro.product import NAME

ISSUER = "https://auth.openai.com"
AUTHORIZE = f"{ISSUER}/api/accounts/authorize"
TOKEN = f"{ISSUER}/api/accounts/oauth/token"
REVOKE = f"{ISSUER}/api/accounts/oauth/revoke"
JWKS = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"
MANAGE_USAGE = "https://chatgpt.com/settings/usage"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
SCOPES = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
REGISTER = "dynamic_agent_client"
CALLBACK = "/auth/callback"
PORT = 1455
SIGN_IN_S = 300.0
_EARLY_S = 120  # Refresh this long before the token ends.
_MAX_BODY = 256 * 1024
_MAX_STREAM = 8 * 1024 * 1024
_NAMESPACE = "zoro"
# Names in the key store. The first is present exactly while the person is signed in.
_ACTIVE, _SLOT, _HOST, _CLIENT = "chatgpt", "chatgpt-slot", "chatgpt-host", "chatgpt-client"
_CHUNK = 1000  # Windows keeps at most 2,560 bytes in one entry.
_DEAD_REFRESH = frozenset({
    "invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
    "refresh_token_invalidated", "refresh_token_reused",
})  # fmt: skip
_REFUSALS = {
    "subscription_sharing_user_not_eligible": (
        "provider_http_error",
        "OpenAI does not allow using this ChatGPT account's plan here",
    ),
    "subscription_sharing_usage_limit_exceeded": (
        "provider_rate_limited",
        f"Usage limit reached for your ChatGPT plan or for this app. Manage usage: {MANAGE_USAGE}",
    ),
    "subscription_sharing_usage_unavailable": (
        "provider_unavailable",
        "OpenAI cannot check your ChatGPT usage right now; try again later",
    ),
    "subscription_sharing_user_unavailable": (
        "provider_unavailable",
        "OpenAI cannot check your ChatGPT account right now; try again later",
    ),
    "subscription_sharing_unsupported_capability": (
        "provider_http_error",
        "This model or request is not supported with a ChatGPT plan; choose another model",
    ),
    "subscription_sharing_invalid_user": (
        "provider_http_error",
        "OpenAI did not accept this ChatGPT sign-in",
    ),
}


class SignInError(Exception):
    """Fixed words, never a value that came back."""


class Account(Model):
    client_id: str = Field(pattern=r"^[A-Za-z0-9_-]{4,200}$")
    subject: str = Field(min_length=1, max_length=300)
    email: str = Field(default="", max_length=320)


class Tokens(Model):
    access: str = Field(min_length=1, max_length=32_000, pattern=r"^\S+$")
    refresh: str = Field(default="", max_length=32_000, pattern=r"^\S*$")
    ends_at: float
    plan: bool


def _entries(slot: str | None) -> list[str]:
    """The key store names that hold the tokens, from the slot's own value."""
    match = re.fullmatch(rf"{_SLOT}:([ab]):([1-9]\d?)", slot or "")
    return [f"chatgpt-{match[1]}{i}" for i in range(int(match[2]))] if match else []


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9_-]*", text):
        raise ValueError("not base64url")
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


_SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


def verify_id_token(
    token: str, keys: Any, *, client_id: str, nonce: str, now: float
) -> dict[str, Any]:
    """The claims of a token OpenAI signed for this app and this attempt, or SignInError."""
    try:
        head, body, signature = token.split(".")
        header = json.loads(_unb64(head))
        if header["alg"] != "RS256":  # Never the token's own choice.
            raise ValueError
        (key,) = [
            k for k in keys["keys"] if k.get("kid") == header["kid"] and k.get("kty") == "RSA"
        ]
        n, e = (int.from_bytes(_unb64(key[part])) for part in ("n", "e"))
        size = (n.bit_length() + 7) // 8
        raw = _unb64(signature)
        if size < 256 or len(raw) != size or not 3 <= e < 2**33:
            raise ValueError
        digest = _SHA256_PREFIX + hashlib.sha256(f"{head}.{body}".encode()).digest()
        expected = b"\0\1" + b"\xff" * (size - len(digest) - 3) + b"\0" + digest
        if not hmac.compare_digest(pow(int.from_bytes(raw), e, n).to_bytes(size), expected):
            raise ValueError
        claims = json.loads(_unb64(body))
        audience = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        if (
            claims["iss"] != ISSUER
            or audience != [client_id]
            or claims.get("azp", client_id) != client_id
            or not hmac.compare_digest(str(claims["nonce"]), nonce)
            or not now - 60 < float(claims["exp"])
            or float(claims.get("iat", now)) > now + 300
        ):
            raise ValueError
        if not isinstance(claims["sub"], str):
            raise ValueError
        return dict(claims)
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise SignInError("OpenAI's answer could not be verified; nothing was saved") from None


_PAGE = (
    "<!doctype html><meta charset=utf-8><title>{name}</title>"
    "<body style='font:16px system-ui;margin:15vh auto;max-width:28em'><p>{text}</p>"
)


class _Callback:
    """One loopback listener for one attempt. Everything except the exact path gets a 404."""

    def __init__(self, state: str, name: str) -> None:
        self._state, self._name = state, name
        self.answer: asyncio.Future[dict[str, str]] = asyncio.get_running_loop().create_future()
        self._server: asyncio.Server | None = None
        self.uri = ""

    async def __aenter__(self) -> "_Callback":
        try:
            self._server = await asyncio.start_server(self._serve, "127.0.0.1", PORT, limit=16384)
        except OSError:  # Another program uses it; only the port may differ.
            self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=16384)
        self._port = self._server.sockets[0].getsockname()[1]
        self.uri = f"http://127.0.0.1:{self._port}{CALLBACK}"
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        self.answer.cancel()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
            async with asyncio.timeout(10):
                head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
                method, target, _ = head[0].split(" ")
                url = urlsplit(target)
                hosts = [h[5:].strip() for h in head[1:] if h.lower().startswith("host:")]
                fields = parse_qs(url.query, keep_blank_values=True, max_num_fields=20)
                single = {k: v[0] for k, v in fields.items() if len(v) == 1}
                ours = (
                    method == "GET"
                    and url.path == CALLBACK
                    and hosts == [f"127.0.0.1:{self._port}"]
                    and len(single) == len(fields)
                    and hmac.compare_digest(single.get("state", "").encode(), self._state.encode())
                    and single.get("iss", ISSUER) == ISSUER
                )
                if ours and not self.answer.done():
                    self.answer.set_result(single)
                text = "You can close this page and go back to the app." if ours else "Not found."
                page = _PAGE.format(name=self._name, text=text).encode()
                status = "200 OK" if ours else "404 Not Found"
                writer.write(
                    f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\n"
                    f"Content-Length: {len(page)}\r\nCache-Control: no-store\r\n"
                    "Referrer-Policy: no-referrer\r\nConnection: close\r\n\r\n".encode()
                    + page
                )
                await writer.drain()
        writer.close()


class ChatGPT:
    """The person's one ChatGPT sign-in: tokens, renewal, sign-out and models."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        store: CredentialStore,
        *,
        name: str = NAME,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.client, self.store, self.name, self._now = client, store, name, now
        self._lock = asyncio.Lock()
        self.effort_models: set[str] = set()

    # The key store. A record is written beside the old one, then the slot name is switched.

    async def _read(self) -> Tokens | None:
        if await self.store.get(_ACTIVE) is None:
            return None
        names = _entries(await self.store.get(_SLOT))
        if not names:
            return None
        parts = [await self.store.get(name) or "" for name in names]
        try:
            return Tokens.model_validate_json(_unb64("".join(parts)))
        except ValueError:
            return None

    async def _write(self, tokens: Tokens) -> None:
        old = await self.store.get(_SLOT) or ""
        letter = "b" if old.startswith(f"{_SLOT}:a") else "a"
        text = _b64(tokens.model_dump_json().encode())
        parts = [text[i : i + _CHUNK] for i in range(0, len(text), _CHUNK)]
        if len(parts) > 99:
            raise SignInError("OpenAI's answer is too large to keep")
        slot = f"{_SLOT}:{letter}:{len(parts)}"
        for name, part in zip(_entries(slot), parts, strict=True):
            await self.store.set(name, part)
        await self.store.set(_SLOT, slot)
        await self._drop(old)

    async def _drop(self, slot: str) -> None:
        for name in _entries(slot):
            await self.store.remove(name)

    async def account(self) -> Account | None:
        """The registration kept for this person, signed in or not."""
        raw = await self.store.get(_CLIENT)
        try:
            return Account.model_validate_json(_unb64(raw)) if raw else None
        except ValueError:
            return None

    async def signed_in(self) -> bool:
        return await self.store.get(_ACTIVE) is not None

    async def _host(self) -> str:
        host = await self.store.get(_HOST)
        if host is None:
            host = f"urn:uuid:{uuid.uuid4()}"
            await self.store.set(_HOST, host)
        return host

    # HTTP with OpenAI's sign-in server.

    async def _form(self, url: str, fields: dict[str, str]) -> tuple[int, dict[str, Any]]:
        try:
            response = await self.client.post(url, data=fields, timeout=20, follow_redirects=False)
            body = json.loads(response.content) if len(response.content) <= _MAX_BODY else None
        except httpx.HTTPError:
            raise SignInError("OpenAI could not be reached") from None
        except (ValueError, RecursionError):
            body = None
        return response.status_code, body if isinstance(body, dict) else {}

    def _tokens(self, body: dict[str, Any], before: Tokens | None = None) -> Tokens:
        try:
            if body["token_type"].casefold() != "bearer":
                raise ValueError
            granted = body.get("scope")
            return Tokens(
                access=body["access_token"],
                refresh=body.get("refresh_token") or (before.refresh if before else ""),
                ends_at=self._now() + min(86_400, max(0, int(body["expires_in"]))),
                plan=PLAN_SCOPE in granted.split()
                if isinstance(granted, str)
                else before is not None and before.plan,
            )
        except (KeyError, ValueError, TypeError, AttributeError):
            raise SignInError("OpenAI's answer was not complete; nothing was saved") from None

    async def sign_in(self, open_browser: Callable[[str], Awaitable[Any]]) -> Account:
        """One attempt. The system's own browser is opened; the person signs in there."""
        known = await self.account()
        host = await self._host()
        state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
        async with _Callback(state, self.name) as callback:
            query = {
                "client_id": known.client_id if known else REGISTER,
                "ext_agent_host_id": host,
                "response_type": "code",
                "redirect_uri": callback.uri,
                "scope": SCOPES,
                "resource": RESOURCE,
                "state": state,
                "nonce": nonce,
                "code_challenge_method": "S256",
                "code_challenge": _b64(hashlib.sha256(verifier.encode()).digest()),
            }
            if known is None:
                query["agent_name_hint"] = self.name
            await open_browser(f"{AUTHORIZE}?{urlencode(query)}")
            try:
                async with asyncio.timeout(SIGN_IN_S):
                    answer = await callback.answer
            except TimeoutError:
                raise SignInError("The sign-in was not finished in time") from None
            redirect = callback.uri
        if "error" in answer:
            raise SignInError(
                "You did not allow the sign-in"
                if answer["error"] == "access_denied"
                else "OpenAI refused the sign-in"
            )
        client_id = answer.get("client_id") or (known.client_id if known else "")
        if not answer.get("code") or not client_id or client_id == REGISTER:
            raise SignInError("OpenAI's answer was not complete; nothing was saved")
        if known is not None and client_id != known.client_id:
            raise SignInError("OpenAI answered for another sign-in; nothing was saved")
        status, body = await self._form(
            TOKEN,
            {
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": answer["code"],
                "code_verifier": verifier,
                "redirect_uri": redirect,
                "resource": RESOURCE,
            },
        )
        if status != 200:
            raise SignInError("OpenAI did not finish the sign-in; start again")
        tokens = self._tokens(body)
        try:
            response = await self.client.get(JWKS, timeout=20, follow_redirects=False)
            keys = response.raise_for_status().json()
        except (httpx.HTTPError, ValueError):
            raise SignInError("OpenAI's signing keys could not be read") from None
        claims = verify_id_token(
            str(body.get("id_token", "")), keys, client_id=client_id, nonce=nonce, now=self._now()
        )
        if known is not None and claims["sub"] != known.subject:
            raise SignInError("That is another ChatGPT account; forget the first one to switch")
        email = claims.get("email")
        try:
            account = Account(
                client_id=client_id,
                subject=claims["sub"],
                email=email if isinstance(email, str) else "",
            )
        except ValidationError:
            raise SignInError("OpenAI's answer was not complete; nothing was saved") from None
        await self.store.set(_CLIENT, _b64(account.model_dump_json().encode()))
        if not tokens.plan:
            raise SignInError("You are known, but using your ChatGPT plan here was not allowed")
        async with self._lock:
            await self._write(tokens)
            await self.store.set(_ACTIVE, _b64(hashlib.sha256(account.subject.encode()).digest()))
        return account

    async def access_token(self) -> str:
        """A token that is good for the next request. Renewed by one caller at a time."""
        async with self._lock:
            tokens = await self._read()  # Fresh: another Zoro process may have renewed it.
            if tokens is None or not tokens.plan:
                raise ProviderError("provider_unavailable", "Continue with ChatGPT again")
            if tokens.ends_at - self._now() > _EARLY_S:
                return tokens.access
            account = await self.account()
            if account is None or not tokens.refresh:
                raise ProviderError("provider_unavailable", "Continue with ChatGPT again")
            try:
                status, body = await self._form(
                    TOKEN,
                    {
                        "grant_type": "refresh_token",
                        "client_id": account.client_id,
                        "refresh_token": tokens.refresh,
                        "resource": RESOURCE,
                    },
                )
                if status == 200:
                    renewed = self._tokens(body, tokens)
                    await self._write(renewed)
                    return renewed.access
            except SignInError as exc:
                raise ProviderError("provider_unavailable", str(exc)) from None
            error = body.get("error")
            code = error.get("code") if isinstance(error, dict) else error
            if code in _DEAD_REFRESH:
                other = await self._read()
                if other is not None and other.refresh != tokens.refresh:
                    return other.access  # The other process was a moment earlier.
                await self._forget_tokens()
                raise ProviderError("provider_unavailable", "Continue with ChatGPT again")
            raise ProviderError("provider_unavailable", "The ChatGPT sign-in could not be renewed")

    async def _forget_tokens(self) -> None:
        slot = await self.store.get(_SLOT) or ""
        await self.store.remove(_ACTIVE)
        await self._drop(slot)
        await self.store.remove(_SLOT)

    async def sign_out(self, *, forget: bool = False) -> bool:
        """Ends the session here and at OpenAI. False: OpenAI did not confirm it. `forget` also
        drops the registration, so another account can sign in."""
        async with self._lock:
            tokens, account = await self._read(), await self.account()
            confirmed = tokens is None or not tokens.refresh
            if tokens is not None and tokens.refresh and account is not None:
                with contextlib.suppress(SignInError):
                    status, _ = await self._form(
                        REVOKE,
                        {
                            "token": tokens.refresh,
                            "token_type_hint": "refresh_token",
                            "client_id": account.client_id,
                        },
                    )
                    confirmed = status == 200
            await self._forget_tokens()
            if forget:
                await self.store.remove(_CLIENT)
            return confirmed

    async def models(self) -> tuple[str, ...]:
        """The models this account may use, in OpenAI's own order."""
        from zoro.intelligence.generative.registry import MAX_MODELS, valid_model

        token = await self.access_token()
        try:
            response = await self.client.get(
                f"{RESOURCE}/models",
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
                follow_redirects=False,
            )
            rows = response.raise_for_status().json()["models"]
            found = [r["slug"] for r in rows[:MAX_MODELS] if r.get("visibility") == "list"]
            models = tuple(m for m in found if isinstance(m, str) and valid_model(m))
            self.effort_models = {
                row["slug"]
                for row in rows[:MAX_MODELS]
                if row.get("visibility") == "list"
                and row.get("slug") in models
                and isinstance(row.get("supported_reasoning_levels"), list)
                and {"low", "medium", "high"}
                <= {
                    item.get("effort")
                    for item in row["supported_reasoning_levels"]
                    if isinstance(item, dict) and isinstance(item.get("effort"), str)
                }
            }
            return models
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            raise ProviderError("provider_unavailable", "Model discovery unavailable") from None


async def _events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Server-sent events, bounded. Only the JSON in `data:` lines matters."""
    size, data = 0, ""
    async for line in response.aiter_lines():
        size += len(line)
        if size > _MAX_STREAM:
            raise ValueError("stream too large")
        if line.startswith("data:"):
            data += line[5:].removeprefix(" ")
        elif not line and data:
            event, data = (json.loads(data) if data != "[DONE]" else {}), ""
            if isinstance(event, dict):
                yield event


class ChatGPTProvider(ResponsesProvider):
    """Responses requests in the one form this route takes: streamed, not stored, functions in a
    namespace, no output limit. One request per call; nothing is repeated."""

    protocol = "responses"
    bounds_output = False  # The route refuses `max_output_tokens`.

    def __init__(self, session: ChatGPT, *, model: str, effort: str | None = None) -> None:
        super().__init__(session.client, base_url=RESOURCE, model=model)
        self.session = session
        if effort not in (None, "low", "medium", "high"):
            raise ValueError("Unknown reasoning effort")
        self.effort = effort

    def payload(
        self, request: GenerationRequest, functions: list[dict[str, Any]], names: dict[str, str]
    ) -> dict[str, Any]:
        payload = super().payload(request, functions, names)
        for field in ("max_output_tokens", "tool_choice"):  # The second is not documented there.
            payload.pop(field, None)
        tools = payload["tools"]
        payload["tools"] = [
            {
                "type": "namespace",
                "name": _NAMESPACE,
                "description": "Every action of this session.",
                "tools": tools,
            }
        ]
        if self.effort:
            payload["reasoning"] = {"effort": self.effort}
        return {**payload, "stream": True}

    @staticmethod
    def _refused(status: int, error: Any) -> ProviderError:
        code = error.get("code") if isinstance(error, dict) else None
        if isinstance(code, str) and code in _REFUSALS:
            return ProviderError(*_REFUSALS[code])
        if status == 200:
            return ProviderError(
                "provider_http_error",
                "ChatGPT stopped without an answer. Try later or choose another model.",
            )
        if status in (401, 403):
            words = "OpenAI did not allow this request with your ChatGPT plan"
            return ProviderError("provider_http_error", words)
        if status == 429:
            return ProviderError(
                "provider_rate_limited",
                "ChatGPT has reached a request limit. Wait before trying again.",
            )
        return ProviderError("provider_http_error", f"Provider returned HTTP {status}")

    @staticmethod
    def _first_call(items: list[Any], first: FirstCall) -> None:
        calls = [i for i in items if isinstance(i, dict) and i.get("type") == "function_call"]
        if len(calls) == 1 and calls[0] is items[-1]:
            call = calls[0]
            if call.get("namespace") in (None, _NAMESPACE):
                first.look(str(call.get("name")), str(call.get("arguments")), complete=True)

    async def _generate(self, request: GenerationRequest) -> Generation:
        start = perf_counter()
        functions, names = _tool_functions(request)
        payload = self.payload(request, functions, names)
        headers = {
            "Authorization": f"Bearer {await self.session.access_token()}",
            "Accept": "text/event-stream",
        }
        items: list[Any] = []
        write, written, answering = WRITING.get(), "", False
        first = FirstCall(lambda call: _one_call(call, names))
        planning = False
        final: dict[str, Any] | None = None
        try:
            async with self.client.stream(
                "POST",
                f"{self.base_url}/responses",
                json=payload,
                headers=headers,
                follow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raw = b""
                    async for chunk in response.aiter_bytes():
                        raw += chunk
                        if len(raw) > _MAX_BODY:
                            break
                    try:
                        body = json.loads(raw)
                    except (ValueError, RecursionError):
                        body = {}
                    error = body.get("error") if isinstance(body, dict) else None
                    raise self._refused(response.status_code, error)
                async for event in _events(response):
                    # Buffered events may arrive without yielding to the Stop handler.
                    await asyncio.sleep(0)
                    kind = event.get("type")
                    if kind == "response.output_item.added":
                        item = event.get("item")
                        written = ""
                        answering = isinstance(item, dict) and item.get("name") == "finish"
                        planning = isinstance(item, dict) and item.get("name") == "plan"
                    elif kind == "response.function_call_arguments.delta":
                        if write is not None and answering:
                            written += str(event.get("delta", ""))
                            write(result_so_far(written))
                        elif planning and not items:
                            written += str(event.get("delta", ""))
                            first.look("plan", written, complete=False)
                    elif kind == "response.output_item.done":
                        items.append(event.get("item"))
                        self._first_call(items, first)
                    elif kind == "response.completed":
                        final = event["response"]
                        break
                    elif kind in ("response.failed", "error"):
                        inner = event.get("response")
                        # `error` events name the reason one level down, or on the event itself.
                        holder = inner if isinstance(inner, dict) else event
                        error = holder.get("error") or event
                        raise self._refused(200, error)
                    elif kind == "response.incomplete":
                        raise ProviderError(
                            "invalid_model_output",
                            "The model stopped before it was finished",
                        )
        except httpx.TimeoutException:
            raise ProviderError("provider_timeout", "Provider request timed out") from None
        except httpx.HTTPError:
            raise ProviderError("provider_unavailable", "The answer was interrupted") from None
        if not isinstance(final, dict):
            raise ProviderError("provider_unavailable", "The answer was interrupted")
        try:
            body = {**final, "output": final.get("output") or items}
            for item in body["output"]:
                if item["type"] == "function_call" and item.get("namespace") not in (
                    None,
                    _NAMESPACE,
                ):
                    raise ValueError
            completion = self.completion(body)
            data, tokens = _tool_action(httpx.Response(200, json=completion), names)
        except (ValueError, TypeError, KeyError, AttributeError, ProviderError) as exc:
            raise ProviderError(
                "invalid_model_output",
                "Model output was not a complete known tool call",
                exc.detail if isinstance(exc, ProviderError) else None,
            ) from None
        return Generation(
            data=data,
            usage=Usage(
                provider="chatgpt",
                model=self.model,
                input_tokens=tokens.prompt_tokens,
                cached_input_tokens=tokens.cached_tokens,
                output_tokens=tokens.completion_tokens,
                latency_ms=(perf_counter() - start) * 1000,
            ),
        )
