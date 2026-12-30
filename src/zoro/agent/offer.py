"""Only the tools that a task needs (D175).

Tool descriptions were three quarters of everything sent to a model, on every call. A task now
starts with the groups that its words point to, and one small tool, `tools.more`, opens others. The
words only choose what is described first. They give no permission: every call is still prepared,
checked and approved as before, and a tool that was not described yet still works if it is named.

Unknown words cost one extra call, never a wrong action, so the lists are generous. A goal in a
language that they do not know starts with reading files and the web."""

import re

from pydantic import Field

from zoro.contracts import JsonObject, Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import PreparedCall, Tool, ToolCall, ToolError, ToolSpec
from zoro.tools.registry import RegisteredTool, ToolRegistry

MORE = "tools.more"
# Each is also a kind of step in desktop.steps, which is described. They still work by name.
UNTOLD = frozenset(
    f"desktop.{n}"
    for n in ("invoke", "set_text", "send_keys", "select", "toggle", "expand", "mouse")
)
# Described only when the goal has such a word.
_RARE = {
    "desktop.selected_text": r"\b(select\w*|marked|highlight\w*)\b",
    "desktop.show": r"\b(show|how|where|teach|explain|guide|pay\w*|buy\w*|password|sign|log)\b",
}
FEW = 9  # Up to this many tools are simply all described.

# group -> (what it is for, its tools or their prefix)
GROUPS: dict[str, tuple[str, tuple[str, ...]]] = {
    "files": ("list and read files", ("workspace.read", "workspace.list", "workspace.find")),
    "change_files": (
        "create, edit, move, rename files, undo",
        ("workspace.create", "workspace.edit", "workspace.organise", "workspace.undo"),
    ),
    "documents": ("Word, Excel and PDF", ("documents.",)),
    "web": ("search the web, read a public page", ("web.",)),
    "browser": (
        "open a page and see it",
        (
            "browser.navigate",
            "browser.get_page_state",
            "browser.extract_text",
            "browser.scroll",
            "browser.wait_for",
        ),
    ),
    "browser_act": (
        "click, type and choose on a page",
        ("browser.click", "browser.type", "browser.select"),
    ),
    "browser_more": (
        "tabs, screenshot, download, upload",
        (
            "browser.tab",
            "browser.screenshot",
            "browser.look",
            "browser.download",
            "browser.upload",
        ),
    ),
    "desktop": ("windows and apps on this computer", ("desktop.",)),
    "programs": ("run programs in the sandbox", ("shell.", "code.", "execution.")),
    "clipboard": ("read or set the clipboard", ("clipboard.",)),
}
_FILE = (
    r"\b(files?|folders?|director(y|ies)|notes?|documents?|docs?|lists?|todo|photos?|pictures?|"
    r"csv|txt|md|spreadsheets?|my|downloads?|reports?|summar\w+|receipts?|invoices?|letters?)\b"
    r"|\.\w{1,5}\b"
)
_CHANGE = (
    r"\b(writ\w+|sav\w+|creat\w+|mak\w+|add\w*|edit\w*|chang\w+|updat\w+|correct\w*|fix\w*|"
    r"replac\w+|remov\w+|delet\w+|renam\w+|mov\w+|sort\w*|organi[sz]\w+|tid\w+|clean\w*|cop(y|ies)|"
    r"mark\w*|tick\w*|put|undo|append\w*|insert\w*|merg\w+|split\w*|convert\w*|store|record)\b"
)
_PAGE = r"https?://|\b(website|web ?site|web ?page|page|browser|site|url|link|tab|online shop)\b"
_ACT = (
    r"\b(click\w*|typ(e|ing)|press\w*|fill\w*|form|search\w*|select\w*|choos\w+|pick\w*|book\w*|"
    r"button|submit\w*|sign up|subscrib\w+|order\w*|cart|basket|filter\w*|enter\w*|tick\w*|send\w*|"
    r"check ?box|menu|drop ?down|log ?in|contact\w*|messag\w+)\b"
)
_KEEP = r"\b(sav(e|ing)|writ(e|ing) (it|them|this|that|down)|store|note down|keep)\b"
_QUESTION = r"^\s*(who|when|where|which|what|how|why|is|are|does|do|did|can|will|search\w*)\b"
_WORDS: tuple[tuple[str, str], ...] = (
    ("files", _FILE),
    ("documents", r"\b(word|excel|pdf|docx|xlsx|spreadsheets?|documents?)\b|\.(docx|xlsx|pdf)\b"),
    ("browser", _PAGE),
    (
        "browser_more",
        r"\b(tabs?|screenshots?|downloads?|uploads?|attach\w*|look\w* like|picture of)\b",
    ),
    (
        "web",
        r"\b(look up|google|find out|news|weather|latest|current\w*|today|price\w*|web|internet|"
        r"online)\b",
    ),
    (
        "desktop",
        r"\b(app|apps|windows?|desktop|program|editor|launch\w*|screen|terminal)\b"
        r"|\bshow me (how|where)\b",
    ),
    ("programs", r"\b(run\w*|scripts?|command|python|code|program\w*|shell|calculat\w+)\b"),
    ("clipboard", r"\b(clipboard|copied|paste\w*|copy)\b"),
)


