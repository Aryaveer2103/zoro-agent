"""Phase U: the shell core's persona surfaces, settings and new commands (D74-D79)."""

import asyncio
import json

import pytest
from test_runtime import ScriptedModel, action
from test_shell_core import Harness, write_then_finish
from test_tools import EchoArgs, EchoResult

from zoro.persona import settings as persona_settings
from zoro.persona.settings import Companion
from zoro.policy.risk import ActionRisk
from zoro.tools.base import Tool


def untemplated_tool(effects):
    async def pay(args):
        effects.append(args.text)
        return EchoResult(text=args.text)

    return Tool("payments.send", "pay", EchoArgs, EchoResult, ActionRisk.EXTERNAL_WRITE, pay)


async def test_an_action_without_a_template_is_denied_before_any_card(tmp_path):
    model = ScriptedModel(action("payments.send", text="10"), {"kind": "finish", "result": "ok"})
    h = Harness(tmp_path, model)
    h.registry.register(untemplated_tool(h.effects))
    await h.start()
    h.core.submit("pay")
    await h.finished()
    assert h.effects == []  # Never executed.
    assert "show" not in h.ui.calls  # No card was ever shown.
    assert "I don't have a card for \u201cpayments.send\u201d, so I won't run it." in h.texts()
    assert any("won't run it" in step["text"] for step in h.view()["steps"])
    await h.stop()


