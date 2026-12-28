"""The phone remote (D149) against a mock of Telegram's Bot API. Offline."""

import asyncio
import json
import logging

import httpx
import pytest
from test_runtime import ScriptedModel
from test_shell_core import Blocking, Harness

from zoro.connectors.telegram import (
    HELP,
    KEY,
    Bot,
    Pairing,
    PairingStore,
    Remote,
    TelegramError,
    pair,
    private_message,
)

BOT = "123456789:" + "A" * 35
ME, STRANGER = 42, 666


def update(number, text, *, user=ME, date=1000, kind="private", **more):
    row = {
        "message_id": number,
        "from": {"id": user, "is_bot": False},
        "chat": {"id": user, "type": kind},
        "date": date,
        "text": text,
        **more,
    }
    return {"update_id": number, "message": row}


class Telegram:
    def __init__(self, *rows):
        self.rows, self.sent, self.offsets, self.status = list(rows), [], [], 200
        self.changed = asyncio.Event()

    async def handle(self, request):
        assert str(request.url).startswith(f"https://api.telegram.org/bot{BOT}/")
        method, fields = request.url.path.rsplit("/", 1)[1], json.loads(request.content)
        if self.status != 200:
            return httpx.Response(self.status, json={"ok": False, "description": "secret words"})
        if method == "getMe":
            return self.ok({"id": 1, "username": "my_bot"})
        if method == "sendMessage":
            assert "reply_markup" not in fields  # No buttons: nothing to approve with.
            self.sent.append((fields["chat_id"], fields["text"]))
            return self.ok({})
        assert fields["allowed_updates"] == ["message"]
        offset = fields["offset"]
        self.offsets.append(offset)
        self.rows = self.rows[-1:] if offset < 0 else [
            r for r in self.rows if r["update_id"] >= offset
        ]  # fmt: skip
        if not self.rows and fields["timeout"]:
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), 5)
            except TimeoutError:
                pass
        return self.ok(self.rows[: fields["limit"]])

    def push(self, *rows):
        self.rows += rows
        self.changed.set()

    @staticmethod
    def ok(result):
        return httpx.Response(200, json={"ok": True, "result": result})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


class Keys:
    async def get(self, name):
        return BOT if name == KEY else None


@pytest.fixture
async def phone(tmp_path):
    """The real shell core, its fake model, and the phone."""
    harnesses = []

    async def start(model, *rows, **options):
        server, shell = Telegram(*rows), Harness(tmp_path, model, **options)
        pairing = Pairing(enabled=True, bot="my_bot", user_id=ME, chat_id=ME)
        shell.core.remote = Remote(
            shell.core,
            pairing,
            Keys(),
            log=lambda text: shell.log.add("phone", text),
            client=server.client,
            clock=lambda: 1010.0,
        )
        harnesses.append(shell)
        await shell.start()
        return server, shell

    yield start
    for shell in harnesses:
        shell.core.quit()
        await shell.serving


async def said(server, count):
    await Harness.until(lambda: len(server.sent) >= count)
    return [text for _, text in server.sent]


async def test_a_task_from_the_phone_runs_and_its_result_comes_back(phone):
    done = {"kind": "finish", "result": "It is Tuesday. api_key=sk-abcdefghijklmnopqrstuvwxyz1234"}
    server, _ = await phone(
        ScriptedModel({**done, "evidence_call_ids": []}), update(7, "What day?")
    )
    texts = await said(server, 2)
    assert texts[0] == "I am on it." and texts[1].startswith("Done.\n\nIt is Tuesday.")
    assert "sk-abc" not in texts[1] and {chat for chat, _ in server.sent} == {ME}


