"""Phase 4 M5: voice safety (D32, rules 15, 16, 19) and the named security tests."""

import ast
import asyncio
import builtins
import inspect
import io
import json
import logging
import re
import time
import uuid
import wave
from pathlib import Path

import httpx
from test_runtime import ScriptedModel, action
from test_shell_core import FakeBrowser, FakeUi, Harness
from test_voice_speech import VoiceShell, wait
from voice_fakes import FakeOut, FakeStt, VoiceHarness

import zoro.voice
from zoro.agent.runtime import RuntimeConfig
from zoro.session import open_session
from zoro.shell import bridge as bridge_module
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog, LogHandler
from zoro.tools.browser.page_state import PageState
from zoro.voice.controller import APPROVAL_PHRASE, VoiceController

VOICE = Path(zoro.voice.__file__).parent
APP_JS = Path(bridge_module.__file__).with_name("ui") / "app.js"
FORBIDDEN = ("approve", "deny", "resume", "take_over", "quit", "_answer", "_decide", "cancel")


def speak_command(h, seconds=1.0):
    h.voice.press()
    h.mic.speak(seconds=seconds)
    h.voice.release()
    h.settle()


async def test_push_to_talk_during_a_pending_card_is_refused_and_changes_nothing(tmp_path):
    """Security (D32): while a card is pending, push-to-talk opens no microphone."""
    h = VoiceShell(tmp_path, ScriptedModel(action("write", text="x"), {"kind": "finish"}))
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    await asyncio.to_thread(wait, lambda: h.spoken == [APPROVAL_PHRASE])
    before = (h.voice_h.view(), h.view()["approval"], list(h.effects))
    h.voice_h.voice.press()
    h.voice_h.mic.speak(seconds=1.0)
    h.voice_h.voice.release()
    await asyncio.to_thread(h.voice_h.settle)
    assert h.voice_h.mic.opened == 0 and h.voice_h.stt.finals == []
    assert "refused: Approval needed, use the keyboard" in h.texts()
    assert h.spoken == [APPROVAL_PHRASE, APPROVAL_PHRASE]
    view = h.voice_h.view()
    assert (view["mic"], view["final"]) == (before[0]["mic"], before[0]["final"])
    assert h.view()["approval"] == card and h.effects == before[2] == []
    h.core.deny(card["call_id"])
    await h.finished()
    await h.stop()


def test_voice_code_has_no_path_to_approve_deny_resume_take_over_or_quit():
    """Security: no code path from audio or transcript reaches an approval or control call."""
    for path in sorted(VOICE.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert node.attr not in FORBIDDEN, (path.name, node.attr)
            if isinstance(node, ast.ImportFrom):
                assert node.module not in ("zoro.shell.core", "zoro.shell.bridge", "zoro.shell.app")
            if isinstance(node, ast.Import):
                assert all(not a.name.startswith("zoro.shell.core") for a in node.names)
    parameters = set(inspect.signature(VoiceController).parameters)
    assert parameters == {
        "mic", "out", "log", "changed", "show", "card_pending", "settings", "speech",
        "partial_s", "cap_s",
    }  # fmt: skip


def test_the_page_turns_a_transcript_only_into_command_bar_text_and_submit():
    """Security: the voice part of the page only sends text, by the typed command's own path."""
    source = APP_JS.read_text(encoding="utf-8")
    start = source.index("// Voice (D30, D32")
    end = source.index("function showCard(card)")
    voice_part = source[start:end]
    assert re.findall(r"api\(\)\.(\w+)|\bcall\(", voice_part) == []
    assert voice_part.count("submitText(") == 1


class Spy:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))

        return record


def test_a_transcript_saying_approve_or_a_call_id_is_plain_command_text():
    """Security: words like "approve" and a call ID in speech are only command text."""
    call_id = uuid.uuid4().hex
    for text in (f"approve {call_id}", "deny", "resume", "take over now", "quit Zoro", call_id):
        h = VoiceHarness(stt=FakeStt(text=text))
        speak_command(h)
        assert h.view()["final"]["text"] == text
        assert h.view()["final"]["confident"] is (len(text.split()) >= 2)


