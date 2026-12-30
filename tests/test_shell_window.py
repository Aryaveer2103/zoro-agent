"""Phase 3 M5: the window bridge, the bundled UI and the real window (windows_gui)."""

import json
import os
import re
import subprocess
import sys
import types
import uuid
from pathlib import Path
from unittest import mock

import pytest

from zoro.shell import window as window_module
from zoro.shell.bridge import COMMAND_LIMIT, make_bridge
from zoro.shell.events import EventLog

UI = Path(window_module.__file__).with_name("ui")
# D80: font-src 'self' is the only addition, for the bundled OFL fonts.
# D230: the person's own picture or clip comes over the bridge and is shown from memory (blob:).
CSP = "default-src 'none'; script-src 'self'; style-src 'self'; "
CSP += "img-src 'self' data: blob:; media-src blob:; font-src 'self'"
CODE = [
    "index.html",
    "app.js",
    "app.css",
    "md.js",
    "mark.js",
    "memory.js",
    "autonomy.js",
    "knights.js",
    "jobs.js",
    "scene.js",
    "looks.js",
    "fonts.css",
    "palettes.css",
]
FONTS = ["figtree", "geist", "geistmono", "hanken", "newsreader"]
LICENCES = ["OFL-Figtree.txt", "OFL-Geist.txt", "OFL-HankenGrotesk.txt", "OFL-Newsreader.txt"]
BUNDLED = sorted(
    [*CODE, *(f"fonts/{name}.woff2" for name in FONTS), *(f"fonts/{name}" for name in LICENCES)]
)
NINE = ["approve", "cancel", "deny", "events", "hide", "quit", "resume", "submit", "take_over"]
# Phase 4 adds mute (D32), quiet (D31) and wake_word (D33); none reaches an approval or a
# control call.
THIRTEEN = sorted([*NINE, "mute", "quiet", "wake_word", "select_model"])
# Phase U (D75) adds seven; none approves, denies, resumes, takes over or quits.
PHASE_U = ["settings", "store_key", "remove_key", "check_hotkey", "pick_folder", "open_link"]
TWENTY = sorted([*THIRTEEN, *PHASE_U, "save_apps"])
# Phase 6 (D92) adds two: the memory window's validated request and its card answer. Neither
# approves, denies, resumes, takes over or quits.
TWENTY_TWO = sorted([*TWENTY, "memory", "memory_decide"])
# Phase 7 (D98) adds `autonomy`: one validated request function, like `memory`.
TWENTY_THREE = sorted([*TWENTY_TWO, "autonomy"])
# Phase K (D113) adds `knights`: one validated request function; it cannot answer a card.
TWENTY_FOUR = sorted([*TWENTY_THREE, "knights"])
# D151 and D155 add two: `ask_again` only takes a permission away, `rewind` only takes a
# finished task's own changes back. Neither can answer a card.
TWENTY_SIX = sorted([*TWENTY_FOUR, "ask_again", "rewind"])
# D165 adds four: the microphone button, the window size, signing in to ChatGPT in the browser, and
# the switches of the optional powers (D150).
# D173 adds one: it opens the vendor's own sign-in of a program from a fixed list.
THIRTY = sorted(
    [*TWENTY_SIX, "talk", "layout", "chatgpt", "power", "engine_sign_in", "engine_allow"]
)
# D185 adds `job`: it starts and stops jobs beside the window's task and cannot answer a card.
THIRTY = sorted([*THIRTY, "job"])
# D230 adds two for the look: `look` opens the system's file dialog or drops the background,
# `background` hands the chosen picture over in pieces. Neither touches a task.
THIRTY = sorted([*THIRTY, "look", "background"])


class Recorder:
    """Stands in for Shell.call and the core: records which core method would run."""

    def __init__(self):
        self.calls = []

    def call(self, function, *args):
        self.calls.append((function.__name__, *args))
        return True


