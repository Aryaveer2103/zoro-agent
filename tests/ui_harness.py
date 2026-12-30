"""Loads the shell page in Playwright Chromium with a stand-in bridge (no Python shell).

Used by tests/test_shell_ui_browser.py (marker `browser`) and by tests/capture_ui.py for the
screenshots. The stand-in returns canned views; every bridge call is recorded.
"""

import json
from pathlib import Path

UI = Path(__file__).parents[1] / "src" / "zoro" / "shell" / "ui"

STUB = """
(() => {
  const calls = [];
  let view = {};
  let events = [];
  let seq = 0;
  const record = (name) => (...args) => {
    calls.push([name, ...args]);
    return Promise.resolve(true);
  };
  const api = {
    events: (after) => Promise.resolve({ seq, events: events.filter((e) => e.seq > after), view }),
  };
  for (const name of ["submit", "approve", "deny", "cancel", "take_over", "resume", "hide",
      "quit", "mute", "quiet", "wake_word", "select_model", "settings", "store_key",
      "remove_key", "check_hotkey", "pick_folder", "open_link", "save_apps", "memory_decide",
      "rewind", "ask_again", "talk", "layout", "chatgpt", "power", "job"]) {
    api[name] = record(name);
  }
  // Phase 6: the memory window's one request. A test sets window.__zoro.answer to a function
  // (action, params) -> answer; every request is recorded as ["memory", action, params].
  let answer = () => ({ ok: true, data: {} });
  api.memory = (action, params) => {
    calls.push(["memory", action, params]);
    return Promise.resolve(answer(action, params));
  };
  // Phase 7: the autonomy window's one request, recorded as ["autonomy", action, params].
  let autonomyAnswer = () => ({ ok: true, data: {} });
  api.autonomy = (action, params) => {
    calls.push(["autonomy", action, params]);
    return Promise.resolve(autonomyAnswer(action, params));
  };
  // Phase K: the knights window's one request, recorded as ["knights", action, params].
  let knightsAnswer = () => ({ ok: true, data: {} });
  api.knights = (action, params) => {
    calls.push(["knights", action, params]);
    return Promise.resolve(knightsAnswer(action, params));
  };
  window.pywebview = { api };
  window.__zoro = {
    calls,
    setView(next) { view = next; if (window.zoroWake) { window.zoroWake(); } },
    addEvent(kind, text) { seq += 1; events.push({ seq, time: "12:00:00", kind, text }); },
    setAnswer(fn) { answer = fn; },
    setAutonomyAnswer(fn) { autonomyAnswer = fn; },
    setKnightsAnswer(fn) { knightsAnswer = fn; },
  };
})();
"""

COMPANION = {
    "name": "Zoro",
    "look": "pebble",
    "palette": "zoro",
    "own_base": "#14110f",
    "own_accent": "#e2372b",
    "font": "zoro",
    "text_size": 100,
    "scene": "none",
    "motion": "normal",
    "dim": 55,
    "blur": 0,
    "person": "",
    "widget": "off",
    "style": "friendly",
    "language": "en",
    "theme": "light",
    "onboarded": True,
    "undo_history": 64,
    "sounds": False,
    "hotkey": "",
    "talk_hotkey": "",
}
MODELS = {
    "selected": "groq:openai/gpt-oss-120b",
    "choices": [
        {
            "id": "groq:openai/gpt-oss-120b",
            "label": "groq:openai/gpt-oss-120b",
            "status": "verified",
        },
        {
            "id": "anthropic:claude-sonnet-5-5",
            "label": "anthropic:claude-sonnet-5-5",
            "status": "untested",
        },
        {"id": "ollama:qwen3:4b", "label": "ollama:qwen3:4b", "status": "untested"},
    ],
}
VOICE = {
    "available": True,
    "mic": "off",
    "notice": None,
    "decoding": False,
    "muted": False,
    "speaking": False,
    "partial": "",
    "final": None,
    "wake": False,
    "wake_available": True,
    "level": 0.0,
    "speech": None,
}


def base_view(**changes):
    view = {
        "ready": True,
        "running": False,
        "goal": None,
        "approval": None,
        "take_over": "none",
        "take_over_text": None,
        "result": None,
        "voice": dict(VOICE),
        "pet": {"available": False, "on": False, "talking": False},
        "models": MODELS,
        "switching_model": False,
        "companion": dict(COMPANION),
        "restart_needed": [],
        "phase": "idle",
        "place": None,
        "signing_in": False,
        "task": None,
        "writing": "",
        "platform": "linux",
        "steps": [],
        "recent": [],
        "history": [],
        "keys": {"openai": True},
        "powers": [
            {"name": "web", "words": "read web pages and search", "on": True},
            {"name": "clipboard", "words": "use what you copied (asks each time)", "on": False},
        ],
        "hotkey_check": None,
        "toast": None,
        "grant": None,
        "grant_change": False,
        "memory": {"on": True, "problem": None, "decision": None},
        "autonomy": {"on": False, "problem": "Autonomy is off"},
        "apps_text": '{"apps": []}',
        "hotkeys": {"main": "zoro-shell --toggle", "talk": "zoro-shell --voice"},
    }
    view.update(changes)
    return view


def open_page(page):
    page.add_init_script(STUB)
    page.goto((UI / "index.html").resolve().as_uri())
    page.wait_for_function("window.ZoroMark && window.ZoroMarkdown && window.zoroWake")


def set_view(page, view):
    page.evaluate("v => window.__zoro.setView(v)", json.loads(json.dumps(view)))
    page.wait_for_timeout(60)


def calls(page):
    return page.evaluate("() => window.__zoro.calls")