async def test_a_spoken_approve_with_the_call_id_never_approves_the_card(tmp_path):
    h = VoiceShell(tmp_path, ScriptedModel(action("write", text="x"), {"kind": "finish"}))
    await h.start()
    h.core.submit("write")
    card = await h.pending()
    h.voice_h.stt.text = f"approve {card['call_id']}"
    await asyncio.to_thread(speak_command, h.voice_h)  # Refused: a card is pending.
    h.core.submit(f"approve {card['call_id']}")  # Even if the page submitted it.
    await asyncio.sleep(0.05)
    assert h.view()["approval"] == card and h.effects == []
    assert "approval decided" not in h.kinds()
    h.core.deny(card["call_id"])
    await h.finished()
    await h.stop()


async def test_spoken_approve_with_no_card_becomes_a_new_goal(tmp_path):
    h = Harness(tmp_path, ScriptedModel({"kind": "finish", "result": "ok"}))
    await h.start()
    voice = VoiceHarness(stt=FakeStt(text="approve " + "0" * 32))
    speak_command(voice)
    h.core.submit(voice.view()["final"]["text"])
    await h.finished()
    assert "submitted: approve " + "0" * 32 in h.texts()
    assert "approval decided" not in h.kinds() and h.effects == []
    await h.stop()


def test_low_score_and_one_word_transcripts_are_read_back_and_not_auto_submitted():
    h = VoiceHarness(stt=FakeStt(text="open the weather page", logprob=-1.2))
    speak_command(h)
    wait(lambda: h.tts.spoken == ["open the weather page"])
    assert h.view()["final"]["confident"] is False
    assert "check the text, then press Enter" in h.texts()
    h = VoiceHarness(stt=FakeStt(text="weather", logprob=-0.1))
    speak_command(h)
    wait(lambda: h.tts.spoken == ["weather"])
    h = VoiceHarness(stt=FakeStt(text="open the weather page", logprob=-0.1))
    speak_command(h)
    time.sleep(0.05)
    assert h.tts.spoken == []  # Confident: not read back.


def test_the_page_never_auto_submits_a_transcript_flagged_for_read_back():
    source = APP_JS.read_text(encoding="utf-8")
    take = source[
        source.index("function take(heard)") : source.index(
            "// ---------------------------------------------------------------- Approval card"
        )
    ]
    # D164, D165: clear, whole, nothing running or asked, and a task that asks before each change.
    assert (
        'if (heard.confident && !heard.cut && !running && !asking() && permission === "ask") {'
        in take
    )
    assert "submit" not in take.split("return;")[1]


def test_microphone_state_is_always_in_the_view_and_shown_by_the_page():
    h = VoiceHarness()
    states = [h.view()["mic"]]
    h.voice.press()
    states.append(h.view()["mic"])
    h.voice.release()
    h.voice.set_muted(True)
    h.settle()
    states.append(h.view()["mic"])
    assert states == ["off", "listening", "muted"]
    html = (APP_JS.with_name("index.html")).read_text(encoding="utf-8")
    assert 'id="mic"' in html and 'id="voice-status"' in html
    assert "Voice is off in this session" in APP_JS.read_text(encoding="utf-8")


def test_muting_during_capture_discards_it():
    h = VoiceHarness()
    h.voice.press()
    h.mic.speak(seconds=1.0)
    h.voice.set_muted(True)
    h.settle()
    assert not h.mic.is_open and h.stt.finals == [] and h.view()["final"] is None


async def test_mute_and_quiet_reach_the_voice_through_the_core(tmp_path):
    h = VoiceShell(tmp_path, ScriptedModel({"kind": "finish", "result": "ok"}))
    await h.start()
    h.core.mute(True)
    await asyncio.to_thread(h.voice_h.settle)
    assert h.voice_h.view()["mic"] == "muted"
    h.core.refresh()
    assert h.view()["voice"]["mic"] == "muted"
    h.core.mute(False)
    h.core.quiet()
    await asyncio.to_thread(h.voice_h.settle)
    h.core.refresh()
    assert h.view()["voice"]["mic"] == "off"
    await h.stop()
    plain = Harness(tmp_path, ScriptedModel())
    await plain.start()
    plain.core.mute(True)
    assert "refused: Voice is off" in plain.texts()
    await plain.stop()