class Core:
    def submit(self, command): ...
    def approve(self, call_id): ...
    def deny(self, call_id): ...
    def cancel(self): ...
    def take_over(self): ...
    def resume(self): ...
    def hide(self): ...
    def talk(self): ...
    def layout(self, small): ...
    def chatgpt(self, sign_in): ...
    def engine_sign_in(self, name): ...
    def engine_allow(self, name): ...
    def power(self, name, on): ...
    def job(self, action, value=None): ...
    def quit(self): ...
    def mute(self, on): ...
    def quiet(self): ...
    def wake_word(self, on): ...
    def select_model(self, choice): ...
    def settings(self, changes): ...
    def store_key(self, provider, key): ...
    def remove_key(self, provider): ...
    def check_hotkey(self, combo): ...
    def pick_folder(self, change=False): ...
    def open_link(self, url): ...
    def save_apps(self, text): ...
    async def memory_request(self, action, params): ...
    def memory_decide(self, decision_id, yes): ...


class ApiWindow:
    """What pywebview's Window keeps for call lookup: _js_api, and _functions set by expose()."""

    def __init__(self, js_api):
        self._js_api = js_api
        self._functions = {}

    def expose(self, *functions):
        for function in functions:
            self._functions[function.__name__] = function

    # D127 L2: what the Linux registration wraps (gtk_compat.attach); unused on Windows.
    def evaluate_js(self, script, callback=None): ...

    def run_js(self, script): ...


def stand_in_util():
    """D127 L2: the Linux registration wraps webview.util.load_js_files (gtk_compat.install)."""
    return types.SimpleNamespace(load_js_files=lambda window, platform: ("", ""))


def pywebview_lookup(window, name):
    """webview.util.js_bridge_call (6.2.1) resolves a call name exactly like this."""
    func = window._functions.get(name)
    if func:
        return func
    obj = window._js_api
    for part in name.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


class Api:
    """The page's view of the bridge: a name resolves the way pywebview resolves it."""

    def __init__(self, window):
        self.window = window

    def __getattr__(self, name):
        found = pywebview_lookup(self.window, name)
        if found is None:
            raise AttributeError(name)
        return found


def registered():
    """The shell's real registration (window.create_window) on a stand-in pywebview window."""
    recorder, log = Recorder(), EventLog()
    created = []

    def create_window(title, url, js_api=None, **options):
        created.append(ApiWindow(js_api))
        return created[0]

    # A stand-in module: pywebview is installed on Windows only, and these tests must run anywhere.
    fake = types.SimpleNamespace(create_window=create_window, util=stand_in_util())
    with mock.patch.dict(sys.modules, {"webview": fake, "webview.util": fake.util}):
        window = window_module.create_window("t", make_bridge(recorder.call, Core(), log))
    return window, recorder, log


def bridge():
    window, recorder, log = registered()
    return Api(window), recorder, log


def test_pywebview_lookup_is_still_the_one_these_tests_reproduce():
    import inspect

    util = pytest.importorskip("webview.util")  # The real package: Windows only.

    source = inspect.getsource(util.js_bridge_call)
    assert "window._functions.get(func_name) or get_nested_attribute(" in source
    assert "attr_str.split('.')" in source and "getattr(obj, attr, None)" in source


def test_twenty_three_plain_functions_are_exposed_and_no_js_api_is_given():
    window, _, _ = registered()
    assert window._js_api is None
    assert sorted(window._functions) == THIRTY
    for name, function in window._functions.items():
        assert isinstance(function, types.FunctionType)
        assert function.__name__ == name and function.__module__ == "zoro.shell.bridge"


@pytest.mark.parametrize(
    "name",
    [
        "submit.__globals__.update",
        "submit.__func__.__builtins__.clear",
        "events.__self__",
        "submit.__closure__",
        "submit.__code__",
        "_anything",
        "_core",
        "_core.quit",
        "_log",
        "__dict__",
        "submit2",
        "unknown",
        "",
        ".",
    ],
)
def test_dotted_dunder_and_unknown_names_resolve_to_nothing(name):
    window, recorder, log = registered()
    assert pywebview_lookup(window, name) is None
    assert recorder.calls == [] and log.read(0)["events"] == []


