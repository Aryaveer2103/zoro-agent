"""Owner-invoked official Microsoft OAuth authorization code + PKCE route.

Never invoked by an agent tool. It signs into Zoro's own registered public client, stores only
the access token in Zoro's own Windows vault slot, and requests no refresh/write scopes.
"""

import argparse
import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from zoro.connectors.credentials import SCOPES, GraphCredentials
from zoro.tools.base import ToolError

AUTHORITY = "https://login.microsoftonline.com/common/oauth2/v2.0"


class OAuthLogin:
    def __init__(self, client_id: str, redirect_uri: str):
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", client_id):
            raise ValueError("Zoro's registered public-client application ID is required")
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}/callback", redirect_uri):
            raise ValueError("An exact loopback callback is required")
        port = urlsplit(redirect_uri).port
        if port is None or not 1024 <= port <= 65535:
            raise ValueError("Invalid callback port")
        self.client_id, self.redirect_uri = client_id, redirect_uri
        self.state, self.verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )
        self.authorize_url = (
            AUTHORITY
            + "/authorize?"
            + urlencode(
                {
                    "client_id": client_id,
                    "response_type": "code",
                    "redirect_uri": redirect_uri,
                    "response_mode": "query",
                    "scope": " ".join(sorted(SCOPES)),
                    "state": self.state,
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                    "prompt": "consent",
                }
            )
        )
        self._used = False

    async def complete(
        self, client: httpx.AsyncClient, query: dict[str, list[str]], credentials: GraphCredentials
    ) -> None:
        if self._used:
            raise ToolError("connector_auth_required", "OAuth exchange is single-use")
        self._used = True
        state, code = query.get("state", []), query.get("code", [])
        if (
            "error" in query
            or len(state) != 1
            or len(code) != 1
            or not code[0]
            or len(code[0]) > 4096
            or not hmac.compare_digest(state[0], self.state)
        ):
            raise ToolError("connector_auth_required", "OAuth callback refused")
        try:
            async with (
                asyncio.timeout(15),
                client.stream(
                    "POST",
                    AUTHORITY + "/token",
                    data={
                        "client_id": self.client_id,
                        "grant_type": "authorization_code",
                        "code": code[0],
                        "redirect_uri": self.redirect_uri,
                        "code_verifier": self.verifier,
                        "scope": " ".join(sorted(SCOPES)),
                    },
                    headers={"Accept-Encoding": "identity"},
                    follow_redirects=False,
                    timeout=10,
                ) as response,
            ):
                if (
                    response.status_code != 200
                    or response.headers.get("Content-Encoding", "identity") != "identity"
                ):
                    raise ValueError
                raw = bytearray()
                async for chunk in response.aiter_bytes(4096):
                    if len(raw) + len(chunk) > 16384:
                        raise ValueError
                    raw.extend(chunk)
            data = json.loads(raw)
            scopes = frozenset(data["scope"].split())
            await credentials.save_official_token(data["access_token"], data["expires_in"], scopes)
        except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, RecursionError):
            raise ToolError(
                "connector_auth_required", "Official OAuth exchange refused; no retry"
            ) from None


async def login(client_id: str, port: int = 18765) -> None:
    attempt = OAuthLogin(client_id, f"http://127.0.0.1:{port}/callback")
    future: asyncio.Future[dict[str, list[str]]] = asyncio.get_running_loop().create_future()
    connections: set[asyncio.Task[None]] = set()

    async def callback(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(5):
                line = await reader.readline()
                if len(line) > 4096 or not line.startswith(b"GET "):
                    raise ValueError
                target = urlsplit(line.split(b" ", 2)[1].decode("ascii"))
                if target.path != "/callback" or target.scheme or target.netloc:
                    raise ValueError
                query = parse_qs(target.query, max_num_fields=8)
                if not future.done():
                    future.set_result(query)
                writer.write(
                    b"HTTP/1.1 200 OK\r\nConnection: close\r\n"
                    b"Content-Type: text/plain\r\n\r\nReturn to Zoro to check sign-in status."
                )
                await writer.drain()
        except (OSError, ValueError, TimeoutError):
            pass
        finally:
            writer.close()
            await writer.wait_closed()

    def accepted(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(connections) >= 4:
            writer.close()
            return
        task = asyncio.create_task(callback(reader, writer))
        connections.add(task)
        task.add_done_callback(connections.discard)

    server = await asyncio.start_server(accepted, "127.0.0.1", port, limit=4096, backlog=4)
    try:
        print("Open this official Microsoft URL to sign in to Zoro's own application:")
        print(attempt.authorize_url, flush=True)
        async with asyncio.timeout(300):
            query = await future
            async with httpx.AsyncClient(trust_env=False) as client:
                await attempt.complete(client, query, GraphCredentials())
        from zoro.platform.secrets import store_name

        print(f"Zoro sign-in stored in {store_name()}. No send or write scopes requested.")
    finally:
        server.close()
        await server.wait_closed()
        for task in connections:
            task.cancel()
        await asyncio.gather(*connections, return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--port", type=int, default=18765)
    args = parser.parse_args()
    try:
        asyncio.run(login(args.client_id, args.port))
    except (ToolError, ValueError, OSError, TimeoutError, KeyboardInterrupt):
        print("Zoro sign-in did not complete. No fallback or retry was attempted.")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