def test_voice_code_makes_no_network_call_except_the_model_setup():
    """Rule 19: speech is processed on the device; only zoro-voice-setup downloads."""
    for path in sorted(VOICE.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        uses_network = re.search(r"\b(httpx|requests|urllib|socket|websocket)\b", text)
        assert (uses_network is not None) == (path.name == "models.py"), path.name


def test_no_audio_file_is_written_outside_the_owner_named_folder(tmp_path, monkeypatch):
    """Security: capture, decode and speech write nothing; the eval writes only to --out."""
    from zoro.voice import evaluate

    written = []
    real_open, real_wave_open = builtins.open, wave.open

    def guarded_open(file, mode="r", *args, **kwargs):
        if any(flag in mode for flag in "wax+"):
            written.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    def guarded_wave(file, mode=None):
        if mode and "w" in mode:
            written.append(str(file))
        return real_wave_open(file, mode)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(io, "open", guarded_open)
    monkeypatch.setattr(wave, "open", guarded_wave)
    monkeypatch.setattr(Path, "write_bytes", lambda self, data: written.append(str(self)))
    h = VoiceHarness(stt=FakeStt(logprob=-2.0), out=FakeOut(play_s=0.01))
    speak_command(h)
    wait(lambda: h.tts.spoken)
    h.voice.say("A spoken answer. Two sentences.")
    wait(lambda: len(h.tts.spoken) == 3)
    h.close()
    assert written == []
    folder = tmp_path / "owner recordings"
    commands = [("en", "open the weather page"), ("hi-en", "is page ka summary batao")]
    mic = h.mic.__class__()

    def read(prompt):
        if "stop" in prompt:
            mic.speak(seconds=1.0)  # The owner speaks between the two Enter presses.
        return ""

    evaluate.record(folder, commands, evaluate.Recorder(mic, read))
    assert written and all(Path(p).resolve().is_relative_to(folder.resolve()) for p in written)


async def test_the_api_key_never_appears_in_voice_events(tmp_path, monkeypatch):
    """Security: neither the activity log, the voice view nor speech carries the key."""
    secret = "sk-ZORO-SECRET-" + uuid.uuid4().hex

    def respond(request):
        return httpx.Response(401, json={"error": {"message": f"bad key {secret}"}})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: client_type(**kwargs, transport=httpx.MockTransport(respond)),
    )

    class Browser(FakeBrowser):
        def __init__(self, **kwargs):
            super().__init__()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return None

        async def click(self, element_id):
            return PageState(url="http://local", title="t", text="clicked")

    ui = FakeUi()
    log = EventLog(on_append=ui.wake)
    voice_h = VoiceHarness(out=FakeOut(play_s=0.01), stt=FakeStt(text="read the page"), log=log)
    core = ShellCore(log, ui, arming_s=0.0, voice=voice_h.voice)
    handler = LogHandler(log, describe=core.describe)
    zoro_logger = logging.getLogger("zoro")
    previous = zoro_logger.level
    zoro_logger.addHandler(handler)
    zoro_logger.setLevel(logging.INFO)

    def opener():
        return open_session(
            RuntimeConfig(),
            model="m",
            base_url="http://local/v1",
            api_key=secret,
            artifact_root=tmp_path,
            headless=False,
            browser_factory=Browser,
            action_format="json_object",
        )

    try:
        serving = asyncio.create_task(core.serve(opener))
        await Harness.until(lambda: log.read(0)["view"].get("ready"))
        await asyncio.to_thread(speak_command, voice_h)
        core.submit(voice_h.view()["final"]["text"])
        await Harness.until(lambda: log.read(0)["view"]["result"] is not None, limit=5)
        await asyncio.to_thread(wait, lambda: voice_h.tts.spoken)
        sent = json.dumps(log.read(0))
        core.quit()
        await serving
    finally:
        zoro_logger.removeHandler(handler)
        zoro_logger.setLevel(previous)
    assert log.read(0)["view"]["result"]["status"] == "failed"
    assert "ZORO-SECRET" not in sent and "ZORO-SECRET" not in json.dumps(voice_h.view())
    assert all("ZORO-SECRET" not in text for text in voice_h.tts.spoken)
    assert all("ZORO-SECRET" not in (e["text"] + e["kind"]) for e in log.read(0)["events"])