def test_what_a_dotted_name_can_still_reach_from_none_is_never_python_code():
    # js_api is None, and None has attributes of its own (__class__, __init__, ...), so a few
    # dunder names still resolve. Walk every attribute chain up to four names deep: all of it
    # must be interpreter-internal (C methods, types, constants), never a function with
    # __globals__, __code__ or __closure__, which is how the old bridge could be tampered with.
    window, _, _ = registered()
    assert pywebview_lookup(window, "__class__.__base__.__subclasses__") is not None
    seen, frontier, python_code = set(), [("", window._js_api)], []
    for _ in range(4):
        following = []
        for path, obj in frontier:
            for name in dir(obj):
                try:
                    child = getattr(obj, name)
                except Exception:
                    continue
                if child is None or id(child) in seen:
                    continue
                seen.add(id(child))
                full = f"{path}.{name}".lstrip(".")
                if isinstance(child, types.FunctionType | types.MethodType) or any(
                    hasattr(child, attribute) for attribute in ("__globals__", "__code__")
                ):
                    python_code.append(full)
                following.append((full, child))
        frontier = following
    assert len(seen) > 50  # The walk really covered NoneType, object and type.
    assert python_code == []


def test_valid_calls_reach_the_core_on_the_loop():
    api, recorder, _ = bridge()
    call_id = uuid.uuid4().hex
    assert api.submit("open the garden page") is True
    assert api.approve(call_id) is True and api.deny(call_id) is True
    for name in ("cancel", "take_over", "resume", "hide", "quit"):
        assert getattr(api, name)() is True
    assert api.mute(True) is True and api.mute(False) is True and api.quiet() is True
    assert api.wake_word(True) is True
    assert recorder.calls == [
        ("submit", "open the garden page"),
        ("approve", call_id),
        ("deny", call_id),
        ("cancel",),
        ("take_over",),
        ("resume",),
        ("hide",),
        ("quit",),
        ("mute", True),
        ("mute", False),
        ("quiet",),
        ("wake_word", True),
    ]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("submit", ()),
        ("submit", ("x" * (COMMAND_LIMIT + 1),)),
        ("submit", ("",)),
        ("submit", (3,)),
        ("submit", ("a", "b")),
        ("approve", ("ABCDEF" + "0" * 26,)),
        ("approve", ("0" * 31,)),
        ("approve", (None,)),
        ("deny", ("g" * 32,)),
        ("deny", ("0" * 32, "extra")),
        ("cancel", ("now",)),
        ("events", (-1,)),
        ("events", ("1",)),
        ("events", (True,)),
        ("quit", (1,)),
        ("mute", ()),
        ("mute", (1,)),
        ("mute", ("true",)),
        ("mute", (True, False)),
        ("quiet", ("now",)),
        ("wake_word", ()),
        ("wake_word", ("on",)),
        ("settings", ()),
        ("settings", ({},)),
        ("settings", ({"name": ["a"]},)),
        ("settings", ({"name": "x" * 81},)),
        ("settings", ("name=Mira",)),
        ("settings", ({str(i): 1 for i in range(13)},)),
        ("store_key", ("openai",)),
        ("store_key", ("openai", "short")),
        ("store_key", ("openai", "sk has spaces in it")),
        ("store_key", ("OpenAI!", "sk-1234567890")),
        ("store_key", ("openai", "x" * 2049)),
        ("remove_key", ()),
        ("remove_key", ("../x",)),
        ("check_hotkey", ("ctrl alt z",)),
        ("check_hotkey", (1,)),
        ("pick_folder", ("C:\\",)),
        ("pick_folder", (True, "C:\\")),
        ("open_link", ("javascript:alert(1)",)),
        ("open_link", ("file:///C:/x",)),
        ("open_link", ("https://user:pw@example.com",)),
        ("open_link", ("https://exa mple.com",)),
        ("save_apps", ("{not json",)),
        ("save_apps", ("x" * (64 * 1024 + 1),)),
    ],
)
def test_bad_arguments_are_rejected_recorded_and_never_reach_the_core(name, args):
    api, recorder, log = bridge()
    assert getattr(api, name)(*args) in (False, None)
    assert recorder.calls == []
    event = log.read(0)["events"][-1]
    assert event["kind"] == "rejected" and event["text"].startswith(name)


