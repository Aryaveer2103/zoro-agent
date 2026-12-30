"""The window's bridge (D18, D24, D31-D33, D75): twenty plain functions, every argument
validated.

Phase U adds seven (D75): settings(changes), store_key(provider, key), remove_key(provider),
check_hotkey(combo), pick_folder(), open_link(url) and save_apps(text). None of them can
approve, deny, resume, take over or quit; a model key is never logged or echoed.
Phase M adds select_model(choice), which only requests a between-task provider switch.
Phase 3 fixed nine; Phase 4 adds mute(on) for the mute control (D32), quiet() so Esc stops
speech (D31) and wake_word(on) for the wake-word toggle (D33). None of the three can approve,
deny, resume, take over or quit.

pywebview resolves a call name with `window._functions.get(name)` and, failing that, a getattr
chain over js_api split on ".", underscore names included. So the window is created with
js_api=None and these functions are registered with window.expose(): a name resolves only by
exact match, and a dotted or dunder name cannot walk into a function's globals or closure.
pywebview never calls us for an unknown name (it logs "Function ... does not exist"), so there
is nothing here to record for one. State lives in this closure: the core, the log and the loop
entry point. The functions run on pywebview's call threads; they only validate, then hand the
call to the loop (or read the locked log).
"""

import json
import re
from collections.abc import Callable
from typing import Any, Protocol

from zoro.autonomy import requests as autonomy_requests
from zoro.knights import requests as knights_requests
from zoro.memory import requests as memory_requests
from zoro.powers import EXPLAIN
from zoro.shell import looks
from zoro.shell.events import EventLog
from zoro.task.permission import Mode

COMMAND_LIMIT = 2000
_CALL_ID = re.compile(r"[0-9a-f]{32}")
_PROVIDER = re.compile(r"[a-z][a-z0-9-]{0,30}")
_KEY = re.compile(r"[!-~]{8,2048}")  # Printable ASCII, no whitespace.
_URL = re.compile(r"https?://[^\s@\\<>\"]{1,2040}")
APPS_LIMIT = 64 * 1024


class Commands(Protocol):
    def submit(self, command: str, mode: str = "ask", rehearse: bool = False) -> None: ...
    def rewind(self, task_id: str) -> None: ...
    def ask_again(self) -> None: ...
    def job(self, action: str, value: Any = None) -> None: ...
    def approve(self, call_id: str) -> None: ...
    def deny(self, call_id: str) -> None: ...
    def cancel(self) -> None: ...
    def take_over(self) -> None: ...
    def resume(self) -> None: ...
    def hide(self) -> None: ...
    def quit(self) -> None: ...
    def mute(self, on: bool) -> None: ...
    def quiet(self) -> None: ...
    def wake_word(self, on: bool) -> None: ...
    def select_model(self, choice: str) -> None: ...
    def settings(self, changes: dict[str, Any]) -> None: ...
    def store_key(self, provider: str, key: str) -> None: ...
    def remove_key(self, provider: str) -> None: ...
    def check_hotkey(self, combo: str) -> None: ...
    def pick_folder(self, change: bool = False) -> None: ...
    def talk(self) -> None: ...
    def layout(self, small: bool) -> None: ...
    def chatgpt(self, sign_in: bool) -> None: ...
    def engine_sign_in(self, name: str) -> None: ...
    def engine_allow(self, name: str) -> None: ...
    def power(self, name: str, on: bool) -> None: ...
    def open_link(self, url: str) -> None: ...
    def save_apps(self, text: str) -> None: ...
    async def memory_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]: ...
    def memory_decide(self, decision_id: str, yes: bool) -> None: ...
    async def autonomy_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]: ...
    async def knights_request(self, action: str, params: dict[str, Any]) -> dict[str, Any]: ...
    def look(self, action: str) -> None: ...
    async def background_part(self, at: int) -> dict[str, Any]: ...


