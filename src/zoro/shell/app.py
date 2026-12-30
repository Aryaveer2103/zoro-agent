"""`zoro-shell`: one per-user process with a global hotkey, a command bar and an activity view.

Threads (D16): the main thread runs the pywebview GUI loop, one worker thread runs the asyncio
loop that owns the session and every await, and one hotkey thread runs the Win32 message loop.
"""

import argparse
import asyncio
import concurrent.futures
import ctypes
import logging
import os
import stat
import sys
import threading
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from functools import partial
from pathlib import Path
from typing import Any, Protocol, cast

from pydantic import ValidationError

from zoro import platform, powers
from zoro.agent.runtime import RuntimeConfig
from zoro.autonomy.config import data_dir as autonomy_data_dir
from zoro.autonomy.service import AutonomyService
from zoro.cli import add_run_options
from zoro.contracts import exception_chain
from zoro.intelligence.generative.preflight import startup_check
from zoro.intelligence.generative.registry import ModelChoice
from zoro.intelligence.generative.vision import picture_goes_to, sees_images
from zoro.memory.service import default_path as default_memory_path
from zoro.notify import Notice, notify
from zoro.persona.settings import Companion
from zoro.platform import Feature, System, local_data
from zoro.product import DATA_FOLDER, NAME, VERSION
from zoro.session import Session, open_session
from zoro.shell import hyprland_keys
from zoro.shell.bridge import make_bridge
from zoro.shell.commands import CommandThread
from zoro.shell.core import ShellCore
from zoro.shell.events import EventLog, LogHandler
from zoro.shell.hotkey import HotkeyTaken, HotkeyThread, label, parse
from zoro.shell.instance import SingleInstance
from zoro.shell.pet_panel import PetProcess, possible
from zoro.shell.start import load_companion, start_hub
from zoro.shell.window import START_OPTIONS, WindowDriver, create_window
from zoro.telemetry import configure_logging
from zoro.tools.browser.on_demand import OnDemandBrowser
from zoro.tools.browser.trust import DestinationTrust
from zoro.voice import loader
from zoro.voice import settings as voice_settings
from zoro.voice.audio import Microphone, Speaker
from zoro.voice.controller import VoiceController
from zoro.voice.models import ModelRefused, model_root

MUTEX_NAME = "Local\\ZoroShell"
DEFAULT_HOTKEY = "ctrl+alt+space"
DEFAULT_TALK_HOTKEY = "ctrl+alt+v"
DEFAULT_TIMEOUT_S = 300  # D34: rate-limit waits count against the run deadline (F-deadline).