def test_command_of_exactly_2000_characters_is_accepted():
    api, recorder, _ = bridge()
    assert api.submit("x" * COMMAND_LIMIT) is True and len(recorder.calls) == 1


def test_events_returns_the_log_after_a_seq_and_the_view():
    api, _, log = bridge()
    log.add("submitted", "a")
    log.add("finished", "b")
    log.publish({"running": False})
    data = api.events(1)
    assert [e["text"] for e in data["events"]] == ["b"]
    assert data["view"] == {"running": False} and data["seq"] == 2
    json.dumps(data)  # pywebview serialises the return value


def test_the_html_has_the_csp_and_loads_only_bundled_files():
    html = (UI / "index.html").read_text(encoding="utf-8")
    metas = re.findall(r"<meta[^>]*Content-Security-Policy[^>]*>", html)
    assert len(metas) == 1 and f'content="{CSP}"' in metas[0]
    assert html.index("Content-Security-Policy") < html.index("<script")
    scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S)
    assert scripts and all(body.strip() == "" for _, body in scripts)
    sources = re.findall(r'(?:src|href)="([^"]+)"', html)
    assert sources and all(re.fullmatch(r"[a-z]+\.(js|css)", source) for source in sources)
    for name in sources:
        assert (UI / name).is_file()


@pytest.mark.parametrize("name", CODE)
def test_ui_files_have_no_remote_url_inline_code_or_html_insertion(name):
    text = (UI / name).read_text(encoding="utf-8")
    # The SVG namespace is an identifier, never fetched; md.js only matches link patterns.
    text = text.replace('"http://www.w3.org/2000/svg"', '"svg-namespace"')
    assert not re.search(r"https?:", text.replace(r"https?:\/\/", "")), name
    assert not re.search(r"//[a-z0-9.-]+\.[a-z]{2,}", text, re.I)
    for banned in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
        "setInterval",
        "javascript:",
        "srcdoc",
        "import(",
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "localStorage",
    ):
        assert banned not in text, banned
    assert not re.search(r"setTimeout\(\s*['\"`]", text)
    if name == "index.html":
        assert not re.search(r"\son[a-z]+\s*=", text, re.I)  # inline handlers
        assert " style=" not in text


def test_only_the_listed_ui_files_are_bundled():
    found = sorted(p.relative_to(UI).as_posix() for p in UI.rglob("*") if p.is_file())
    assert found == BUNDLED


def test_fonts_are_local_woff2_with_their_licences():
    css = "".join((UI / name).read_text(encoding="utf-8") for name in CODE if "css" in name)
    found = re.findall(r'url\("([^"]+)"\)', css)
    assert sorted(found) == [f"fonts/{name}.woff2" for name in FONTS]
    for name in FONTS:
        data = (UI / "fonts" / f"{name}.woff2").read_bytes()
        assert data[:4] == b"wOF2" and len(data) < 80_000
    for name in LICENCES:
        assert "SIL Open Font License" in (UI / "fonts" / name).read_text(encoding="utf-8")


def test_python_runs_only_the_constant_wake_expression():
    source = Path(window_module.__file__).read_text(encoding="utf-8")
    calls = re.findall(r"evaluate_js\(([^)]*)\)", source)
    assert calls == ["WAKE"]
    assert window_module.WAKE == "window.zoroWake()"
    assert "evaluate_js" not in Path(window_module.__file__).with_name("core.py").read_text(
        encoding="utf-8"
    )


def test_window_settings_are_fixed():
    # D127 L2: Edge WebView2 on Windows (unchanged), GTK on Linux.
    gui = "gtk" if sys.platform.startswith("linux") else "edgechromium"
    assert window_module.START_OPTIONS == {
        "gui": gui,
        "debug": False,
        "private_mode": True,
        "http_server": False,
    }
    assert window_module.index_url().startswith("file:///")
    assert window_module.index_url().endswith("/ui/index.html")


