"""A phone remote through the person's own Telegram bot (D149). Off until they set it up.

One paired person can start a task and gets its result. Everybody else is ignored without an
answer. Nothing can be approved from the phone: a card waits on the computer, and the phone is only
told that one is waiting, not what it says. A command is acknowledged to Telegram before it is
acted on, so a crash can lose one but can never run one twice.
"""

import argparse
import asyncio
import getpass
import hmac
import json
import logging
import re
import secrets
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import Field, ValidationError

from zoro import platform
from zoro.contracts import Model
from zoro.intelligence.generative.credentials import CredentialError, CredentialStore
from zoro.memory.privacy import redact
from zoro.product import DATA_FOLDER
from zoro.storage import FormatRefused, read_document, write_document

API = "https://api.telegram.org"
KEY = "telegram-bot"
TOKEN = re.compile(r"\d{5,20}:[A-Za-z0-9_-]{30,64}")
PAIR_S = 300.0
POLL_S = 50
STALE_S = 120.0  # Older commands were sent while Zoro was off.
MAX_GOAL = 2000
MAX_REPLY = 3500
_MAX_BODY = 1_000_000
_WRONG_CODES = 20
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# The bot token is part of every address, so request lines may never reach a log.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

HELP = (
    "Send me a task in one message. /status shows what I am doing, /stop ends the task. "
    "Anything that needs your OK waits on the computer."
)


class TelegramError(Exception):
    """Fixed words. `final`: trying again will not help."""

    def __init__(self, message: str, *, final: bool = False):
        super().__init__(message)
        self.final = final


class Pairing(Model):
    enabled: bool
    bot: str = Field(pattern=r"^[A-Za-z0-9_]{1,64}$")
    user_id: int
    chat_id: int


class PairingStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> Pairing | None:
        if not self.path.exists():
            return None
        try:
            return Pairing.model_validate(read_document(self.path)["pairing"])
        except (FormatRefused, OSError, ValueError, KeyError, TypeError):
            raise TelegramError("The Telegram settings cannot be used", final=True) from None

    def save(self, pairing: Pairing) -> None:
        write_document(self.path, {"pairing": pairing.model_dump(mode="json")})

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


class Bot:
    def __init__(self, client: httpx.AsyncClient, token: str):
        if not TOKEN.fullmatch(token):
            raise TelegramError("That is not a bot token", final=True)
        self._client, self._token = client, token

    async def call(self, method: str, *, wait: float = 20.0, **fields: Any) -> Any:
        """One request, never repeated here. No address or answer text is ever in an error."""
        try:
            response = await self._client.post(
                f"{API}/bot{self._token}/{method}",
                json=fields,
                timeout=wait,
                follow_redirects=False,
            )
            body = json.loads(response.content) if len(response.content) <= _MAX_BODY else {}
        except (httpx.HTTPError, ValueError, RecursionError):
            raise TelegramError("Telegram cannot be reached") from None
        if response.status_code in (401, 404):
            raise TelegramError("Telegram does not accept the bot token", final=True)
        if response.status_code == 409:
            raise TelegramError("Another program uses this bot", final=True)
        if response.status_code != 200 or not isinstance(body, dict) or body.get("ok") is not True:
            raise TelegramError(f"Telegram refused the request (HTTP {response.status_code})")
        return body.get("result")

    async def updates(self, offset: int, wait: int, limit: int = 20) -> list[dict[str, Any]]:
        rows = await self.call(
            "getUpdates",
            wait=wait + 20.0,
            offset=offset,
            timeout=wait,
            limit=limit,
            allowed_updates=["message"],
        )
        if not isinstance(rows, list):
            return []
        return [r for r in rows if isinstance(r, dict) and type(r.get("update_id")) is int]

    async def send(self, chat_id: int, text: str) -> None:
        await self.call(
            "sendMessage",
            chat_id=chat_id,
            text=text[:MAX_REPLY],
            link_preview_options={"is_disabled": True},
        )


class Message(Model):
    user_id: int
    chat_id: int
    sent_at: float
    text: str


def private_message(update: dict[str, Any]) -> Message | None:
    """A text a person wrote to the bot alone; groups, channels, bots and forwards do not count."""
    try:
        row = update["message"]
        if (
            row["chat"]["type"] != "private"
            or row["from"]["is_bot"] is not False
            or row["from"]["id"] != row["chat"]["id"]
            or any(k in row for k in ("forward_origin", "forward_date", "via_bot"))
        ):
            return None
        return Message(
            user_id=row["from"]["id"],
            chat_id=row["chat"]["id"],
            sent_at=float(row["date"]),
            text=row["text"],
        )
    except (KeyError, TypeError, ValueError, ValidationError):
        return None


async def pair(bot: Bot, show: Callable[[str, str], None], *, limit_s: float = PAIR_S) -> Pairing:
    """Whoever sends the code shown on this computer becomes the one paired person."""
    me = await bot.call("getMe")
    name = me.get("username") if isinstance(me, dict) else None
    if not isinstance(name, str):
        raise TelegramError("Telegram's answer was not complete")
    code = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    waiting = await bot.updates(-1, 0)  # Whatever was sent before the code existed is dropped.
    offset = max((u["update_id"] for u in waiting), default=-1) + 1
    show(name, code)
    wrong = 0
    try:
        async with asyncio.timeout(limit_s):
            while True:
                for update in await bot.updates(offset, 25):
                    offset = max(offset, update["update_id"] + 1)
                    message = private_message(update)
                    if message is None:
                        continue
                    given = message.text.strip().upper().encode()
                    if hmac.compare_digest(given, code.encode()):
                        await bot.updates(offset, 0, 1)
                        return Pairing(
                            enabled=True,
                            bot=name,
                            user_id=message.user_id,
                            chat_id=message.chat_id,
                        )
                    wrong += 1
                    if wrong >= _WRONG_CODES:
                        raise TelegramError("Too many wrong codes; start again", final=True)
    except TimeoutError:
        raise TelegramError("The code was not sent in time", final=True) from None


