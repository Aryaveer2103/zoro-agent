"""D165: the talk button, the quick bar, the current place and ChatGPT sign-in from the window."""

import asyncio

import pytest
from test_shell_core import Harness, write_then_finish
from test_shell_window import driver

from zoro.agent.state import MEMORY_RECALL_ID, AgentState, Observation
from zoro.intelligence.generative.chatgpt import SignInError
from zoro.shell import core as core_module
from zoro.shell import window as window_module


class Hub:
    def __init__(self, error=None):
        self.error, self.calls, self.opened = error, [], []
        self.gate = asyncio.Event()

    async def chatgpt_sign_in(self, open_browser):
        self.calls.append("in")
        await self.gate.wait()
        if self.error is not None:
            raise self.error
        return "person@example.com"

    async def chatgpt_sign_out(self, *, forget=False):
        self.calls.append(("out", forget))
        return True

    async def keys_present(self):
        return {"chatgpt": "in" in self.calls}

    async def discover(self):
        return []

    def view(self):
        return {"selected": "chatgpt:x", "choices": []}


async def started(tmp_path, hub=None):
    h = Harness(tmp_path, write_then_finish())
    await h.start()
    if hub is not None:
        h.core._model_hub = hub
        h.core._discover_models = _nothing
    return h


async def _nothing():
    return None


async def test_sign_in_shows_that_it_waits_and_then_the_plan_notice(tmp_path):
    hub = Hub()
    h = await started(tmp_path, hub)
    h.core.chatgpt(True)
    await h.until(lambda: h.view()["signing_in"])
    h.core.chatgpt(True)  # A second press does not start a second sign-in.
    await asyncio.sleep(0.02)
    assert hub.calls == ["in"]
    hub.gate.set()
    await h.until(lambda: not h.view()["signing_in"])
    assert h.view()["toast"]["text"] == "You're using your ChatGPT plan"
    assert "person@example.com" not in str(h.log.read(0))  # The address is not needed here.
    h.core.chatgpt(False)
    await h.until(lambda: ("out", True) in hub.calls)
    await h.stop()


@pytest.mark.parametrize("error", [SignInError("Sign-in was cancelled"), RuntimeError("secret-x")])
async def test_a_failed_sign_in_says_so_without_leaking_anything(tmp_path, error):
    hub = Hub(error)
    hub.gate.set()
    h = await started(tmp_path, hub)
    h.core.chatgpt(True)
    await h.until(lambda: "ign-in" in h.texts())
    assert "secret-x" not in str(h.log.read(0)) and not h.view()["signing_in"]
    await h.stop()


async def test_no_sign_in_during_a_task_or_without_a_hub(tmp_path):
    h = await started(tmp_path)
    h.core.chatgpt(True)
    assert "unavailable" in h.texts()
    hub = Hub()
    h.core._model_hub = hub
    h.core.submit("write")
    await h.pending()
    h.core.chatgpt(True)
    await asyncio.sleep(0.02)
    assert hub.calls == []
    await h.stop()


async def test_the_talk_button_needs_voice(tmp_path):
    h = await started(tmp_path)
    h.core.talk()
    assert "Voice is off" in h.texts()
    await h.stop()


def test_the_talk_button_starts_and_then_stops_listening():
    from voice_fakes import VoiceHarness

    h = VoiceHarness()
    h.voice.talk()
    assert h.view()["mic"] == "listening"
    h.mic.speak(seconds=1.0)
    h.voice.talk()
    h.settle()
    assert h.view()["mic"] == "off"


def seen(call_id="c", **data):
    return Observation(call_id=call_id, tool="t", data=data)


def test_the_place_is_the_last_page_app_or_file_and_never_a_memory():
    state = AgentState(goal="x")
    assert core_module._place(None) is None and core_module._place(state) is None
    state.observations = [
        seen(url="https://example.com/a"),
        seen(path="Notes/a‮.txt"),
        seen(count=3),
        seen(call_id=MEMORY_RECALL_ID, path="old.txt"),
    ]
    assert core_module._place(state) == {"kind": "file", "text": "Notes/a.txt"}
    state.observations.pop(1)
    assert core_module._place(state) == {"kind": "page", "text": "https://example.com/a"}


def test_the_quick_bar_shows_small_hides_and_grows_back():
    ui, window, _ = driver()
    window.resize = lambda *size: window.calls.append(size)
    full = (window_module.WINDOW_OPTIONS["width"], window_module.WINDOW_OPTIONS["height"])
    ui.quick()
    assert window_module.QUICK_SIZE in window.calls and "show" in window.calls
    ui.quick()
    assert window.calls[-1] == "hide"
    ui.quick()
    window.calls.clear()
    ui.toggle()  # The full window's key turns the bar into the window instead of hiding it.
    assert full in window.calls and "hide" not in window.calls
    ui.toggle()
    assert window.calls[-1] == "hide"


def test_the_smallest_allowed_window_fits_the_quick_bar():
    width, height = window_module.WINDOW_OPTIONS["min_size"]
    assert width <= window_module.QUICK_SIZE[0] and height <= window_module.QUICK_SIZE[1]


async def test_a_switch_is_saved_and_said_to_apply_at_the_next_start(tmp_path):
    from zoro import powers

    h = await started(tmp_path)
    h.core.power("clipboard", True)
    assert "cannot be changed" in h.texts()
    h.core.task_folder = tmp_path
    h.core.set_powers(powers.Powers())
    h.core.power("clipboard", True)
    await h.until(lambda: h.view()["restart_needed"] == ["powers"])
    assert powers.load(tmp_path).clipboard is True
    assert {"clipboard"} <= {p["name"] for p in h.view()["powers"] if p["on"]}
    h.core.power("clipboard", False)
    await h.until(lambda: h.view()["restart_needed"] == [])
    await h.stop()


@pytest.mark.parametrize("args", [(), ("web",), ("web", 1), ("shell", True), ("web", True, 1)])
def test_only_a_known_switch_reaches_the_core(args):
    from test_shell_window import registered

    window, recorder, _ = registered()
    assert window._functions["power"](*args) is False
    assert recorder.calls == []
    assert window._functions["power"]("web", False) is True