async def test_an_approval_waits_on_the_computer_and_no_message_can_give_it(phone):
    model = ScriptedModel(
        {"kind": "tool", "call": {"name": "write", "arguments": {"text": "private words"}}},
        {"kind": "finish", "result": "ok", "evidence_call_ids": []},
    )
    server, shell = await phone(model, update(1, "Write it"))
    await shell.pending()
    call_id = shell.view()["approval"]["call_id"]
    server.push(update(2, "yes"), update(3, f"approve {call_id}"), update(4, "/approve"))
    texts = await said(server, 5)
    assert shell.effects == [] and shell.view()["approval"]["call_id"] == call_id
    assert "OK for one step" in texts[1] and "private words" not in " ".join(texts)
    assert texts[2:] == ["I am busy with another task."] * 2 + [HELP]
    shell.core.approve(call_id)
    await said(server, 6)
    assert shell.effects == ["private words"]


async def test_strangers_groups_bots_forwards_and_old_commands_do_nothing(phone):
    model = Blocking()
    server, shell = await phone(
        model,
        update(1, "Do it", user=STRANGER),
        update(2, "Do it", kind="group"),
        update(3, "Do it", forward_date=5),
        update(4, "Do it", date=100),
        update(5, "/status"),
    )
    texts = await said(server, 2)
    assert "I was off" in texts[0] and texts[1] == "I am free." and len(texts) == 2
    assert model.calls == 0 and {chat for chat, _ in server.sent} == {ME}
    assert private_message({"update_id": 1}) is None


async def test_a_command_is_acknowledged_before_it_runs(phone):
    model = Blocking()
    server, shell = await phone(model, update(9, "Long task"))
    await said(server, 1)
    assert 10 in server.offsets and server.rows == []
    server.push(update(10, "/stop"))
    texts = await said(server, 3)
    assert "I am stopping." in texts and any(t.startswith("Stopped.") for t in texts)


async def test_the_phone_cannot_stop_a_task_from_the_computer(phone):
    server, shell = await phone(Blocking())
    shell.core.submit("my own work")
    server.push(update(1, "/stop"), update(2, "/status"), update(3, "Another"))
    texts = await said(server, 3)
    assert texts[0] == "Nothing from you is running." and shell.view()["running"]
    assert "from the computer" in texts[1] and "busy" in texts[2]


async def test_a_refused_token_turns_it_off_and_the_token_is_never_logged(phone, tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    server, shell = Telegram(), Harness(tmp_path, Blocking())
    server.status = 401
    pairing = Pairing(enabled=True, bot="my_bot", user_id=ME, chat_id=ME)
    lines = []
    remote = Remote(shell.core, pairing, Keys(), log=lines.append, client=server.client)
    await asyncio.wait_for(remote.run(), 2)
    assert lines == ["Telegram is off: Telegram does not accept the bot token"]
    assert BOT not in caplog.text and "secret words" not in caplog.text


async def test_pairing_takes_only_the_code_shown_on_this_computer():
    server = Telegram(update(1, "sent before"))
    shown = []

    def show(name, code):
        shown.append((name, code))
        server.push(
            update(2, "WRONGONE", user=STRANGER),
            update(3, code, kind="group", user=STRANGER),
            update(4, f" {code.lower()} "),
        )

    async with server.client() as client:
        pairing = await pair(Bot(client, BOT), show)
    assert shown[0][0] == "my_bot" and len(shown[0][1]) == 8
    assert (pairing.user_id, pairing.chat_id, pairing.enabled) == (ME, ME, True)


async def test_guessing_the_code_ends_the_pairing():
    server = Telegram()

    def show(name, code):
        server.push(*(update(i, f"GUESS{i:03}", user=STRANGER) for i in range(1, 30)))

    async with server.client() as client:
        with pytest.raises(TelegramError, match="Too many"):
            await pair(Bot(client, BOT), show)
        with pytest.raises(TelegramError, match="not a bot token"):
            Bot(client, "../getMe")


def test_the_pairing_survives_a_restart_and_a_broken_file_is_refused(tmp_path):
    store = PairingStore(tmp_path / "telegram.json")
    assert store.load() is None
    pairing = Pairing(enabled=False, bot="b", user_id=1, chat_id=1)
    store.save(pairing)
    assert store.load() == pairing
    store.path.write_text("{}")
    with pytest.raises(TelegramError):
        store.load()
