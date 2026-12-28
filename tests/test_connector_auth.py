import httpx
import pytest

from zoro.connectors.auth import OAuthLogin
from zoro.connectors.credentials import SCOPES, SERVICE, GraphCredentials
from zoro.tools.base import ToolError


class Vault:
    def __init__(self):
        self.calls = []
        self.data = None

    def set_password(self, service, user, data):
        self.calls.append(("set", service, user))
        self.data = data

    def get_password(self, service, user):
        self.calls.append(("get", service, user))
        return self.data


async def test_official_oauth_uses_pkce_state_exact_scopes_and_only_zoro_vault():
    seen, vault = [], Vault()

    async def route(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "access_token": "synthetic-own-token",
                "expires_in": 3600,
                "scope": "Mail.ReadBasic Calendars.ReadBasic",
            },
        )

    login = OAuthLogin("12345678-1234-1234-1234-123456789abc", "http://127.0.0.1:18765/callback")
    assert "code_challenge_method=S256" in login.authorize_url
    assert "Mail.ReadBasic" in login.authorize_url
    assert "offline_access" not in login.authorize_url
    assert login.verifier not in login.authorize_url
    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        await login.complete(
            client, {"state": [login.state], "code": ["synthetic-code"]}, GraphCredentials(vault)
        )
    assert len(seen) == 1
    assert str(seen[0].url) == "https://login.microsoftonline.com/common/oauth2/v2.0/token"
    assert login.verifier.encode() in seen[0].content
    assert await GraphCredentials(vault).token() == "synthetic-own-token"
    assert all(service == SERVICE and user == "oauth" for _, service, user in vault.calls)


@pytest.mark.parametrize("failure", ["state", "error", "extra-scope", "redirect", "oversize"])
async def test_oauth_fails_closed_and_never_imports_or_retries(failure):
    seen, vault = [], Vault()

    async def route(request):
        seen.append(request)
        if failure == "redirect":
            return httpx.Response(302, headers={"Location": "https://evil.example"})
        if failure == "oversize":
            return httpx.Response(200, content=b"x" * 16385)
        return httpx.Response(
            200, json={"access_token": "sentinel", "expires_in": 3600, "scope": "Mail.ReadWrite"}
        )

    login = OAuthLogin("12345678-1234-1234-1234-123456789abc", "http://127.0.0.1:18765/callback")
    query = {"state": ["wrong" if failure == "state" else login.state], "code": ["sentinel"]}
    if failure == "error":
        query["error"] = ["access_denied"]
    async with httpx.AsyncClient(transport=httpx.MockTransport(route)) as client:
        with pytest.raises(ToolError):
            await login.complete(client, query, GraphCredentials(vault))
    assert not vault.calls
    assert len(seen) <= 1


async def test_absent_or_expired_tokens_never_fall_back_to_environment(monkeypatch):
    monkeypatch.setenv("MICROSOFT_ACCESS_TOKEN", "foreign-app-token")
    vault = Vault()
    with pytest.raises(ToolError):
        await GraphCredentials(vault).token()
    assert vault.calls == [("get", SERVICE, "oauth")]
    with pytest.raises(ToolError):
        await GraphCredentials(vault).save_official_token("x", 3600, frozenset({"Mail.ReadWrite"}))
    assert SCOPES == {"Mail.ReadBasic", "Calendars.ReadBasic"}
