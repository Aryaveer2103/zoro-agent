"""9.1 fast path (D119.2): deterministic simple commands go straight to one tool, or name the fast
model. Classification is not authority.

`classify` matches the whole one-line command against fixed rules. Exactly one rule must match;
anything else (no rule, two rules, a multi-line or over-long command, a tool this session does not
have) goes to the normal path with the reason. It never guesses.

`FastPathProvider` is a `GenerativeModelProvider` that makes no model call. It proposes the one
tool call the way a model would, and the unchanged AgentRuntime does the rest, so the call gets
everything a model's call gets: a trusted call ID, the registry's risk, the policy, the approval
card for a write (and, on the shell's normal path, the write gate, the action journal and the
project scope). It then finishes with an evidence-bound answer built by trusted code from the typed
result, or fails naming the step. It never proposes a second call: nothing is retried, and the
normal path is not run afterwards. It reads only the newest observation of its own call; seeded
memory and every other observation are data it never reads.
"""

import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import JsonValue

from zoro.agent.runtime import RuntimeConfig
from zoro.contracts import JsonObject, Usage
from zoro.intelligence.generative.base import Generation, GenerationRequest

MAX_COMMAND_CHARS = 200
ANSWER_CHARS = 4000
FAST_ITERATIONS = 3  # The call, the finish, and one spare turn the provider never uses.
_PATH = r'(?P<path>"[^"\x00-\x1f]{1,128}"|[^\s"]{1,128})'
_URL = r"(?P<url>https?://[^\s\"<>]{1,2000})"
_APP = r"(?P<app>[A-Za-z0-9][A-Za-z0-9 ._+-]{0,39})"
_CODE = re.compile(r"[a-z][a-z0-9_]{0,59}")

Kind = Literal["tool", "fast_model"]


@dataclass(frozen=True)
class Rule:
    name: str
    pattern: re.Pattern[str]
    kind: Kind
    tool: str | None  # The tool a direct rule calls; for a fast-model rule, a tool it needs.
    build: Any  # (match) -> arguments, for direct rules.


def _rule(name: str, pattern: str, kind: Kind, tool: str | None, build: Any = None) -> Rule:
    return Rule(name, re.compile(pattern, re.IGNORECASE), kind, tool, build)


def _path(match: re.Match[str], default: str | None = None) -> dict[str, JsonValue]:
    path = match.group("path")
    if path is None:
        return {"path": default or "."}
    return {"path": path[1:-1] if path.startswith('"') else path}


RULES: tuple[Rule, ...] = (
    _rule(
        "open_url",
        rf"(?:open|go to|navigate to|visit)\s+{_URL}",
        "tool",
        "browser.navigate",
        lambda m: {"url": m.group("url")},
    ),
    _rule(
        "list_files",
        rf"list(?:\s+the)?\s+(?:files|folder)(?:\s+in\s+{_PATH})?",
        "tool",
        "workspace.list",
        lambda m: _path(m, "."),
    ),
    _rule(
        "read_file",
        rf"(?:read|show)\s+(?:the\s+)?file\s+{_PATH}",
        "tool",
        "workspace.read",
        _path,
    ),
    _rule(
        "launch_app",
        rf"(?:launch|start|open)\s+(?:the\s+)?app\s+{_APP}",
        "tool",
        "desktop.launch_app",
        lambda m: {"app": m.group("app").strip()},
    ),
    _rule(
        "list_windows",
        r"list(?:\s+the)?\s+(?:open\s+)?windows",
        "tool",
        "desktop.list_windows",
        lambda m: {},
    ),
    _rule(
        "undo",
        r"undo(?:\s+the\s+last\s+(?:file\s+)?change)?",
        "tool",
        "workspace.undo",
        lambda m: {},
    ),
    _rule(
        "summarise_file",
        rf"(?:summari[sz]e|sum up)\s+(?:the\s+)?file\s+{_PATH}",
        "fast_model",
        "workspace.read",
    ),
    _rule(
        "summarise_page",
        r"(?:summari[sz]e|sum up|describe)\s+(?:this|the)\s+page",
        "fast_model",
        "browser.get_page_state",
    ),
)


@dataclass(frozen=True)
class FastMatch:
    rule: str
    kind: Kind
    tool: str | None
    arguments: dict[str, JsonValue]


@dataclass(frozen=True)
class Classification:
    match: FastMatch | None
    reason: str  # matched, no_rule, not_simple, ambiguous, tool_unavailable


def _compound(text: str) -> bool:
    return any(marker in text.casefold() for marker in (" and ", " then ", ";"))


def classify(command: str, tools: Collection[str]) -> Classification:
    text = command.strip()
    if (
        not text
        or len(text) > MAX_COMMAND_CHARS
        or _compound(command)
        or any(ord(c) < 32 or ord(c) == 127 for c in text)
    ):
        return Classification(None, "not_simple")
    found = [(rule, m) for rule in RULES if (m := rule.pattern.fullmatch(text)) is not None]
    if not found:
        return Classification(None, "no_rule")
    if len(found) > 1:
        return Classification(None, "ambiguous")
    rule, match = found[0]
    if rule.tool is not None and rule.tool not in tools:
        return Classification(None, "tool_unavailable")
    arguments: dict[str, JsonValue] = rule.build(match) if rule.kind == "tool" else {}
    return Classification(FastMatch(rule.name, rule.kind, rule.tool, arguments), "matched")