class FakeWindow:
    class Events:
        class Loaded:
            def is_set(self):
                return True

            def wait(self, timeout):
                return True

        def __init__(self):
            self.loaded = self.Loaded()

    def __init__(self):
        self.events = self.Events()
        self.calls = []

    def show(self):
        self.calls.append("show")

    def hide(self):
        self.calls.append("hide")

    def evaluate_js(self, script):
        self.calls.append(script)

    def destroy(self):
        self.calls.append("destroy")


class Poster:
    def __init__(self, driver):
        self.driver, self.posted = driver, []

    def post(self, command):
        self.posted.append(command)
        return True

    def run_posted(self):
        posted, self.posted = self.posted, []
        for command in posted:
            self.driver.run(command)


def driver():
    ui = window_module.WindowDriver()
    window = FakeWindow()
    poster = Poster(ui)
    ui.attach(window, poster)
    return ui, window, poster


def test_driver_posts_instead_of_calling_the_window_and_wakes_only_when_visible():
    ui, window, poster = driver()
    ui.wake()
    assert poster.posted == [] and window.calls == []  # hidden: no work
    ui.show()
    assert window.calls == []  # nothing ran on the caller's thread
    poster.run_posted()
    assert window.calls == ["show", "window.zoroWake()"]
    ui.wake()
    ui.wake()  # coalesced
    poster.run_posted()
    assert window.calls[-1] == "window.zoroWake()" and window.calls.count("window.zoroWake()") == 2
    ui.toggle()
    assert window.calls[-1] == "hide"
    ui.wake()
    assert poster.posted == []


def test_closing_the_window_hides_it_until_shutdown():
    ui, window, poster = driver()
    assert ui.on_closing() is False
    poster.run_posted()
    assert window.calls == ["hide"]
    ui.close()
    assert window.calls[-1] == "destroy" and ui.on_closing() is True


def test_hotkey_toggle_records_show_latency():
    ui, window, _ = driver()
    ui.toggle()
    ui.toggle()
    assert window.calls == ["show", "window.zoroWake()", "hide"]
    assert len(ui.show_ms) == 1 and ui.show_ms[0] >= 0


def test_wakes_are_dropped_as_soon_as_shutdown_starts():
    ui, window, poster = driver()
    ui.toggle()
    ui.wake()  # Already queued before shutdown.
    ui.begin_shutdown()
    ui.wake()
    poster.run_posted()
    assert poster.posted == [] and window.calls == ["show", window_module.WAKE]
    assert ui.on_closing() is True
    ui.close()
    assert window.calls[-1] == "destroy"


def test_wake_racing_window_disposal_is_quiet(monkeypatch):
    ui, window, _ = driver()

    def disposed(script):
        ui.begin_shutdown()
        raise RuntimeError("window disposed during evaluate_js")

    monkeypatch.setattr(window, "evaluate_js", disposed)
    ui.toggle()


def test_unexpected_wake_error_is_still_reported(monkeypatch):
    ui, window, _ = driver()

    def broken(script):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(window, "evaluate_js", broken)
    with pytest.raises(RuntimeError, match="unexpected"):
        ui.toggle()


GUI = pytest.mark.windows_gui


@GUI
@pytest.mark.skipif(os.name != "nt", reason="Edge WebView2 window")
def test_real_window_loads_the_ui_and_shows_page_html_as_text():
    probe = Path(__file__).with_name("gui_probe.py")
    result = subprocess.run(
        [sys.executable, str(probe)], capture_output=True, text=True, timeout=120
    )
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-2000:])
    report = json.loads(result.stdout.strip().splitlines()[-1])
    assert report["api_names"] == ",".join(THIRTY), report
    assert report["bridge_ready"] is True
    assert report["model_labels"] == ["ollama:test (untested)", "ollama:other (verified)"]
    assert report["model_calls"] == [["select_model", "ollama:other"]]
    assert report["model_disabled_running"] is True
    assert report["wake"] is not None
    assert report["script_nodes"] == 0 and report["img_nodes"] == 0
    assert "<script>" in report["last_event_text"]
    assert "<img" in report["last_event_text"]
    assert report["csp_violations"] == []
    assert report["card_focus"] == "deny"
    # Enter, Ctrl+Enter, Esc and a keyboard "click" on Approve, sent as the card appears.
    assert report["early_calls"] == [] and report["early_keys_ms"] < 600
    assert report["late_enter_and_key_click"] == []  # Plain Enter never approves.
    assert report["ctrl_enter_late"] == ["approve"]
    assert report["esc_on_card"] == ["deny"]
    assert report["visible_after_hotkey"] is True and report["hidden_after_close"] is True


