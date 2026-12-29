"""Steps in an app as something that can be repeated (D208).

What is kept of a desktop step: the app, the kind of step, and the role, name and, where two look
alike, the rough place of its control. Never an element ID, and never what was typed: each piece of
text becomes a gap that the person fills. Shortcuts and named keys are kept, because they are what
was done and not what was written. Everything here is data; a repeated step goes through the same
checks and the same card as the first one."""

import re
from dataclasses import dataclass, field
from typing import Any

from zoro.agent.state import AgentState
from zoro.memory.errors import MemoryRefused

STEPS, LAUNCH, FOCUS = "desktop.steps", "desktop.launch_app", "desktop.focus_window"
LIST, OBSERVE = "desktop.list_windows", "desktop.observe"
TOOLS = frozenset({STEPS, LAUNCH, FOCUS})
LOOKS = frozenset({LIST, OBSERVE, "desktop.look", "desktop.zoom", "tools.more", "memory.recall"})
_SINGLE = frozenset(
    {"invoke", "set_text", "send_keys", "select", "toggle", "expand", "right_click"}
    | {"double_click", "scroll", "collapse"}
)
_KEY = re.compile(r"\{\{|\}\}|\{([A-Za-z0-9+]+)\}|[^{}]+")  # {CTRL+s} is a key as well.
_NAMED = re.compile(r"<([A-Z0-9+]+)>|\{[a-z][a-z0-9_]*\}")


def window_of(views: dict[str, Any]) -> tuple[int, int, int, int]:
    left, top, right, bottom = views.get("rect") or (0, 0, 1, 1)
    return left, top, max(left + 1, right), max(top + 1, bottom)


def place(element: dict[str, Any], whole: tuple[int, int, int, int]) -> str:
    """Where in the window it lies, in ninths: enough to tell two equal buttons apart."""
    rect = element.get("rect")
    if not isinstance(rect, list) or len(rect) != 4:
        return ""
    across = (rect[0] + rect[2]) / 2 - whole[0]
    down = (rect[1] + rect[3]) / 2 - whole[1]
    column = min(2, max(0, int(3 * across / (whole[2] - whole[0]))))
    row = min(2, max(0, int(3 * down / (whole[3] - whole[1]))))
    return f"{('top', 'middle', 'bottom')[row]} {('left', 'middle', 'right')[column]}"


@dataclass
class Shown:
    """What the window shows, as the results of the task told it."""

    app: str = ""
    elements: dict[str, dict[str, Any]] = field(default_factory=dict)

    def take(self, data: dict[str, Any] | None) -> None:
        if not data:
            return
        window = data.get("window")
        if isinstance(data.get("elements"), list) and isinstance(window, dict):
            self.app = str(window.get("process", ""))
            self.elements = {str(e["id"]): e for e in data["elements"] if isinstance(e, dict)}
        now = data.get("now")
        if not isinstance(now, dict):
            return
        if isinstance(now.get("opened"), dict):
            return self.take(now["opened"])
        for gone in now.get("gone") or []:
            self.elements.pop(str(gone), None)
        for changed in now.get("changed") or []:
            if isinstance(changed, dict):
                self.elements[str(changed["id"])] = changed

    @property
    def whole(self) -> tuple[int, int, int, int]:
        return window_of(next((e for e in self.elements.values() if e["role"] == "window"), {}))

    def alike(self, role: str, name: str) -> list[dict[str, Any]]:
        return [e for e in self.elements.values() if same(e, role, name)]


def same(element: dict[str, Any], role: str, name: str) -> bool:
    words = " ".join(str(element.get("name", "")).split()).casefold()
    return element.get("role") == role and words == " ".join(name.split()).casefold()


def keys_with_gaps(keys: str, gap: Any) -> str:
    """`{CTRL+END}{ENTER}Oat milk` as `<CTRL+END><ENTER>{text_1}`."""
    out, text = "", ""
    for found in _KEY.finditer(keys):
        if found[1] is None:
            text += {"{{": "{", "}}": "}"}.get(found[0], found[0])
            continue
        out += (gap(text) if text else "") + f"<{found[1].upper()}>"
        text = ""
    return out + (gap(text) if text else "")


def keys_from(kept: str, values: dict[str, str]) -> str:
    """The way back; a brace in what the person gives stays a plain character."""

    def one(found: re.Match[str]) -> str:
        if found[1] is not None:
            return "{" + found[1] + "}"
        value = values.get(found[0][1:-1], "")
        return value.replace("{", "{{").replace("}", "}}")

    return _NAMED.sub(one, kept)


@dataclass
class Learned:
    steps: list[dict[str, Any]]  # The fields of a Step.
    typed: list[str]  # One for each gap, in order. For checks only; never stored.


