"""Continue with ChatGPT (D146) against a mock of OpenAI's documented endpoints. Offline."""

import asyncio
import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from zoro.intelligence.generative.base import GenerationRequest, ProviderError
from zoro.intelligence.generative.chatgpt import (
    AUTHORIZE,
    ISSUER,
    JWKS,
    PLAN_SCOPE,
    REVOKE,
    TOKEN,
    ChatGPT,
    ChatGPTProvider,
    SignInError,
    verify_id_token,
)
from zoro.intelligence.generative.credentials import CredentialStore
from zoro.intelligence.generative.hub import ModelHub

rsa = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.rsa")
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CLIENT = "oaiapp_fixture123"


def b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def number(value):
    return b64(value.to_bytes((value.bit_length() + 7) // 8))


def signed(claims, key=KEY, header=None):
    from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
    from cryptography.hazmat.primitives.hashes import SHA256

    head = b64(json.dumps(header or {"alg": "RS256", "kid": "k1"}).encode())
    text = f"{head}.{b64(json.dumps(claims).encode())}"
    return f"{text}.{b64(key.sign(text.encode(), PKCS1v15(), SHA256()))}"


NUMBERS = KEY.public_key().public_numbers()
KEYS = {"keys": [{"kty": "RSA", "kid": "k1", "n": number(NUMBERS.n), "e": number(NUMBERS.e)}]}


class Vault:
    def __init__(self):
        self.rows = {}

    def get_password(self, service, user):
        return self.rows.get(service)

    def set_password(self, service, user, value):
        assert len(value) * 2 <= 2560  # What Windows Credential Manager can hold.
        self.rows[service] = value

    def delete_password(self, service, user):
        del self.rows[service]

    def keys(self, prefix):
        return {k.removeprefix(prefix): v for k, v in self.rows.items() if k.startswith(prefix)}


class OpenAI:
    """The mock server and the person's browser."""

    def __init__(self):
        self.now = time.time()
        self.scope = f"openid profile email offline_access resource.invoke {PLAN_SCOPE}"
        self.claims = {}
        self.answer = {}
        self.forms = []
        self.requests = []
        self.serial = 0
        self.refresh_error = None
        self.revoke_status = 200
        self.stream = None
        self.key = KEY

    async def browser(self, url):
        self.url = url
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        self.query = query
        self.nonce, self.challenge = query["nonce"], query["code_challenge"]
        fields = {"code": "the-code", "state": query["state"], "client_id": CLIENT, "iss": ISSUER}
        fields = {k: v for k, v in {**fields, **self.answer}.items() if v is not None}

        async def visit():
            async with httpx.AsyncClient() as person:
                self.page = await person.get(query["redirect_uri"], params=fields)

        self.visit = asyncio.create_task(visit())

    def handle(self, request):
        url = str(request.url)
        if url == JWKS:
            return httpx.Response(200, json=KEYS)
        if url in (TOKEN, REVOKE):
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.forms.append((url, form))
            if url == REVOKE:
                return httpx.Response(self.revoke_status)
            if form["grant_type"] == "authorization_code":
                digest = hashlib.sha256(form["code_verifier"].encode()).digest()
                assert b64(digest) == self.challenge
            elif self.refresh_error:
                return httpx.Response(400, json={"error": self.refresh_error})
            self.serial += 1
            claims = {
                "iss": ISSUER, "aud": CLIENT, "sub": "user-1", "exp": self.now + 600,
                "iat": self.now, "nonce": self.nonce, "email": "ada@example.test", **self.claims,
            }  # fmt: skip
            body = {
                "access_token": f"access-{self.serial}-" + "x" * 3000,
                "refresh_token": f"refresh-{self.serial}",
                "id_token": signed(claims, self.key),
                "token_type": "Bearer",
                "expires_in": 3600,
                "scope": self.scope,
            }
            return httpx.Response(200, json=body)
        self.requests.append(request)
        if url.endswith("/models"):
            rows = [
                {"slug": "gpt-6.2-sol", "display_name": "Sol", "visibility": "list"},
                {"slug": "hidden-one", "display_name": "x", "visibility": "hide"},
            ]
            return httpx.Response(200, json={"models": rows})
        return self.stream


@pytest.fixture
async def setup():
    server, vault = OpenAI(), Vault()
    async with httpx.AsyncClient(transport=httpx.MockTransport(server.handle)) as client:
        session = ChatGPT(client, CredentialStore(backend=vault), now=lambda: server.now)
        yield server, vault, session


async def test_the_first_sign_in_registers_and_sends_what_the_pages_ask_for(setup):
    server, vault, session = setup
    account = await session.sign_in(server.browser)
    await server.visit
    assert (account.client_id, account.subject) == (CLIENT, "user-1")
    assert server.url.startswith(AUTHORIZE + "?") and server.page.status_code == 200
    query = server.query
    assert query["client_id"] == "dynamic_agent_client" and query["agent_name_hint"] == "Zoro"
    assert query["ext_agent_host_id"].startswith("urn:uuid:")
    assert query["resource"] == "https://api.openai.com/v1" and query["response_type"] == "code"
    assert set(query["scope"].split()) == set(server.scope.split())
    assert query["redirect_uri"].startswith("http://127.0.0.1:")
    assert query["redirect_uri"].endswith("/auth/callback")
    (url, form) = server.forms[0]
    assert url == TOKEN and form["client_id"] == CLIENT and "client_secret" not in form
    assert form["redirect_uri"] == query["redirect_uri"] and form["resource"] == query["resource"]
    # The ID token is not kept.
    kept = "".join(v for k, v in sorted(vault.rows.items()) if "chatgpt-a" in k)
    assert set(json.loads(base64.urlsafe_b64decode(kept + "=="))) == {
        "access",
        "refresh",
        "ends_at",
        "plan",
    }
    assert (await session.access_token()).startswith("access-1-")


async def test_signing_in_again_reuses_the_registration_and_this_host(setup):
    server, _, session = setup
    await session.sign_in(server.browser)
    host = server.query["ext_agent_host_id"]
    assert await session.sign_out() is True
    assert not await session.signed_in() and await session.account() is not None
    server.answer = {"client_id": None}  # The callback may leave it out now.
    await session.sign_in(server.browser)
    assert server.query["client_id"] == CLIENT and "agent_name_hint" not in server.query
    assert server.query["ext_agent_host_id"] == host
    assert "id_token_hint" not in server.query and "login_hint" not in server.query


@pytest.mark.parametrize(
    ("answer", "claims", "scope", "words"),
    [
        ({"error": "access_denied", "code": None}, {}, None, "did not allow"),
        ({"client_id": None}, {}, None, "not complete"),
        ({"client_id": "dynamic_agent_client"}, {}, None, "not complete"),
        ({}, {"nonce": "other"}, None, "could not be verified"),
        ({}, {"aud": "someone-else"}, None, "could not be verified"),
        ({}, {"iss": "https://evil.test"}, None, "could not be verified"),
        ({}, {"exp": 1}, None, "could not be verified"),
        ({}, {}, "openid profile email", "was not allowed"),
    ],
)
async def test_a_bad_answer_never_signs_in(setup, answer, claims, scope, words):
    server, vault, session = setup
    server.answer, server.claims = answer, claims
    server.scope = scope or server.scope
    with pytest.raises(SignInError, match=words):
        await session.sign_in(server.browser)
    assert not await session.signed_in()
    assert not any("access-" in base64.urlsafe_b64decode(v + "===").decode("latin-1")
                   for k, v in vault.rows.items() if "-a" in k)  # fmt: skip


async def test_a_token_signed_by_another_key_or_unsigned_is_refused():
    claims = {"iss": ISSUER, "aud": CLIENT, "sub": "u", "exp": 2000, "iat": 1000, "nonce": "n"}
    good = signed(claims)
    args = {"client_id": CLIENT, "nonce": "n", "now": 1000}
    assert verify_id_token(good, KEYS, **args)["sub"] == "u"
    none = signed(claims, header={"alg": "none", "kid": "k1"})
    head, body, mark = good.split(".")
    changed = f"{head}.{b64(json.dumps({**claims, 'sub': 'v'}).encode())}.{mark}"
    for bad in (signed(claims, OTHER), none, changed, f"{head}.{body}.", "x", ""):
        with pytest.raises(SignInError):
            verify_id_token(bad, KEYS, **args)


async def test_a_stranger_cannot_answer_the_callback(setup):
    server, _, session = setup
    seen = []

    async def attacker(url):
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
        async with httpx.AsyncClient() as person:
            for target, params, headers in (
                (query["redirect_uri"], {"code": "x", "state": "wrong"}, {}),
                (query["redirect_uri"], {"code": "x", "state": query["state"]}, {"Host": "a.test"}),
                (query["redirect_uri"].replace("/auth", ""), {"state": query["state"]}, {}),
            ):
                seen.append((await person.get(target, params=params, headers=headers)).status_code)
        await server.browser(url)

    account = await session.sign_in(attacker)
    assert seen == [404, 404, 404] and account.subject == "user-1"


async def test_another_account_does_not_replace_the_first(setup):
    server, _, session = setup
    await session.sign_in(server.browser)
    server.claims = {"sub": "user-2"}
    with pytest.raises(SignInError, match="another ChatGPT account"):
        await session.sign_in(server.browser)
    assert (await session.account()).subject == "user-1"
    assert (await session.access_token()).startswith("access-1-")
    await session.sign_out(forget=True)
    assert (await session.sign_in(server.browser)).subject == "user-2"


async def test_a_token_is_renewed_once_for_many_callers_and_rotated(setup):
    server, vault, session = setup
    await session.sign_in(server.browser)
    server.now += 3550
    tokens = await asyncio.gather(*(session.access_token() for _ in range(5)))
    assert len(set(tokens)) == 1 and tokens[0].startswith("access-2-")
    renewals = [form for url, form in server.forms if form.get("grant_type") == "refresh_token"]
    assert len(renewals) == 1 and renewals[0]["refresh_token"] == "refresh-1"
    assert "scope" not in renewals[0] and renewals[0]["client_id"] == CLIENT
    server.now += 3550
    await session.access_token()
    assert server.forms[-1][1]["refresh_token"] == "refresh-2"
    # Only one copy of the tokens is left.
    slots = {k.rsplit("chatgpt-", 1)[1][0] for k in vault.rows if k[-1].isdigit()}
    assert len(slots) == 1


async def test_a_dead_refresh_token_signs_out_but_a_bad_moment_does_not(setup):
    server, _, session = setup
    await session.sign_in(server.browser)
    server.now += 3590
    server.refresh_error = "temporarily_unavailable"
    with pytest.raises(ProviderError, match="could not be renewed"):
        await session.access_token()
    assert await session.signed_in()
    server.refresh_error = "refresh_token_reused"
    with pytest.raises(ProviderError, match="again"):
        await session.access_token()
    assert not await session.signed_in() and await session.account() is not None


async def test_sign_out_says_when_openai_did_not_confirm(setup):
    server, vault, session = setup
    await session.sign_in(server.browser)
    server.revoke_status = 503
    assert await session.sign_out(forget=True) is False
    assert server.forms[-1][1]["token"] == "refresh-1"
    assert [k.rsplit(".", 1)[1] for k in vault.rows] == ["chatgpt-host"]


SCHEMA = {
    "discriminator": {"mapping": {"finish": "#/$defs/F", "fail": "#/$defs/X"}},
    "$defs": {
        "F": {"type": "object", "properties": {"kind": {}, "result": {"type": "string"}}},
        "X": {"type": "object", "properties": {"kind": {}, "reason": {"type": "string"}}},
    },
}
READ = {"name": "web.read", "description": "d", "risk": "read", "arguments": {"type": "object"}}
LIMIT = {"code": "subscription_sharing_usage_limit_exceeded"}
AWAY = httpx.Response(302, headers={"location": "https://evil.test"})
REQUEST = GenerationRequest(
    instructions="Do it",
    context={"tools": [READ]},
    output_schema=SCHEMA,
    max_output_tokens=500,
)


def sse(*events):
    text = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
    return httpx.Response(200, text=text, headers={"content-type": "text/event-stream"})


CALL = {
    "type": "function_call",
    "name": "web_read",
    "namespace": "zoro",
    "arguments": '{"urls": []}',
    "status": "completed",
}
DONE = {
    "type": "response.completed",
    "response": {
        "status": "completed",
        "output": [CALL],
        "usage": {"input_tokens": 7, "output_tokens": 3},
    },
}


async def test_a_request_has_the_one_form_this_route_takes(setup):
    server, _, session = setup
    await session.sign_in(server.browser)
    server.stream = sse({"type": "response.created", "response": {}}, DONE)
    result = await ChatGPTProvider(session, model="gpt-6.2-sol").generate(REQUEST)
    assert result.data == {"kind": "tool", "call": {"name": "web.read", "arguments": {"urls": []}}}
    assert (result.usage.provider, result.usage.input_tokens) == ("chatgpt", 7)
    sent = json.loads(server.requests[-1].content)
    assert set(sent) == {"model", "instructions", "input", "tools", "store", "stream"}
    assert sent["store"] is False and sent["stream"] is True
    (space,) = sent["tools"]
    assert space["type"] == "namespace" and len(space["tools"]) == 3
    assert server.requests[-1].headers["authorization"].startswith("Bearer access-1-")


async def test_items_from_the_stream_count_when_the_end_has_none(setup):
    server, _, session = setup
    await session.sign_in(server.browser)
    end = {"type": "response.completed", "response": {**DONE["response"], "output": []}}
    server.stream = sse({"type": "response.output_item.done", "item": CALL}, end)
    result = await ChatGPTProvider(session, model="m").generate(REQUEST)
    assert result.data["call"]["name"] == "web.read"


@pytest.mark.parametrize(
    ("response", "code", "words"),
    [
        (sse({"type": "response.output_item.done", "item": CALL}), "provider_unavailable", "inter"),
        (sse({"type": "response.incomplete", "response": {}}), "invalid_model_output", "stopped"),
        (
            sse({
                "type": "response.failed",
                "response": {"error": {"code": "subscription_sharing_usage_limit_exceeded"}},
            }),
            "provider_rate_limited",
            "chatgpt.com/settings/usage",
        ),
        (
            httpx.Response(429, json={"error": LIMIT}),
            "provider_rate_limited",
            "chatgpt.com/settings/usage",
        ),
        (httpx.Response(403, json={"detail": "access-1-xxx"}), "provider_http_error", "not allow"),
        (AWAY, "provider_http_error", "302"),
        (
            sse({**DONE, "response": {**DONE["response"], "output": [{**CALL, "namespace": "x"}]}}),
            "invalid_model_output",
            "complete",
        ),
    ],
)  # fmt: skip
async def test_every_other_ending_is_an_error_and_is_not_repeated(setup, response, code, words):
    server, _, session = setup
    await session.sign_in(server.browser)
    server.stream = response
    with pytest.raises(ProviderError, match=words) as error:
        await ChatGPTProvider(session, model="m").generate(REQUEST)
    assert error.value.code == code and "access-" not in str(error.value)
    assert len(server.requests) == 1


async def test_the_picker_lists_the_plans_models_and_a_sign_out_stops_them(setup, tmp_path):
    server, vault, session = setup
    hub = ModelHub(session.client, store=session.store, verified_path=tmp_path / "v.json")
    await hub.initialize(None)
    assert await hub.chatgpt_sign_in(server.browser) == "ada@example.test"
    await hub.discover()
    ids = [c["id"] for c in hub.view()["choices"] if c["id"].startswith("chatgpt:")]
    assert ids == ["chatgpt:gpt-6.2-sol"]
    await hub.switch("chatgpt:gpt-6.2-sol")
    server.stream = sse(DONE)
    assert (await hub.generate(REQUEST)).data["kind"] == "tool"
    server.now += 3550  # A renewal does not look like a changed key.
    server.stream = sse(DONE)
    assert (await hub.generate(REQUEST)).data["kind"] == "tool"
    assert await hub.chatgpt_sign_out() is True
    with pytest.raises(ProviderError, match="removed"):
        await hub.generate(REQUEST)
    assert not any(c["id"].startswith("chatgpt:") for c in hub.view()["choices"])