class Computer(Protocol):
    """What the phone may do. There is no way to approve anything."""

    def remote_start(self, goal: str) -> str | None: ...  # None, or why it did not start.
    def remote_stop(self) -> bool: ...
    def remote_status(self) -> str: ...


class Remote:
    """Runs while the window runs. It never raises and never stops the app."""

    def __init__(
        self,
        computer: Computer,
        pairing: Pairing,
        keys: CredentialStore,
        *,
        log: Callable[[str], object],
        client: Callable[[], httpx.AsyncClient] = httpx.AsyncClient,
        clock: Callable[[], float] = time.time,
    ):
        self._computer, self._pairing, self._keys = computer, pairing, keys
        self._log, self._client, self._clock = log, client, clock
        self._outbox: asyncio.Queue[str] = asyncio.Queue(maxsize=20)

    # Called by the shell for a task that came from the phone.

    def on_card(self) -> None:
        self._post("I need your OK for one step. Please look at the computer.")

    def on_result(self, status: str, text: str) -> None:
        words = {"completed": "Done.", "cancelled": "Stopped."}.get(status, "I could not finish.")
        self._post(f"{words}\n\n{redact(text)[0]}".strip())

    def _post(self, text: str) -> None:
        try:
            self._outbox.put_nowait(text)
        except asyncio.QueueFull:
            self._log("A Telegram message was dropped")

    async def run(self) -> None:
        try:
            token = await self._keys.get(KEY)
            if token is None:
                raise TelegramError("The bot token is missing", final=True)
            async with self._client() as client:
                bot = Bot(client, token)
                sender = asyncio.create_task(self._send(bot))
                try:
                    await self._listen(bot)
                finally:
                    sender.cancel()
                    await asyncio.gather(sender, return_exceptions=True)
        except (TelegramError, CredentialError) as exc:
            self._log(f"Telegram is off: {exc}")

    async def _send(self, bot: Bot) -> None:
        while True:
            text = await self._outbox.get()
            try:
                await bot.send(self._pairing.chat_id, text)
            except TelegramError:  # Never sent again: it may have arrived.
                self._log("A Telegram message may not have arrived")

    async def _listen(self, bot: Bot) -> None:
        offset, pause = 0, 1.0
        while True:
            try:
                rows = await bot.updates(offset, POLL_S)
                pause = 1.0
                for row in sorted(rows, key=lambda r: r["update_id"]):
                    if row["update_id"] < offset:
                        continue
                    # Confirmed first: after this, Telegram never gives the same command again.
                    offset = row["update_id"] + 1
                    await bot.updates(offset, 0, 1)
                    self._handle(private_message(row))
            except TelegramError as exc:
                if exc.final:
                    raise
                await asyncio.sleep(pause)
                pause = min(60.0, pause * 2)

    def _handle(self, message: Message | None) -> None:
        if (
            message is None
            or message.user_id != self._pairing.user_id
            or message.chat_id != self._pairing.chat_id
        ):
            return
        text = message.text.strip()
        if self._clock() - message.sent_at > STALE_S:
            self._post("I was off when you sent that, so I did not do it. Send it again.")
        elif text in ("/start", "/help"):
            self._post(HELP)
        elif text == "/status":
            self._post(self._computer.remote_status())
        elif text == "/stop":
            stopped = self._computer.remote_stop()
            self._post("I am stopping." if stopped else "Nothing from you is running.")
        elif not text or text.startswith("/") or len(text) > MAX_GOAL:
            self._post(HELP)
        else:
            refused = self._computer.remote_start(text)
            self._post(refused if refused is not None else "I am on it.")


def pairing_store() -> PairingStore:
    data = platform.local_data()
    if data is None:
        raise TelegramError("There is no folder for Zoro's data", final=True)
    return PairingStore(Path(data) / DATA_FOLDER / "telegram.json")


async def _main(command: str) -> None:
    store, keys = pairing_store(), CredentialStore()
    if command == "setup":
        print("Make a bot with @BotFather in Telegram and copy its token.")
        print("Your tasks and their results will pass through Telegram's servers.")
        token = (await asyncio.to_thread(getpass.getpass, "Bot token (hidden): ")).strip()

        def show(name: str, code: str) -> None:
            print(f"Now send this code to @{name} from your phone within 5 minutes: {code}")

        async with httpx.AsyncClient() as client:
            pairing = await pair(Bot(client, token), show)
        await keys.set(KEY, token)
        await asyncio.to_thread(store.save, pairing)
        print("Paired. It works while the Zoro window runs; restart it if it is open now.")
        return
    pairing_now = await asyncio.to_thread(store.load)
    if command == "status":
        words = "not set up" if pairing_now is None else "on" if pairing_now.enabled else "off"
        print(f"Telegram: {words}")
    elif command == "remove":
        await keys.remove(KEY)
        await asyncio.to_thread(store.remove)
        print("Telegram is removed. You can also delete the bot with @BotFather.")
    elif pairing_now is None:
        raise TelegramError("Set it up first: zoro telegram setup")
    else:
        on = pairing_now.model_copy(update={"enabled": command == "on"})
        await asyncio.to_thread(store.save, on)
        print(f"Telegram: {command} (from the next start of the window)")


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro telegram", description="Your phone as a remote")
    parser.add_argument("command", choices=["setup", "status", "on", "off", "remove"])
    args = parser.parse_args(argv)
    try:
        asyncio.run(_main(args.command))
    except (TelegramError, CredentialError) as exc:
        print(f"zoro telegram: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