def make_bridge(
    call: Callable[..., bool],
    core: Commands,
    log: EventLog,
    ask: Callable[..., Any] | None = None,
) -> dict[str, Callable[..., Any]]:
    """`call(function, *args)` runs function on the loop thread (Shell.call); `ask(function,
    *args)` runs a coroutine function there and returns its answer (Shell.ask)."""

    def reject(what: str) -> bool:
        log.add("rejected", what)
        return False

    def call_id(name: str, args: tuple[Any, ...]) -> bool:
        if len(args) != 1 or not isinstance(args[0], str) or not _CALL_ID.fullmatch(args[0]):
            return reject(f"{name}: call ID must be 32 lowercase hex characters")
        return call(getattr(core, name), args[0])

    def plain(name: str, args: tuple[Any, ...]) -> bool:
        if args:
            return reject(f"{name}: takes no arguments")
        return call(getattr(core, name))

    def submit(*args: Any) -> bool:
        if len(args) not in (1, 3) or not isinstance(args[0], str):
            return reject("submit: one text command expected")
        if not 1 <= len(args[0]) <= COMMAND_LIMIT:
            return reject(f"submit: a command is 1 to {COMMAND_LIMIT:,} characters")
        if len(args) == 3 and (args[1] not in tuple(Mode) or type(args[2]) is not bool):
            return reject("submit: a permission and whether to rehearse expected")
        return call(core.submit, *args)

    def job(*args: Any) -> bool:
        """D185: jobs beside the window's task. It can start and stop them, never answer a card."""
        kinds: dict[str, Callable[[Any], bool]] = {
            "start": lambda v: isinstance(v, str) and 1 <= len(v) <= COMMAND_LIMIT,
            "stop": lambda v: isinstance(v, str) and _CALL_ID.fullmatch(v) is not None,
            "dismiss": lambda v: isinstance(v, str) and _CALL_ID.fullmatch(v) is not None,
            "folder": lambda v: type(v) is bool,
            "no_folder": lambda v: v is None,
            "stop_all": lambda v: v is None,
        }
        if len(args) not in (1, 2) or not isinstance(args[0], str) or args[0] not in kinds:
            return reject("job: start, stop, stop_all, dismiss, folder or no_folder expected")
        value = args[1] if len(args) == 2 else None
        if not kinds[args[0]](value):
            return reject(f"job: that is not what {args[0]} needs")
        return call(core.job, args[0], value)

    def rewind(*args: Any) -> bool:
        return call_id("rewind", args)

    def ask_again(*args: Any) -> bool:
        return plain("ask_again", args)

    def talk(*args: Any) -> bool:
        return plain("talk", args)

    def layout(*args: Any) -> bool:
        if len(args) != 1 or args[0] not in ("quick", "full"):
            return reject("layout: quick or full expected")
        return call(core.layout, args[0] == "quick")

    def engine_sign_in(*args: Any) -> bool:
        if len(args) != 1 or not isinstance(args[0], str) or len(args[0]) > 40:
            return reject("engine_sign_in: one program expected")
        return call(core.engine_sign_in, args[0])

    def engine_allow(*args: Any) -> bool:
        if len(args) != 1 or not isinstance(args[0], str):
            return reject("engine_allow: one program expected")
        return call(core.engine_allow, args[0])

    def chatgpt(*args: Any) -> bool:
        if len(args) != 1 or args[0] not in ("sign in", "sign out", "usage"):
            return reject("chatgpt: sign in, sign out or usage expected")
        if args[0] == "usage":
            return call(core.open_link, "https://chatgpt.com/settings/usage")
        return call(core.chatgpt, args[0] == "sign in")

    def power(*args: Any) -> bool:
        if len(args) != 2 or args[0] not in EXPLAIN or type(args[1]) is not bool:
            return reject("power: the name of a power, and on or off, expected")
        return call(core.power, args[0], args[1])

    def events(*args: Any) -> dict[str, Any] | None:
        if len(args) != 1 or type(args[0]) is not int or args[0] < 0:
            reject("events: one non-negative sequence number expected")
            return None
        return log.read(args[0])

    def approve(*args: Any) -> bool:
        return call_id("approve", args)

    def deny(*args: Any) -> bool:
        return call_id("deny", args)

    def cancel(*args: Any) -> bool:
        return plain("cancel", args)

    def take_over(*args: Any) -> bool:
        return plain("take_over", args)

    def resume(*args: Any) -> bool:
        return plain("resume", args)

    def hide(*args: Any) -> bool:
        return plain("hide", args)

    def quit(*args: Any) -> bool:
        return plain("quit", args)

    def switch(name: str, args: tuple[Any, ...]) -> bool:
        if len(args) != 1 or type(args[0]) is not bool:
            return reject(f"{name}: one true or false expected")
        return call(getattr(core, name), args[0])

    def mute(*args: Any) -> bool:
        return switch("mute", args)

    def wake_word(*args: Any) -> bool:
        return switch("wake_word", args)

    def quiet(*args: Any) -> bool:
        return plain("quiet", args)

    def select_model(*args: Any) -> bool:
        if (
            len(args) != 1
            or not isinstance(args[0], str)
            or len(args[0]) > 240
            or not re.fullmatch(
                r"[a-zA-Z0-9][a-zA-Z0-9_./:@+-]*(?:#(?:Fast|Balanced|Deep))?", args[0]
            )
        ):
            return reject("select_model: one bounded model choice expected")
        return call(core.select_model, args[0])

    def settings(*args: Any) -> bool:
        if (
            len(args) != 1
            or not isinstance(args[0], dict)
            or not 1 <= len(args[0]) <= 12
            or not all(isinstance(k, str) and len(k) <= 40 for k in args[0])
            or not all(
                type(v) in (str, bool, int) and (not isinstance(v, str) or len(v) <= 80)
                for v in args[0].values()
            )
        ):
            return reject("settings: one object of 1 to 12 short plain values expected")
        return call(core.settings, dict(args[0]))

    def look(*args: Any) -> bool:
        """D230: a background, or a look as a file. Every file is chosen in the system's dialog."""
        actions = ("picture", "wallpaper", "no_picture", "save", "open")
        if len(args) != 1 or args[0] not in actions:
            return reject("look: picture, wallpaper, no_picture, save or open expected")
        return call(core.look, args[0])

    def background(*args: Any) -> Any:
        if len(args) != 1 or type(args[0]) is not int or not 0 <= args[0] <= looks.MOST or not ask:
            reject("background: a position in the file expected")
            return None
        return ask(core.background_part, args[0])

    def store_key(*args: Any) -> bool:
        # Never include the arguments in a rejection: one of them may be a key.
        if (
            len(args) != 2
            or not isinstance(args[0], str)
            or not _PROVIDER.fullmatch(args[0])
            or not isinstance(args[1], str)
            or not _KEY.fullmatch(args[1])
        ):
            return reject("store_key: a provider and an 8-2048 character key expected")
        return call(core.store_key, args[0], args[1])

    def remove_key(*args: Any) -> bool:
        if len(args) != 1 or not isinstance(args[0], str) or not _PROVIDER.fullmatch(args[0]):
            return reject("remove_key: one provider expected")
        return call(core.remove_key, args[0])

    def check_hotkey(*args: Any) -> bool:
        if (
            len(args) != 1
            or not isinstance(args[0], str)
            or not re.fullmatch(r"[a-z0-9+]{3,40}", args[0])
        ):
            return reject("check_hotkey: one hotkey such as ctrl+alt+z expected")
        return call(core.check_hotkey, args[0])

    def pick_folder(*args: Any) -> bool:
        if args and (len(args) != 1 or type(args[0]) is not bool):
            return reject("pick_folder: nothing, or whether files may be changed, expected")
        return call(core.pick_folder, *args)

    def open_link(*args: Any) -> bool:
        if len(args) != 1 or not isinstance(args[0], str) or not _URL.fullmatch(args[0]):
            return reject("open_link: one http(s) address without credentials expected")
        return call(core.open_link, args[0])

    def save_apps(*args: Any) -> bool:
        if len(args) != 1 or not isinstance(args[0], str) or len(args[0]) > APPS_LIMIT:
            return reject("save_apps: one JSON text of at most 64 KiB expected")
        try:
            json.loads(args[0])
        except ValueError:
            return reject("save_apps: the app list is not JSON")
        return call(core.save_apps, args[0])

    def memory(*args: Any) -> dict[str, Any]:
        """D92: the memory window's one request function. The parameters are validated against
        a strict model per action; the answer is plain data. Nothing here can approve."""
        if len(args) != 2:
            log.add("rejected", "memory: an action and its parameters expected")
            return {"ok": False, "error": "That request was not valid"}
        try:
            action, params = memory_requests.parse(args[0], args[1])
        except ValueError:
            # Never include the arguments: a note or a search may hold what the person typed.
            log.add("rejected", "memory: that request was not valid")
            return {"ok": False, "error": "That request was not valid"}
        if ask is None:
            return {"ok": False, "error": "Memory is unavailable in this window"}
        answer = ask(core.memory_request, action, params)
        if not isinstance(answer, dict):
            return {"ok": False, "error": "Zoro is closing; try again after it restarts"}
        return answer

    def autonomy(*args: Any) -> dict[str, Any]:
        """D98: the autonomy window's one request function, validated like `memory`. Nothing here
        can approve; a change that widens what Zoro may do only opens a decision card."""
        if len(args) != 2:
            log.add("rejected", "autonomy: an action and its parameters expected")
            return {"ok": False, "error": "That request was not valid"}
        try:
            action, params = autonomy_requests.parse(args[0], args[1])
        except ValueError:
            log.add("rejected", "autonomy: that request was not valid")
            return {"ok": False, "error": "That request was not valid"}
        if ask is None:
            return {"ok": False, "error": "This window cannot reach it"}
        answer = ask(core.autonomy_request, action, params)
        if not isinstance(answer, dict):
            return {"ok": False, "error": "Zoro is closing; try again after it restarts"}
        return answer

    def knights(*args: Any) -> dict[str, Any]:
        """Phase K (D113): the knights window's one request function, validated like `autonomy`.
        Nothing here can approve or answer a knight's card: `start` only opens a decision card and
        `cancel` only stops work. Knight cards are answered by `approve`/`deny` for one call ID."""
        if len(args) != 2:
            log.add("rejected", "knights: an action and its parameters expected")
            return {"ok": False, "error": "That request was not valid"}
        try:
            action, params = knights_requests.parse(args[0], args[1])
        except ValueError:
            log.add("rejected", "knights: that request was not valid")
            return {"ok": False, "error": "That request was not valid"}
        if ask is None:
            return {"ok": False, "error": "This window cannot reach it"}
        answer = ask(core.knights_request, action, params.model_dump(mode="json"))
        if not isinstance(answer, dict):
            return {"ok": False, "error": "Zoro is closing; try again after it restarts"}
        return answer

    def memory_decide(*args: Any) -> bool:
        if (
            len(args) != 2
            or not isinstance(args[0], str)
            or not _CALL_ID.fullmatch(args[0])
            or type(args[1]) is not bool
        ):
            return reject("memory_decide: a card ID and true or false expected")
        return call(core.memory_decide, args[0], args[1])

    functions: tuple[Callable[..., Any], ...] = (submit, events, approve, deny, cancel)
    functions += (take_over, resume, hide, quit, mute, quiet, wake_word, select_model)
    functions += (settings, store_key, remove_key, check_hotkey, pick_folder, open_link)
    functions += (save_apps, memory, memory_decide, autonomy, knights, rewind, ask_again)
    functions += (talk, layout, chatgpt, engine_sign_in, engine_allow, power, job, look, background)
    return {function.__name__: function for function in functions}