_ASK_S = 10.0  # Upper bound a window request waits for the loop (D92).
_SHUTDOWN_S = 30.0  # Upper bound for cancelling a task and closing the browser.
_LEFT_S = 5.0  # Upper bound for tasks left behind by a broken browser connection.


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="zoro-shell",
        description="Zoro's window. Start it once; the options below control the running one",
    )
    add_run_options(parser, headed=False, timeout=DEFAULT_TIMEOUT_S)
    parser.add_argument(
        "--hotkey",
        default=DEFAULT_HOTKEY,
        help="Global hotkey, for example ctrl+alt+space (default)",
    )
    parser.add_argument(
        "--talk-hotkey",
        default=DEFAULT_TALK_HOTKEY,
        help="Hold to speak a command (default: ctrl+alt+v)",
    )
    parser.add_argument(
        "--no-keys", action="store_true", help="Hyprland: do not set Zoro's keys while it runs"
    )
    parser.add_argument("--no-voice", action="store_true", help="No microphone and no speech")
    parser.add_argument("--no-speech", action="store_true", help="Zoro does not speak replies")
    parser.add_argument("--wake", action="store_true", help="Turn the wake word on at start")
    parser.add_argument(
        "--desktop-config",
        type=Path,
        help="Desktop app allowlist (JSON); enables desktop control. Off without it.",
    )
    parser.add_argument(
        "--routing-config",
        type=Path,
        help="Routing file (JSON): use a cheaper model for simple tasks. Experimental, off",
    )
    if platform.current() is System.LINUX:  # D127 L2: Wayland has no global hotkey.
        control = parser.add_mutually_exclusive_group()
        control.add_argument(
            "--toggle", action="store_true", help="Show or hide the running Zoro window, then exit"
        )
        control.add_argument(
            "--quick", action="store_true", help="Show or hide the small quick bar, then exit"
        )
        control.add_argument(
            "--voice", action="store_true", help="Start or stop push-to-talk, then exit"
        )
        control.add_argument(
            "--stop", action="store_true", help="Stop the running task now, then exit"
        )
    args = parser.parse_args(argv)
    args.workspace_root = args.workspace_root or args.workspace_write_root  # Change means read too.
    given = sys.argv[1:] if argv is None else argv
    # Settings may choose hotkeys only when the command line did not (U.2).
    args.hotkey_given = any(a == "--hotkey" or a.startswith("--hotkey=") for a in given)
    args.talk_given = any(a == "--talk-hotkey" or a.startswith("--talk-hotkey=") for a in given)
    if args.desktop_config is not None:
        from zoro.desktop.apps import AllowList, ConfigError

        try:
            AllowList.load(args.desktop_config)
        except ConfigError as exc:
            parser.error(f"--desktop-config: {exc}")
    # U.2 (D78): the shell may start with no model; it then waits for the person to choose
    # one in the window (the last choice is remembered). No model is ever silently chosen.
    try:
        RuntimeConfig(max_iterations=args.max_iterations, timeout_seconds=args.timeout)
        DestinationTrust(tuple(args.trust_destination))
    except ValidationError:
        parser.error("Iterations must be 1..100 and timeout finite and positive")
    except ValueError:
        parser.error("--trust-destination requires an exact HTTP(S) origin with an explicit port")
    try:
        if args.model.strip():
            ModelChoice.parse(args.model, base_url=args.base_url)
    except ValueError as exc:
        parser.error(f"--model: {exc}")
    try:
        parse(args.hotkey)
    except ValueError as exc:
        parser.error(f"--hotkey: {exc}")
    try:
        if parse(args.talk_hotkey) == parse(args.hotkey):
            raise ValueError("must differ from --hotkey")
    except ValueError as exc:
        parser.error(f"--talk-hotkey: {exc}")
    if args.no_voice and args.wake:
        parser.error("--wake needs voice; remove --no-voice")
    args.routing = None
    if args.routing_config is not None:
        from zoro.routing.settings import load as load_routing

        try:
            if not args.routing_config.is_file():
                raise ValueError("file not found")
            args.routing = load_routing(args.routing_config)
        except ValueError as exc:
            parser.error(f"--routing-config: {exc}")
    return args


def single_instance(hotkey: str) -> Any:
    if platform.current() is System.LINUX:  # D127 L2: a private Unix socket, not a mutex.
        from zoro.shell.unix_instance import InstanceRefused, UnixSingleInstance

        unix = UnixSingleInstance()
        try:
            acquired = unix.acquire()
            if not acquired:
                from zoro.shell.second_start import open_again

                if not open_again(
                    unix,
                    tell=lambda text: print(text, file=sys.stderr),
                    busy=lambda: _say_unseen(Notice.UPDATE_WAITS),
                ):
                    raise SystemExit(0)
        except InstanceRefused as exc:
            print(str(exc), file=sys.stderr)
            raise SystemExit(1) from None
        return unix
    instance = SingleInstance(MUTEX_NAME)
    if not instance.acquire():
        instance.show_other()
        print(f"Zoro shell is already running ({label(hotkey)})", file=sys.stderr)
        raise SystemExit(1)
    return instance


def start_hotkey(
    combo: str,
    *,
    on_hotkey: Callable[[], None],
    on_command: Callable[[int], None],
    voice: VoiceController | None = None,
    talk: str | None = None,
    exit_if_taken: bool = True,
) -> HotkeyThread:
    """Register before the browser opens; a taken combination ends the process (D17, D30)."""
    hotkey = HotkeyThread(
        combo,
        on_hotkey=on_hotkey,
        on_command=on_command,
        talk=talk if voice is not None else None,
        on_talk_press=voice.press if voice is not None else None,
        on_talk_release=voice.release if voice is not None else None,
    )
    try:
        hotkey.start()
    except HotkeyTaken as exc:
        if not exit_if_taken:
            raise
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    return hotkey