async def test_card_carries_the_persona_line_facts_and_equal_buttons(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    assert card["line"] == "I'd like to run the test write tool."
    assert (card["go"], card["stop"]) == ("Go ahead", "Not now")
    assert ["Tool", "write"] in card["facts"] and ["Risk", "external_write"] in card["facts"]
    assert "can't take a yes by voice" in card["voice_note"]
    assert h.view()["phase"] == "waiting"
    h.core.approve(card["call_id"])
    await h.finished()
    kinds = [step["kind"] for step in h.view()["steps"]]
    assert kinds[0] == "think" and "ask" in kinds and kinds[-1] == "done"
    assert h.view()["phase"] == "done"
    await h.stop()


async def test_steps_come_from_real_events_only(tmp_path):
    import logging

    from zoro.shell.events import LogHandler

    h = Harness(tmp_path, write_then_finish())
    handler = LogHandler(h.log, h.core.describe)
    logger = logging.getLogger("zoro")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    try:
        await h.start()
        h.core.submit("write")
        card = await h.pending()
        h.core.approve(card["call_id"])
        await h.finished()
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
    texts = [step["text"] for step in h.view()["steps"]]
    assert texts[0] == "Thinking…"
    assert "Working in an app…" in texts  # tool_requested for an unlisted tool
    assert "Need your OK →" in texts and texts[-1] == "Done"
    await h.stop()


async def test_denial_step_uses_the_template(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.core.deny(card["call_id"])
    await h.finished()
    assert "Okay, I didn't do it (\u201cwrite\u201d)." in [s["text"] for s in h.view()["steps"]]
    await h.stop()


async def test_settings_are_validated_saved_and_published(tmp_path):
    path = tmp_path / "settings.json"
    h = Harness(tmp_path, write_then_finish())
    h.core._settings_path = path
    await h.start()
    h.core.settings({"name": "Mira", "style": "calm", "language": "hi-en"})
    await h.until(lambda: path.exists())
    assert persona_settings.load(path).name == "Mira"
    assert h.view()["companion"]["style"] == "calm"
    h.core.settings({"look": "dragon"})
    assert h.view()["companion"]["look"] == "pebble"
    assert "refused" in h.kinds() and h.view()["toast"]["text"].startswith("look must be")
    h.core.settings({"undo_history": 10})
    assert h.view()["restart_needed"] == ["undo_history"]
    await h.stop()


async def test_hindi_english_style_changes_the_card_line(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    h.core.companion = Companion(language="hi-en")
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    assert card["line"] == "Mujhe test write tool chalana hai."
    assert (card["go"], card["stop"]) == ("Haan, karo", "Abhi nahi")
    h.core.deny(card["call_id"])
    await h.finished()
    await h.stop()


class FakeHub:
    def __init__(self):
        self.stored = {}

    def view(self):
        return {"selected": None, "choices": []}

    async def add_key(self, provider, key):
        if provider == "bad":
            raise RuntimeError("backend said sk-secret-value")
        self.stored[provider] = key

    async def remove_key(self, provider):
        self.stored.pop(provider, None)

    async def keys_present(self):
        return {"openai": "openai" in self.stored, "groq": False}


async def test_keys_go_to_the_hub_and_never_into_the_view_or_log(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    hub = FakeHub()
    h.core.set_model_hub(hub)
    await h.start()
    key = "sk-test-abcdefghijklmnop"
    h.core.store_key("openai", key)
    await h.until(lambda: h.view()["keys"].get("openai"))
    h.core.store_key("bad", "sk-secret-value")
    await h.until(lambda: "Key change failed" in h.texts())
    everything = json.dumps(h.log.read(0))
    assert key not in everything and "sk-secret-value" not in everything
    assert hub.stored == {"openai": key}
    h.core.remove_key("openai")
    await h.until(lambda: h.view()["keys"].get("openai") is False)
    await h.stop()


async def test_open_link_accepts_only_plain_web_links(tmp_path, monkeypatch):
    import webbrowser

    opened = []
    monkeypatch.setattr(webbrowser, "open", lambda url, new=0: opened.append(url))
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.open_link("https://example.com/x")
    h.core.open_link("https://user:pw@example.com/")
    h.core.open_link("ftp://example.com/")
    await h.until(lambda: opened)
    assert opened == ["https://example.com/x"]
    assert h.texts().count("Only plain http(s) links open") == 2
    await h.stop()


async def test_app_list_editor_uses_the_desktop_validation(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    h.core.apps_path = tmp_path / "desktop.json"
    await h.start()
    h.core.save_apps('{"apps": [{"name": "Shell", "process": "x.exe", "uri": "file:///C:/x"}]}')
    assert "App list not saved" in h.texts() and not h.core.apps_path.exists()
    good = '{"apps": [{"name": "Notepad", "process": "notepad.exe"}]}'
    h.core.save_apps(good)
    await h.until(lambda: h.core.apps_path.exists())
    from zoro.storage import read_document

    assert json.loads(h.core.apps_path.read_text(encoding="utf-8"))["_format_version"] == 1
    assert read_document(h.core.apps_path) == json.loads(good)
    await h.until(lambda: "desktop_apps" in h.view()["restart_needed"])
    await h.stop()


async def test_settings_never_create_an_app_list_or_any_grant(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    h.core._settings_path = tmp_path / "settings.json"
    h.core.apps_path = tmp_path / "desktop.json"
    await h.start()
    h.core.settings({"onboarded": True, "name": "Mira"})
    await h.until(lambda: (tmp_path / "settings.json").exists())
    assert not (tmp_path / "desktop.json").exists()
    assert h.view()["grant"] is None
    await h.stop()


async def test_folder_choice_happens_only_in_the_system_dialog(tmp_path):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    h.core.pick_folder()
    assert "Folder access is unavailable" in h.texts()
    picked = []
    h.core.folder_picker = lambda done: picked.append(done) or True
    h.core.pick_folder()
    picked[0](None)  # Cancelled in the dialog: nothing happens.
    await asyncio.sleep(0.05)
    assert h.view()["grant"] is None
    await h.stop()


async def test_a_folder_chosen_for_changes_gives_the_file_tools_and_nothing_more(tmp_path):
    from contextlib import AsyncExitStack

    from zoro.session import add_read_grant, add_write_grant

    folder, other = tmp_path / "docs", tmp_path / "other"
    folder.mkdir()
    other.mkdir()
    h = Harness(tmp_path, write_then_finish())
    async with AsyncExitStack() as stack:
        h.session.stack, h.session.documents = stack, True
        await add_read_grant(h.session, folder)
        names = {s.name for s in h.registry.specs()}
        assert "documents.read" in names and "documents.create" not in names
        with pytest.raises(Exception, match="same root"):
            await add_write_grant(h.session, other)
        assert h.session.writer is None and "workspace.create" not in {
            s.name for s in h.registry.specs()
        }
        await add_write_grant(h.session, folder)
        added = {s.name for s in h.registry.specs()} - names
        assert {"workspace.create", "workspace.organise", "documents.create"} <= added
        assert all(name.startswith(("workspace.", "documents.")) for name in added)
        assert h.session.mutations is not None
        with pytest.raises(ValueError, match="already"):
            await add_write_grant(h.session, folder)


async def test_choosing_a_folder_for_changes_from_the_window(tmp_path):
    from contextlib import AsyncExitStack

    folder = tmp_path / "docs"
    folder.mkdir()
    h = Harness(tmp_path, write_then_finish())
    async with AsyncExitStack() as stack:
        h.session.stack = stack
        await h.start()
        assert (h.view()["grant"], h.view()["grant_change"]) == (None, False)
        picked = []
        h.core.folder_picker = lambda done: picked.append(done) or True
        h.core.pick_folder(True)
        assert h.view()["grant"] is None  # Nothing before the person's choice in the dialog.
        picked[0](str(folder))
        await h.until(lambda: h.view()["grant_change"])
        assert h.view()["grant"] == "docs" and h.session.reader is not None
        h.core.pick_folder(True)
        assert len(picked) == 1  # One folder for each session.
        await h.stop()


async def test_a_chosen_folder_becomes_the_sessions_one_read_grant(tmp_path):
    from contextlib import AsyncExitStack

    from zoro.session import add_read_grant

    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "a.txt").write_text("hello", encoding="utf-8")
    h = Harness(tmp_path, write_then_finish())
    async with AsyncExitStack() as stack:
        h.session.stack = stack
        await add_read_grant(h.session, folder)
        assert "workspace.read" in {s.name for s in h.registry.specs()}
        with pytest.raises(ValueError, match="already readable"):
            await add_read_grant(h.session, folder)
    assert h.session.reader is not None


# U.2: a first start with no model chosen yet (D78).


async def test_hub_can_start_with_no_model_and_refuses_to_generate(tmp_path):
    import httpx
    from test_model_credentials import Vault

    from zoro.intelligence.generative.base import ProviderError
    from zoro.intelligence.generative.credentials import CredentialStore
    from zoro.intelligence.generative.hub import ModelHub

    async with httpx.AsyncClient() as client:
        hub = ModelHub(
            client, store=CredentialStore(backend=Vault()), verified_path=tmp_path / "v.json"
        )
        await hub.initialize(None)
        assert hub.view()["selected"] is None and hub.view()["choices"]
        with pytest.raises(ProviderError, match="Choose a model"):
            await hub.generate(None)
        await hub.add_key("groq", "gsk-test-key-123456")
        assert (await hub.keys_present())["groq"] is True
        assert "gsk-test-key-123456" not in json.dumps(hub.view())


class NoModelHub(FakeHub):
    def __init__(self):
        super().__init__()
        self.selected = None

    def view(self):
        return {
            "selected": self.selected,
            "choices": [{"id": "ollama:x", "label": "ollama:x", "status": "untested"}],
        }

    async def switch(self, choice):
        self.selected = choice


async def test_no_model_refuses_tasks_and_a_choice_is_remembered(tmp_path):
    path = tmp_path / "settings.json"
    h = Harness(tmp_path, write_then_finish())
    h.core._settings_path = path
    hub = NoModelHub()
    h.core.set_model_hub(hub)
    await h.start()
    h.core.submit("write")
    assert h.core._task is None and "Choose a model first" in h.texts()
    h.core.select_model("ollama:x")
    await h.until(lambda: path.exists())
    assert persona_settings.load(path).model == "ollama:x"
    await h.stop()


def test_shell_starts_without_a_model_but_the_cli_still_needs_one(monkeypatch):
    from zoro.shell import app

    monkeypatch.delenv("ZORO_MODEL", raising=False)
    args = app.parse_args([])
    assert args.model == ""


def test_settings_model_is_validated():
    with pytest.raises(ValueError):
        persona_settings.patch(Companion(), {"model": "has spaces"})
    assert persona_settings.patch(Companion(), {"model": "groq:openai/gpt-oss-120b"}).model