class MoreArguments(Model):
    groups: list[str] = Field(min_length=1, max_length=12)


class MoreResult(Model):
    now_available: list[str]


def groups_for(goal: str) -> set[str]:
    text = goal.casefold()
    plain = re.sub(r"https?://\S+", " ", text)  # The words of an address say nothing.
    found = {n for n, words in _WORDS if re.search(words, text if n == "browser" else plain)}
    if "browser" in found:
        # The page is opened itself, not looked up.
        found.discard("web")
        if re.search(_ACT, plain):
            found.add("browser_act")
    if re.search(_KEEP, plain):
        found.add("files")
    if re.search(_CHANGE, plain) and found & {"files", "documents"}:
        found.add("change_files")
    if not found and re.search(_QUESTION, plain):
        return {"web"}
    return found or {"files", "web"}


def window_for(goal: str, windows: list[JsonObject], about_apps: bool) -> JsonObject | None:
    """The open window that the goal names by its title or program, else, for a goal about an app,
    the only one there is. Two that fit equally well are not guessed between."""
    words = set(re.findall(r"\w{3,}", goal.casefold())) - _COMMON
    scored = []
    for window in windows:
        said = f"{window.get('title')} {window.get('process')}".casefold()
        scored.append(len(words & set(re.findall(r"\w{3,}", said))))
    best = max(scored, default=0)
    if best and scored.count(best) == 1:
        return windows[scored.index(best)]
    return windows[0] if about_apps and len(windows) == 1 else None


# Words that stand in many titles and goals and point to no window.
_COMMON = frozenset(
    "the and for with that this from into new open file files folder page window document save "
    "add change write read find list home data note notes untitled bin python app".split()
)


def group_of(name: str) -> str:
    for group, (_, members) in GROUPS.items():
        if any(name == m or (m.endswith(".") and name.startswith(m)) for m in members):
            return group
    return name.split(".", 1)[0]  # A tool server or a plugin is a group of its own.


class OfferedRegistry(ToolRegistry):
    """The same tools, of which only some are described to the model."""

    def __init__(self, inner: ToolRegistry, goal: str):
        super().__init__()
        self._inner = inner
        self.read_files = inner.read_files
        steps = any(s.name == "desktop.steps" for s in inner.specs())
        self.all = [
            s
            for s in inner.specs()
            if not (steps and s.name in UNTOLD)
            and (s.name not in _RARE or re.search(_RARE[s.name], goal.casefold()))
        ]
        self._groups: dict[str, list[ToolSpec]] = {}
        for spec in self.all:
            self._groups.setdefault(group_of(spec.name), []).append(spec)
        self.small = len(self.all) <= FEW
        self.open = set(self._groups) if self.small else groups_for(goal) & set(self._groups)
        named = goal.casefold()
        self.open |= {g for g in self._groups if g not in GROUPS and g.casefold() in named}
        if not self.open:
            self.open = {"files", "web", "browser"} & set(self._groups)
        self.open |= {"knights"} & set(self._groups)  # Only there when it was switched on (D212).
        self.changes = 0

    @property
    def closed(self) -> list[str]:
        return [g for g in self._groups if g not in self.open]

    def tools(self) -> list[RegisteredTool]:
        return self._inner.tools()

    def _more(self) -> Tool[MoreArguments, MoreResult]:
        lines = [f"{g} ({GROUPS[g][0] if g in GROUPS else 'connected tools'})" for g in self.closed]

        async def handler(asked: MoreArguments) -> MoreResult:
            known = [g for g in asked.groups if g in self._groups]
            if not known:
                raise ToolError("unknown_group", f"Choose from: {', '.join(self.closed)}")
            self.changes += bool(set(known) - self.open)
            self.open |= set(known)
            return MoreResult(now_available=[s.name for g in known for s in self._groups[g]])

        return Tool(
            MORE,
            "Get more tools when these are not enough: " + ", ".join(lines),
            MoreArguments,
            MoreResult,
            ActionRisk.READ,
            handler,
        )

    def show(self, group: str) -> None:
        if group in self._groups and group not in self.open:
            self.open.add(group)
            self.changes += 1

    def specs(self) -> list[ToolSpec]:
        shown = [s for s in self.all if group_of(s.name) in self.open]
        return shown if not self.closed else [*shown, self._more().spec()]

    def prepare(self, call: ToolCall) -> PreparedCall:
        if call.name == MORE and self.closed:
            return self._more().prepare(call)
        return self._inner.prepare(call)