def learn(state: AgentState) -> Learned:
    """The desktop steps that worked, or MemoryRefused with the reason."""
    by_call: dict[str, Any] = {o.call_id: o.data for o in state.observations if o.error is None}
    shown, windows = Shown(), dict[str, str]()
    steps: list[dict[str, Any]] = []
    typed: list[str] = []

    def gap(text: str) -> str:
        typed.append(text)
        return "{text_" + str(len(typed)) + "}"

    # What was seen before the first call, too: a task about an open window starts with it.
    known = {r.call.id for r in state.tool_calls}
    for early in state.observations:
        if early.call_id not in known:
            shown.take(early.data)
    for group, record in enumerate(state.tool_calls, start=1):
        name, data = record.call.name, by_call.get(record.call.id)
        arguments: dict[str, Any] = dict(record.call.arguments)
        if record.status != "succeeded":
            continue
        if name == LIST and data:
            for row in data.get("windows") or []:
                if isinstance(row, dict):
                    windows[str(row["id"])] = str(row["process"])
        if name in LOOKS:
            shown.take(data)
            continue
        if name == LAUNCH:
            background = bool(arguments.get("background", False))
            args = {"app": str(arguments.get("app", "")), "background": background}
            steps.append({"tool": LAUNCH, "args": args})
            continue
        if name == FOCUS:
            app = windows.get(str(arguments.get("window_id"))) or shown.app
            steps.append({"tool": FOCUS, "args": {"app": app}})
            continue
        single = name.removeprefix("desktop.")
        asked: list[Any]
        if name == STEPS:
            asked = list(arguments.get("steps") or [])
            asked = asked[: int((data or {}).get("ran") or 0)]
        elif single in _SINGLE:
            asked = [{"action": single, **arguments}]
        else:
            raise MemoryRefused(f"This task used {name}, which skills don't cover yet")
        for one in asked:
            steps.append(_step(one, shown, group, gap))
        shown.take(data)
        now: dict[str, Any] = (data or {}).get("now") or {}
        opened = now.get("opened")
        if isinstance(opened, dict) and steps:
            steps[-1]["after"] = {"opens": str(opened["window"]["title"])[:160]}
    if not any(s["tool"] == STEPS for s in steps):
        raise MemoryRefused("This task changed nothing in an app")
    return Learned(steps, typed)


def _step(one: dict[str, Any], shown: Shown, group: int, gap: Any) -> dict[str, Any]:
    action = str(one.get("action", ""))
    if action not in _SINGLE:
        raise MemoryRefused(f"A step of the kind {action} can't be repeated yet")
    element = shown.elements.get(str(one.get("element_id")))
    if element is None:
        raise MemoryRefused("Couldn't identify the control of a step, so I can't save it")
    args: dict[str, Any] = {"app": shown.app, "action": action, "group": group}
    target = None
    if element["role"] == "window":
        args["element"] = "window"
    else:
        name = " ".join(str(element["name"]).split())
        if not name:
            raise MemoryRefused("A control of this task has no name to find it by")
        target = {"role": element["role"], "name": name}
        alike = shown.alike(element["role"], name)
        if len(alike) > 1:
            args["place"] = place(element, shown.whole)
            if sum(place(e, shown.whole) == args["place"] for e in alike) != 1:
                raise MemoryRefused(f"There is more than one “{name[:60]}” here")
    if action == "toggle":  # Pressed again it would go back, so the way it goes is kept.
        now = _on(element)
        if now is None:
            raise MemoryRefused("I can't tell which way that switch went, so I can't save it")
        args["to"] = "off" if now else "on"
    elif action == "set_text":
        args["text"] = gap(str(one.get("text", "")))
    elif action == "send_keys":
        args["keys"] = keys_with_gaps(str(one.get("keys", "")), gap)
    elif action == "scroll":
        args["direction"] = str(one.get("direction", "down"))
        args["amount"] = -1 if one.get("to_end") else int(one.get("amount", 5))
    elif action == "expand" and one.get("expand") is False:
        args["action"] = "collapse"
    return {"tool": STEPS, "args": args, "target": target}


def _on(element: dict[str, Any]) -> bool | None:
    state = element.get("state") or []
    return True if "on" in state else False if "off" in state else None


def words(args: dict[str, Any], target: Any) -> str:
    """The line that the person reads before it is saved."""
    where = f"{target.role} “{target.name}”" if target is not None else "the window"
    if place_ := args.get("place"):
        where += f" ({place_})"
    action = args["action"]
    if action == "set_text":
        text = f"write into {where}: {args['text']}"
    elif action == "send_keys":
        text = f"type into {where}: {args['keys']}"
    elif action == "scroll":
        far = "to the end" if args["amount"] == -1 else f"by {args['amount']}"
        text = f"scroll {args['direction']} {far} in {where}"
    else:
        way = args.get("to", "")
        verb = {
            "invoke": "press",
            "toggle": f"switch {way}".strip(),
            "expand": "open",
            "collapse": "close",
        }
        text = f"{verb.get(action, action.replace('_', '-'))} {where}"
    return f"in {args['app']}: {text}"


def call_of(
    steps: list[Any], values: dict[str, str], view: dict[str, Any]
) -> tuple[list[dict[str, Any]], str | None]:
    """The saved steps of one card as a call for what the window shows now, or why not."""
    shown = Shown()
    shown.take(view)
    out = []
    for step in steps:
        args = step.args
        if args.get("element") == "window":
            found = [e for e in shown.elements.values() if e["role"] == "window"][:1]
        else:
            found = shown.alike(step.target.role, step.target.name)
            if args.get("place"):
                found = [e for e in found if place(e, shown.whole) == args["place"]]
        label = "window" if step.target is None else f"{step.target.role} “{step.target.name}”"
        if not found:
            return [], f"I can't find the {label} in {args['app']} any more"
        if len(found) > 1:
            return [], f"There is more than one {label} in {args['app']}"
        if "to" in args and _on(found[0]) is not (args["to"] == "off"):
            return (
                [],
                f"The {label} in {args['app']} is not as it was before: it should go {args['to']}",
            )
        one: dict[str, Any] = {"element_id": found[0]["id"], "action": args["action"]}
        if "text" in args:
            one["text"] = values.get(args["text"][1:-1], "")
        if "keys" in args:
            one["keys"] = keys_from(args["keys"], values)
        if args["action"] == "scroll":
            one["direction"] = args["direction"]
            one |= {"to_end": True} if args["amount"] == -1 else {"amount": args["amount"]}
        out.append(one)
    return out, None