def apps_path(args: argparse.Namespace) -> Path | None:
    """--desktop-config, else %LOCALAPPDATA%/Zoro/desktop.json (written only by Settings, D79)."""
    if args.desktop_config is not None:
        return Path(args.desktop_config)
    local = local_data()  # D127: LOCALAPPDATA on Windows; XDG data dir on Linux
    return Path(local) / DATA_FOLDER / "desktop.json" if local else None


def _hotkeys(args: argparse.Namespace, companion: Companion) -> tuple[str, str]:
    hotkey = args.hotkey if args.hotkey_given or not companion.hotkey else companion.hotkey
    talk = (
        args.talk_hotkey if args.talk_given or not companion.talk_hotkey else companion.talk_hotkey
    )
    if parse(talk) == parse(hotkey):
        return args.hotkey, args.talk_hotkey
    return hotkey, talk


class Closable(Protocol):
    def close(self) -> None: ...


class Shell:
    """The worker thread with its asyncio loop, and the shutdown order (D15, D16).

    Quit: the core cancels any task, the session closes the browser and client, the worker
    closes the window (ending the GUI loop), then close() stops the hotkey thread."""

    def __init__(
        self,
        core: ShellCore,
        opener: Callable[[], AbstractAsyncContextManager[Session]],
        ui: Closable,
        hotkey: HotkeyThread,
        voice: Closable | None = None,
    ):
        self.core = core
        self._opener = opener
        self._ui = ui
        self._hotkey = hotkey
        self._voice = voice
        self._loop: asyncio.AbstractEventLoop | None = None
        self._worker = threading.Thread(target=self._work, name="zoro-loop", daemon=True)
        self.error: BaseException | None = None
        self.console_stop = False  # Ctrl+C, Ctrl+Break or console close.

    @property
    def worker_alive(self) -> bool:
        return self._worker.is_alive()

    def start_worker(self) -> None:
        self._worker.start()

    def call(self, function: Callable[..., Any], *args: Any) -> bool:
        """Run function(*args) on the loop thread soon; False once the loop is gone."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(function, *args)
        except RuntimeError:
            return False
        return True

    def ask(self, function: Callable[..., Any], *args: Any) -> Any:
        """Run the coroutine function on the loop and wait for its answer, for the window's
        memory requests (D92). Runs on a bridge thread, never the loop. None once the loop is
        gone; a plain error dict when the work is too slow or fails."""
        loop = self._loop
        if loop is None or loop.is_closed():
            return None
        coroutine = function(*args)
        try:
            future = asyncio.run_coroutine_threadsafe(coroutine, loop)
        except RuntimeError:
            coroutine.close()
            return None
        try:
            return future.result(timeout=_ASK_S)
        except concurrent.futures.TimeoutError:
            future.cancel()
            return {"ok": False, "error": "That took too long; try again"}
        except concurrent.futures.CancelledError:
            return None
        except Exception:
            return {"ok": False, "error": "Zoro could not do that"}

    def join(self, timeout: float) -> None:
        if self._worker.ident is not None:
            self._worker.join(timeout)

    def close(self, timeout: float = _SHUTDOWN_S) -> None:
        self.call(self.core.quit)
        self.join(timeout)
        self._hotkey.stop()  # No press or release arrives after this.
        if self._voice is not None:
            self._voice.close()  # Microphone, speaker and voice threads.

    def _work(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        self._install_exception_handler(loop)
        try:
            loop.run_until_complete(self.core.serve(self._opener))
        except BaseException as exc:  # Reported by main(); the window must still close.
            self.error = exc
        finally:
            try:
                # Tasks left behind when the browser connection broke: cancel, wait boundedly.
                left = asyncio.all_tasks(loop)
                for task in left:
                    task.cancel()
                if left:
                    _, stuck = loop.run_until_complete(asyncio.wait(left, timeout=_LEFT_S))
                    for task in stuck:
                        print(f"Shutdown left {task.get_coro()!r:.120}", file=sys.stderr)
                loop.run_until_complete(loop.shutdown_asyncgens())
            finally:
                loop.close()
                self._ui.close()

    def _install_exception_handler(self, loop: asyncio.AbstractEventLoop) -> None:
        previous = loop.get_exception_handler()

        def handle(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
            transport = context.get("transport")
            if transport is None:
                # Callback failures (e.g. Proactor _call_connection_lost) carry a Handle.
                callback = getattr(context.get("handle"), "_callback", None)
                transport = getattr(callback, "__self__", None)
            if (
                self.core.shutting_down
                and isinstance(context.get("exception"), ConnectionResetError)
                and isinstance(transport, asyncio.BaseTransport)
                and transport.get_extra_info("pipe") is not None
            ):
                return
            if previous is not None:
                previous(loop, context)
            else:
                loop.default_exception_handler(context)

        loop.set_exception_handler(handle)


_CONSOLE_EVENTS = {0, 1, 2, 5, 6}  # Ctrl+C, Ctrl+Break, close, logoff, shutdown.
_console_handler: Any = None  # Kept referenced for the life of the process.


def _on_console_close(shell: Shell) -> None:
    """Ctrl+C or closing the console runs the same shutdown as Quit."""
    global _console_handler
    handler_type = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

    def handle(kind: int) -> int:
        if kind not in _CONSOLE_EVENTS:
            return 0
        # The console also stops Playwright's driver (it shares this console), which closes
        # the browser itself; the shell then finishes the same shutdown as Quit.
        shell.console_stop = True
        shell.call(shell.core.quit)
        shell.join(_SHUTDOWN_S)  # Windows ends the process when this returns on close.
        return 1

    _console_handler = handler_type(handle)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(_console_handler, True)


def _unseen() -> bool:
    """Started from a menu or a key: nobody reads what is printed. A pipe has a reader."""
    try:
        return not (os.isatty(2) or stat.S_ISFIFO(os.fstat(2).st_mode))
    except OSError:
        return True


def _say_unseen(notice: Notice) -> None:
    if _unseen():
        asyncio.run(notify(notice))


def main() -> None:
    args = parse_args()
    platform.exit_unless_available(Feature.SHELL)  # D127
    for word in ("toggle", "quick", "voice", "stop"):
        if getattr(args, word, False):
            raise SystemExit(_control(word))
    try:
        _start(args)
    except SystemExit as exc:
        if exc.code not in (0, None, 130):
            _say_unseen(Notice.NOT_STARTED)
        raise
    except Exception:
        _say_unseen(Notice.NOT_STARTED)
        raise


def _start(args: argparse.Namespace) -> None:
    _require_window_toolkit()
    if args.model.strip():
        startup_check(args.model, args.base_url)
    instance = single_instance(args.hotkey)
    args.instance = instance
    try:
        try:
            code = _run(args)
        except ValueError as exc:
            from zoro.storage import FormatRefused

            if not isinstance(exc, FormatRefused | powers.PowersError):
                raise
            print(str(exc), file=sys.stderr)
            code = 2
    finally:
        instance.release()
    finish_process(code)
    raise SystemExit(code)


def _require_window_toolkit() -> None:
    """On Linux the window needs the system's GTK and WebKitGTK; say so instead of a traceback."""
    if platform.current() is not System.LINUX:
        return
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
    except (ImportError, ValueError):
        print(
            "The window needs GTK 3 and WebKitGTK 4.1, which are missing here. Run install.sh "
            "again: it prints the command that installs them. The terminal command `zoro` works "
            "without them.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


def finish_process(code: int, *, exit_process: Callable[[int], Any] = os._exit) -> None:
    """F-L2-2: end the process now when a foreign non-daemon thread would keep it alive.

    pywebview answers each bridge call on a non-daemon thread whose reply waits for the GUI
    loop. If the loop ended first (the worker died in the first second), that thread waits
    forever and `SystemExit` would hang in thread shutdown with the WebKit helpers still
    running. By now the shell, the session, the voice engines and the singleton are closed, so
    only those threads remain. Windows keeps its existing exit path."""
    if not platform.available(Feature.HOTKEY) and any(
        thread.is_alive() and not thread.daemon and thread is not threading.main_thread()
        for thread in threading.enumerate()
    ):
        sys.stdout.flush()
        sys.stderr.flush()
        exit_process(code)


def _control(word: str) -> int:
    """`zoro-shell --toggle`, `--quick`, `--voice` or `--stop` (D127, D159): one word, then exit."""
    from zoro.shell.unix_instance import send

    reply = send(word)
    if reply == "ok":
        return 0
    if reply is None:
        print("Zoro is not running; start it with zoro-shell", file=sys.stderr)
    else:
        print(f"Zoro refused {word} ({reply})", file=sys.stderr)
    return 1


def _linux_controls(
    args: argparse.Namespace,
    ui: WindowDriver,
    voice: VoiceController | None,
    stop: Callable[[], Any],
    replace: Callable[[], str] = lambda: "busy",
) -> CommandThread:
    """D127 L2: the window-command thread plus the control socket's words."""
    commands = CommandThread(on_command=ui.run)
    commands.start()

    def show() -> str:
        shown = threading.Event()

        def bring() -> None:
            ui.bring()
            shown.set()

        commands.call(bring)
        # A window that is still loading comes by itself; one that hangs is reported.
        return "ok" if shown.wait(2.0) or not ui.loaded else "stuck"

    args.instance.serve(
        {
            "version": lambda: VERSION,
            "show": show,
            "replace": replace,
            "toggle": lambda: commands.call(ui.toggle),
            "quick": lambda: commands.call(ui.quick),
            "voice": lambda: commands.call(voice.talk) if voice is not None else True,
            "stop": stop,  # Straight to the task's loop: it must work while the window is busy.
        }
    )
    return commands


def _linux_keys(
    args: argparse.Namespace, companion: Companion, voice: bool
) -> tuple[hyprland_keys.HyprlandKeys | None, dict[str, str]]:
    """D226: on Hyprland the shell sets its own keys while it runs."""
    if args.no_keys:
        return None, {}
    main = args.hotkey if args.hotkey_given else companion.hotkey or hyprland_keys.TOGGLE
    wanted = {"toggle": main, "quick": hyprland_keys.QUICK, "stop": hyprland_keys.STOP}
    if voice:
        talk = args.talk_hotkey if args.talk_given else companion.talk_hotkey
        wanted["voice"] = talk or hyprland_keys.TALK
    return hyprland_keys.start(wanted)


def _on_signals(shell: "Shell") -> None:
    """D127 L2: Ctrl+C, SIGTERM or a closed terminal run the same shutdown as Quit."""
    import signal

    def handle(number: int, frame: Any) -> None:
        shell.console_stop = True
        if not shell.call(shell.core.quit):
            # The loop is already gone: nothing to shut down gracefully, so the signal's
            # default action ends the process.
            signal.signal(number, signal.SIG_DFL)
            os.kill(os.getpid(), number)

    names = ("SIGINT", "SIGTERM", "SIGHUP")  # SIGHUP: the terminal closed (POSIX only).
    for number in (getattr(signal, name) for name in names if hasattr(signal, name)):
        signal.signal(number, handle)


def _run(args: argparse.Namespace) -> int:
    import webview  # noqa: F401 - Lazy (D18): only the shell needs the GUI toolkit.

    configure_logging()
    companion, settings_file = load_companion()
    if args.desktop_config is None:
        default_apps = apps_path(args)
        if default_apps is not None and default_apps.is_file():
            from zoro.desktop.apps import AllowList, ConfigError

            try:
                AllowList.load(default_apps)
                args.desktop_config = default_apps
            except ConfigError as exc:
                print(f"Desktop app list ignored: {exc}", file=sys.stderr)
    ui = WindowDriver()
    log = EventLog(on_append=ui.wake)
    calls: list[Shell] = []  # The shell, once built; voice threads reach the loop through it.
    voice = None if args.no_voice else _voice(args, log, ui, calls)
    core = ShellCore(log, ui, voice=voice, companion=companion, settings_path=settings_file)
    core.folder_picker = ui.pick_folder
    core.memory.saver = ui.save_file
    core.looks.saver = ui.save_file
    core.looks.opener = ui.open_file
    if possible():
        core.pet.start, core.pet.window_hidden = PetProcess, lambda: ui.hidden
        core.pet.place_file = settings_file.with_name("widget.json") if settings_file else None
        if voice is not None:
            voice.elsewhere = core.pet.takes_talk
    core.apps_path = apps_path(args)
    if core.apps_path is not None and core.apps_path.is_file():
        import json

        from zoro.storage import read_document

        core.apps_text = json.dumps(read_document(core.apps_path, 65536), indent=2)
    logging.getLogger("zoro").addHandler(LogHandler(log, core.describe))
    combo, talk_combo = _hotkeys(args, companion)
    if not platform.available(Feature.HOTKEY):
        return _run_with(args, ui, log, voice, core, calls, companion, None, "", "")
    try:
        hotkey = start_hotkey(
            combo,
            on_hotkey=ui.toggle,
            on_command=ui.run,
            voice=voice,
            talk=talk_combo,
            exit_if_taken=(combo, talk_combo) == (args.hotkey, args.talk_hotkey),
        )
    except HotkeyTaken as exc:
        # One visible fallback from the settings' choice to the command-line defaults.
        print(f"{exc}; using {label(args.hotkey)} instead", file=sys.stderr)
        combo, talk_combo = args.hotkey, args.talk_hotkey
        hotkey = start_hotkey(
            combo, on_hotkey=ui.toggle, on_command=ui.run, voice=voice, talk=talk_combo
        )
    return _run_with(args, ui, log, voice, core, calls, companion, hotkey, combo, talk_combo)


def _run_with(
    args: argparse.Namespace,
    ui: WindowDriver,
    log: EventLog,
    voice: VoiceController | None,
    core: ShellCore,
    calls: list["Shell"],
    companion: Companion,
    hotkey: HotkeyThread | None,
    combo: str,
    talk_combo: str,
) -> int:
    """The rest of _run (D127: split so Linux, without a hotkey, shares it unchanged)."""
    import webview

    def stop_now() -> None:
        for shell in calls:
            shell.call(core.stop_now)

    def replace() -> str:
        """A newer Zoro was opened: quit, unless a task runs. Decided on the task's own loop."""
        answer: list[str] = []
        decided = threading.Event()

        def decide() -> None:
            answer.append("busy" if core.busy else "ok")
            decided.set()
            if not core.busy:
                core.quit()

        asked = any(shell.call(decide) for shell in calls)
        return answer[0] if asked and decided.wait(2.0) else "stuck"

    keys: hyprland_keys.HyprlandKeys | None = None
    if hotkey is None:
        hotkey = cast(HotkeyThread, _linux_controls(args, ui, voice, stop_now, replace))
        keys, labels = _linux_keys(args, companion, voice is not None)
        core.hotkeys = {
            "main": "zoro-shell --toggle",
            "talk": "zoro-shell --voice" if voice is not None else "",
            **{f"{word}_key": shown for word, shown in labels.items()},
        }
        if voice is not None:
            voice.talk_key = labels.get("voice", "")
    else:
        core.hotkeys = {
            "main": label(combo),
            "talk": label(talk_combo) if voice is not None else "",
        }
    if args.undo_history == 64 and companion.undo_history != 64:
        args.undo_history = companion.undo_history
    config = RuntimeConfig(max_iterations=args.max_iterations, timeout_seconds=args.timeout)

    async def provider_factory(client: Any) -> Any:
        from zoro.intelligence.generative.hub import ModelHub

        hub = ModelHub(client, action_format=args.action_format, rate_limit_wait_s=30)
        chosen = args.model.strip() or companion.model
        choice = None
        if chosen:
            try:
                choice = ModelChoice.parse(chosen, base_url=args.base_url if args.model else None)
            except ValueError:
                choice = None  # A remembered choice that no longer parses: choose again.
        problem = await start_hub(hub, choice)
        core.set_model_hub(hub)
        if problem is not None:
            core.tell(problem)
        return hub

    try:
        memory_path = default_memory_path()
    except ValueError as exc:
        print(f"Memory is off: {exc}", file=sys.stderr)
        memory_path = None
    try:
        autonomy_path = autonomy_data_dir()
    except ValueError as exc:
        print(f"Autonomy is off: {exc}", file=sys.stderr)
        autonomy_path = None

    async def open_autonomy() -> AutonomyService | None:
        # D98: the saved settings, the write check and the journal live here. The check asks the
        # model the person chose, through the same hub, with a request that holds no page text.
        if autonomy_path is None:
            return None
        return await AutonomyService.open(autonomy_path, lambda: _checker_model(core))

    async def set_pause_key(combo: str | None) -> bool:
        # D102: the observation pause key exists on the hotkey thread only while watching is on.
        if combo is None:
            return await asyncio.to_thread(hotkey.set_pause, None)

        def pressed() -> None:
            shell.call(core.observe_pause_key)

        return await asyncio.to_thread(hotkey.set_pause, combo.lower(), pressed)

    core.autonomy_factory = open_autonomy

    if args.routing is not None and args.routing.enabled:
        # Phase 9 (D119): the owner's explicit opt-in; nothing else turns routing on.
        from zoro.routing.router import Router
        from zoro.shell.routing_panel import RoutingPanel

        core.routing = RoutingPanel(core, log, Router(args.routing, lambda: core._model_hub))
        print("Routing is on (experimental, not measured)", file=sys.stderr)

    def knight_factory(session: Session) -> Any:
        # Phase K (D117, D118): each knight gets its own Phase 8 isolation (workspace, terminal
        # and, when asked for and ready, browser) and nothing on the host.
        from zoro.knights.session import session_factory

        return session_factory(
            session,
            trusted_destinations=tuple(args.trust_destination),
            artifact_root=args.artifacts,
        )

    from zoro.knights.session import browser_problem, tool_names

    core.knights.factory_maker = knight_factory
    core.knights.tools_of = tool_names
    core.knights.browser_check = browser_problem
    core.pause_key_setter = set_pause_key

    def opener() -> AbstractAsyncContextManager[Session]:
        return open_session(
            config,
            model=args.model,
            base_url=args.base_url,
            api_key="",
            provider_factory=provider_factory,
            artifact_root=args.artifacts,
            headless=False,  # Take over needs a visible browser (D15).
            browser_factory=OnDemandBrowser,
            trusted_destinations=tuple(args.trust_destination),
            workspace_root=args.workspace_root,
            workspace_write_root=args.workspace_write_root,
            undo_history=args.undo_history,
            action_format=args.action_format,
            rate_limit_wait_s=30,
            desktop_config=args.desktop_config,
            pointing=core.pet.start is not None,
            memory_path=memory_path,
            phase8_config=args.phase8_config,
            **options,
        )

    def job_opener(job_folder: Path | None, change: bool) -> AbstractAsyncContextManager[Session]:
        # D185: what there is only once stays with the window's own task: the desktop, the
        # clipboard, the person's own browser profile, the sandbox and connected tool servers.
        async def same_model(_: Any) -> Any:
            return core.model_hub

        only_once = {"clipboard": False, "browser_profile": None, "mcp_config": None}
        return open_session(
            config,
            model=args.model,
            base_url=args.base_url,
            api_key="",
            provider_factory=same_model,
            artifact_root=args.artifacts,
            headless=True,
            browser_factory=OnDemandBrowser,
            trusted_destinations=tuple(args.trust_destination),
            workspace_root=job_folder,
            workspace_write_root=job_folder if change else None,
            undo_history=args.undo_history,
            action_format=args.action_format,
            **{**options, **only_once},
        )

    core.jobs.opener = job_opener
    if args.workspace_write_root is not None or args.workspace_root is not None:
        given = args.workspace_write_root or args.workspace_root
        core.given_folder = (
            given.resolve().name or str(given),
            args.workspace_write_root is not None,
        )
    core.remote = _phone(core, log)
    folder = powers.data_folder()
    chosen_powers = powers.load(folder)
    core.task_folder = folder
    core.set_powers(chosen_powers)
    options = powers.session_options(
        chosen_powers, folder, lambda: _model_sees(core), lambda: _picture_goes_to(core)
    )
    if chosen_powers.notifications:
        core.notify = notify

    shell = Shell(core, opener, ui, hotkey, voice)
    calls.append(shell)
    try:
        window = create_window(NAME, make_bridge(shell.call, core, log, ask=shell.ask))
        window.events.closing += ui.on_closing
        ui.attach(window, hotkey)
        ui.changed = lambda: shell.call(core.window_changed)
        if platform.available(Feature.HOTKEY):
            _on_console_close(shell)
            args.instance.on_show(ui.show)
            talk = "" if voice is None else f"; hold {label(talk_combo)} to speak"
            print(f"Zoro shell started; press {label(combo)}{talk}", file=sys.stderr)
        else:
            _on_signals(shell)
            talk = core.hotkeys.get("voice_key", "")
            print(
                f"Zoro shell started; press {talk} to speak"
                if talk
                else "Zoro shell started; show or hide it with `zoro-shell --toggle` "
                "(give it a key: docs/USER_GUIDE.md)",
                file=sys.stderr,
            )
            ui.show()  # No hotkey to open it the first time.
        shell.start_worker()
        if voice is not None:
            _load_voice(voice)
        webview.start(**START_OPTIONS)
    finally:
        if keys is not None:
            keys.close()
        shell.close()
    if shell.console_stop:
        print("Zoro shell stopped (Ctrl+C, Ctrl+Break or console close)", file=sys.stderr)
        return 130
    if shell.error is not None:
        print(f"Zoro shell stopped: {_why(shell.error)}", file=sys.stderr)
        return 1
    return 0


def _why(error: BaseException) -> str:
    """Class names, as an exception's text can hold secrets; `FormatRefused` has fixed words."""
    from zoro.storage import FormatRefused

    return str(error) if isinstance(error, FormatRefused) else exception_chain(error)


def _model_sees(core: ShellCore) -> bool:
    chosen = core._model_hub.view().get("selected") if core._model_hub is not None else None
    return chosen is not None and sees_images(chosen)


def _picture_goes_to(core: ShellCore) -> str:
    chosen = core._model_hub.view().get("selected") if core._model_hub is not None else None
    return picture_goes_to(str(chosen)) if chosen is not None else "the model you chose"


def _phone(core: ShellCore, log: EventLog) -> Any:
    """D149: the Telegram remote, only when the person has paired one and left it on."""
    from zoro.connectors.telegram import Remote, TelegramError, pairing_store
    from zoro.intelligence.generative.credentials import CredentialStore

    try:
        pairing = pairing_store().load()
    except TelegramError as exc:
        print(f"Telegram is off: {exc}", file=sys.stderr)
        return None
    if pairing is None or not pairing.enabled:
        return None
    return Remote(core, pairing, CredentialStore(), log=partial(log.add, "phone"))


def _checker_model(core: ShellCore) -> Any:
    """The provider the write check calls: the person's chosen model, without the workspace
    admission wrapper (which is about the brain's own prompt)."""
    model: Any = core.session.model
    while type(model).__name__ == "WorkspaceAdmissionProvider":
        model = model.provider
    return model


class _ConsoleLog:
    """The activity log, plus the voice status lines on the console (ready, off, why)."""

    def __init__(self, log: EventLog):
        self._log = log

    def add(self, kind: str, text: str = "") -> int:
        if kind in ("voice", "voice off") or (kind == "wake word" and "available" in text):
            print(f"{kind}: {text}", file=sys.stderr)
        return self._log.add(kind, text)


def _voice(
    args: argparse.Namespace, log: EventLog, ui: WindowDriver, calls: list[Shell]
) -> VoiceController:
    """The controller; its engines load on their own thread once the shell runs (D29)."""

    def changed() -> None:
        if calls:
            calls[0].call(calls[0].core.refresh)

    def card_pending() -> bool:
        return bool(calls) and calls[0].core.approval_pending

    voice = VoiceController(
        mic=Microphone(),
        out=None if args.no_speech else Speaker(),
        log=_ConsoleLog(log),
        changed=changed,
        show=ui.show,
        card_pending=card_pending,
        settings=voice_settings.VoiceSettings(),
        speech=not args.no_speech,
    )
    if args.wake:
        voice.set_wake(True)  # Armed once the wake model has loaded and Zoro is idle.
    return voice


def _load_voice(voice: VoiceController) -> None:
    try:
        root = model_root()
        voice.settings = voice_settings.load(voice_settings.settings_path(root))
    except (ModelRefused, voice_settings.SettingsRefused) as exc:
        voice.unavailable(f"Voice is off: {exc}")
        return
    voice.track_loader(loader.start(voice, root, voice.settings, speech=voice.speech))