def fast_config(base: RuntimeConfig | None, machine_left: float | None = None) -> RuntimeConfig:
    """Enough iterations for the call and the finish; no model reads these instructions."""
    base = base or RuntimeConfig()
    timeout = base.timeout_seconds
    if machine_left is not None:
        timeout = max(0.001, min(timeout, machine_left))
    return RuntimeConfig(
        max_iterations=FAST_ITERATIONS,
        timeout_seconds=timeout,
        max_failures=base.max_failures,
        max_input_bytes=base.max_input_bytes,
        persona="",
    )


def _clip(text: str, limit: int = ANSWER_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _quoted(value: Any, limit: int = 120) -> str:
    return json.dumps(str(value)[:limit], ensure_ascii=False)


def answer(tool: str, arguments: dict[str, JsonValue], data: dict[str, Any]) -> str:
    """The finish text, written by trusted code from the typed result. Page, file and app text
    appears only as quoted data or as the file's own text for a read."""
    if tool == "browser.navigate":
        url = _quoted(data.get("url", arguments.get("url", "")), 300)
        return f"Opened {url} (title {_quoted(data.get('title', ''))})."
    if tool == "workspace.list":
        entries = data.get("entries")
        rows = entries if isinstance(entries, list) else []
        names = [
            f"{_quoted(e.get('path', ''))} ({e.get('kind', 'entry')})"
            for e in rows
            if isinstance(e, dict)
        ]
        where = _quoted(data.get("path", arguments.get("path", ".")))
        more = "" if data.get("complete", True) else " The list is not complete."
        return _clip(f"{len(names)} entries in {where}: " + ", ".join(names) + "." + more)
    if tool == "workspace.find":
        found = data.get("found")
        rows = [r for r in found if isinstance(r, dict)] if isinstance(found, list) else []
        words = _quoted(data.get("words", arguments.get("words", "")))
        if not rows:
            if not data.get("complete", True):
                return f"I found no file with {words}, but I could not look into every file here."
            return (
                f"No file here has {words} in its name or text. If you did not mean a file, say "
                "where to look, for example: on the web."
            )
        lines = [
            _quoted(r.get("path", "")) + (f": {_quoted(r['line'], 200)}" if r.get("line") else "")
            for r in rows
        ]
        more = "" if data.get("complete", True) else "\nThere may be more; I stopped looking."
        return _clip(f"{len(rows)} found for {words}:\n" + "\n".join(lines) + more)
    if tool == "workspace.read":
        text = data.get("text")
        body = text if isinstance(text, str) else ""
        cut = " [shortened]" if data.get("truncated") else ""
        return _clip(f"{_quoted(data.get('path', arguments.get('path', '')))}:\n{body}{cut}")
    if tool == "desktop.launch_app":
        return f"Launched {_quoted(arguments.get('app', ''))}."
    if tool == "desktop.list_windows":
        windows = data.get("windows")
        count = len(windows) if isinstance(windows, list) else 0
        rows = windows if isinstance(windows, list) else []
        titles = [_quoted(w.get("title", ""), 80) for w in rows if isinstance(w, dict)]
        return _clip(f"{count} open windows." + "".join(f"\n{t}" for t in titles))
    if tool == "desktop.focus_window":
        return "It is in front now."
    if tool == "workspace.undo":
        return "Undid the last file change."
    return f"Done: {tool}."


class FastPathProvider:
    def __init__(self, match: FastMatch):
        if match.kind != "tool" or match.tool is None:
            raise ValueError("Only a direct-tool match runs on the fast path")
        self.match = match
        self._proposed = False
        self._done = False
        self.real_model_calls = 0  # Never changes: nothing here calls a model.

    async def generate(self, request: GenerationRequest) -> Generation:
        return Generation(
            data=self._decide(request),
            usage=Usage(
                provider="fast_path",
                model_calls=0,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
            ),
        )

    def _decide(self, request: GenerationRequest) -> JsonObject:
        tool = self.match.tool
        assert tool is not None
        if self._done:
            return self._fail("The fast path has nothing more to do")
        if not self._proposed:
            self._proposed = True
            return {"kind": "tool", "call": {"name": tool, "arguments": dict(self.match.arguments)}}
        self._done = True
        raw = request.context.get("observations")
        observations = [o for o in raw if isinstance(o, dict)] if isinstance(raw, list) else []
        last = observations[-1] if observations else None
        if last is None or last.get("tool") != tool:
            return self._fail(f"I lost track of the {tool} step, so I stopped")
        error = last.get("error")
        if isinstance(error, dict):
            code = str(error.get("code", "error"))
            code = code if _CODE.fullmatch(code) else "error"
            if code == "approval_denied":
                return self._fail(f"You declined the {tool} step, so I stopped. Nothing ran")
            return self._fail(f"The {tool} step did not work ({code}); I stopped")
        data = last.get("data")
        raw_ids = request.context.get("available_evidence_call_ids")
        ids = [i for i in raw_ids if isinstance(i, str)] if isinstance(raw_ids, list) else []
        call_id = last.get("call_id")
        evidence: list[JsonValue] = [call_id] if isinstance(call_id, str) and call_id in ids else []
        return {
            "kind": "finish",
            "result": answer(tool, self.match.arguments, data if isinstance(data, dict) else {}),
            "evidence_call_ids": evidence,
        }

    @staticmethod
    def _fail(reason: str) -> JsonObject:
        return {"kind": "fail", "reason": reason}