@GUI
@pytest.mark.skipif(os.name != "nt", reason="real zoro-shell process")
def test_real_shell_refuses_a_second_start_and_ctrl_break_releases_everything(tmp_path):
    import signal
    import threading

    psutil = pytest.importorskip("psutil")
    from zoro.shell import app
    from zoro.shell.hotkey import HotkeyThread
    from zoro.shell.instance import SingleInstance

    probe = SingleInstance(app.MUTEX_NAME)
    if not probe.acquire():
        pytest.skip("a zoro-shell is already running")
    probe.release()
    secret = "sk-ZORO-SECRET-" + uuid.uuid4().hex
    env = {
        **os.environ,
        "ZORO_MODEL": "m",
        "ZORO_API_KEY": secret,
        "ZORO_BASE_URL": "http://127.0.0.1:9/v1",
    }
    command = [
        sys.executable,
        "-c",
        "from zoro.shell.app import main; main()",
        "--hotkey",
        "ctrl+alt+shift+f23",
        "--artifacts",
        str(tmp_path),
    ]
    shell = subprocess.Popen(
        command,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    output = []
    readers = [
        threading.Thread(target=lambda s=s: output.extend(s), daemon=True)
        for s in (shell.stdout, shell.stderr)
    ]
    for reader in readers:
        reader.start()
    try:
        process = psutil.Process(shell.pid)
        for _ in range(600):
            names = [c.name().casefold() for c in process.children(recursive=True)]
            if any("chrome" in n for n in names) and any("msedgewebview2" in n for n in names):
                break
            threading.Event().wait(0.1)
        children = process.children(recursive=True)
        assert any("chrome" in c.name().casefold() for c in children)
        second = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        assert second.returncode == 1
        assert second.stderr.strip() == "Zoro shell is already running (Ctrl+Alt+Shift+F23)"
        os.kill(shell.pid, signal.CTRL_BREAK_EVENT)
        assert shell.wait(60) == 130, "".join(output)[-3000:]  # As the CLI after Ctrl+C.
    finally:
        if shell.poll() is None:
            shell.kill()
    for reader in readers:
        reader.join(5)
    gone, alive = psutil.wait_procs(children, timeout=10)
    assert alive == []
    text = "".join(output)
    assert "Zoro shell started; press Ctrl+Alt+Shift+F23" in text
    assert secret not in text and "ZORO-SECRET" not in text
    assert "Task was destroyed" not in text and "Zoro shell stopped (Ctrl+C" in text
    again = HotkeyThread("ctrl+alt+shift+f23", on_hotkey=lambda: None)
    again.start()  # Released by the exited shell.
    again.stop()


def test_phase_u_calls_reach_the_core_and_a_key_is_never_logged():
    api, recorder, log = bridge()
    key = "sk-test-0123456789abcdef"
    assert api.settings({"name": "Mira", "onboarded": True}) is True
    assert api.store_key("openai", key) is True
    assert api.remove_key("openai") is True
    assert api.check_hotkey("ctrl+alt+z") is True
    assert api.pick_folder() is True
    assert api.open_link("https://example.com/a?b=1") is True
    assert api.save_apps('{"apps": []}') is True
    assert [c[0] for c in recorder.calls] == [
        "settings",
        "store_key",
        "remove_key",
        "check_hotkey",
        "pick_folder",
        "open_link",
        "save_apps",
    ]
    assert api.store_key("openai", key + " ") in (False, None)
    assert key not in json.dumps(log.read(0))
