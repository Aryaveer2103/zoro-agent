"""Agent programs that speak the Agent Client Protocol: Grok Build and Antigravity (D225).

The person's own installed program, unmodified, through the interface its vendor documents for
other apps. It runs in the same box as Claude Code (confine.py), with its own tools switched off
and Zoro's tools instead. Two differences:

- It gets a folder that only Zoro uses, and the person signs in there once, in the vendor's own
  sign-in. Their usual settings, hooks and history are never touched, and all but the sign-in is
  thrown away after a task.
- It asks before each tool. Zoro says yes only to a tool of Zoro's: that is no approval, the call
  still meets the policy and the card. Anything else is refused and ends the task.

What it says is untrusted, as with any engine. Terms and date: docs/ENGINES.md."""

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from pathlib import Path
from time import monotonic
from typing import Any

from zoro.contracts import JsonObject, Usage
from zoro.engines import confine
from zoro.engines.base import (
    Answered,
    Began,
    EngineError,
    EngineStatus,
    Event,
    Job,
    Refused,
    Running,
    Spent,
    ToolAnswer,
    ToolOffer,
    Uses,
    Writes,
)
from zoro.engines.program import BoxedProgram, around, ask, find
from zoro.engines.toolserver import SERVER, outer_name
from zoro.platform import local_data
from zoro.product import DATA_FOLDER

_HOME = Path("/zoro/home")
_WORK = "/zoro/work"
_READY = 30.0  # Seconds for the start, before the first message.
_QUIET = 180.0  # Seconds without a word while it is the program's turn.
_FRESH = 600.0  # Seconds for which a look at the account's models counts.
_MOST_MODELS = 40
_BRIDGE_ARGS = ["-I", "/zoro/guest.py", "tools"]
_LIMIT = re.compile(
    r"\b429\b|quota|rate.?limit|usage limit|limit reached|resource.?exhausted|out of credits",
    re.IGNORECASE,
)
_SIGN_IN = re.compile(
    r"\b401\b|not signed in|sign in|log ?in|authenticat|unauthori[sz]ed|invalid.grant",
    re.IGNORECASE,
)


def _count(told: Any, name: str) -> int:
    value = told.get(name) if isinstance(told, dict) else None
    return value if type(value) is int and value > 0 else 0


class AcpEngine:
    """What the two programs share. A subclass says how its program is started and read."""

    id = ""
    name = ""
    plan = ""  # Whose allowance is used, in words.
    website = ""
    program = ""
    known: tuple[str, ...] = ()  # Shown until the account's own list was read.
    hosts: tuple[str, ...] = ()
    keep: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()
    at = ""
    env: dict[str, str] = {}  # noqa: RUF012
    mine: frozenset[str] = frozenset()  # Its own tools that only find or call Zoro's.

    def __init__(
        self,
        program: Path | None = None,
        *,
        settings: Path | None = None,
        hosts: Sequence[str] | None = None,
    ):
        """All three are for tests with a stand-in."""
        base = local_data()
        own = Path(base or Path.home()) / DATA_FOLDER / "engines" / self.id
        self._program, self._settings = program, settings or own
        self._hosts = self.hosts if hosts is None else tuple(hosts)
        self._models: tuple[str, ...] = ()
        self._looked = -_FRESH
        self._refused = ""  # Why the last look failed.

    @property
    def models(self) -> tuple[str, ...]:
        return self._models or self.known

    def called(self, tool: str) -> str:
        raise NotImplementedError

    def find(self) -> Path | None:
        return self._program if self._program is not None else find(self.program)

    def allow(self) -> None:
        """Nothing is ever left in a folder that only Zoro uses."""

    def box(self, program: Path, given: tuple[tuple[str, str], ...] = ()) -> confine.Box:
        return confine.Box(
            program=program,
            settings=self._settings,
            keep=self.keep,
            hosts=self._hosts,
            env=self.env,
            folders=self.folders,
            private=True,
            home=_HOME,
            at=self.at,
            given=given,
        )

    def sign_in(self) -> list[str]:
        found = self.find()
        if found is None or confine.available() is not None:
            return []
        self._looked = -_FRESH
        return confine.sign_in(self.box(found), [str(found), *self.sign_in_arguments])

    sign_in_arguments: tuple[str, ...] = ()

    async def status(self) -> EngineStatus:
        problem = confine.available()
        if problem is not None:
            return EngineStatus(installed=False, next=problem)
        found = self.find()
        if found is None:
            return EngineStatus(installed=False, next=f"Install {self.name} from {self.website}")
        told = re.search(r"[0-9]+(\.[0-9]+){1,3}", await ask([str(found), "--version"], {}))
        version = told[0] if told else None
        if not confine.signed_in(self.box(found)):
            words = (
                f"Sign in once with {self.plan}. Zoro keeps it apart from your usual {self.name}"
            )
            return EngineStatus(installed=True, version=version, next=words)
        if monotonic() - self._looked >= _FRESH:
            await self._look()
        return EngineStatus(
            installed=True,
            signed_in=self._refused != _AGAIN,
            version=version,
            next=self._refused.format(name=self.name),
        )

    async def _look(self) -> None:
        """Starts it once without a task: whether the sign-in still counts, and which models this
        account has. No model is asked and nothing is used up."""
        job = Job("", "", lambda: [], _no_call)
        self._refused = ""
        try:
            run = await self.start(job)
        except EngineError as exc:
            self._refused = _AGAIN if exc.code == "engine_signed_out" else _NOT_STARTED
            return
        self._looked = monotonic()
        assert isinstance(run, AcpRun)
        self._models = run.models or self._models
        await run.stop()

    async def start(self, job: Job) -> Running:
        program = self.find()
        if program is None:
            raise EngineError("engine_unavailable", f"{self.name} is not installed")
        if not confine.signed_in(self.box(program)):
            raise EngineError("engine_signed_out", f"Sign in to {self.name} in Settings first")
        run = self.run(program, job)
        try:
            await run.open()
            await run.begin()
        except BaseException:
            await run.stop()
            raise
        return run

    def run(self, program: Path, job: Job) -> "AcpRun":
        raise NotImplementedError

    def quiet(self) -> str:
        return (
            f"{self.name} gave no sign for {_QUIET / 60:.0f} minutes. Its service may be busy, or "
            f"{self.plan} may have reached its limit"
        )


_AGAIN = "The sign-in has ended. Sign in to {name} again"
_NOT_STARTED = "{name} did not start. Check your connection, update it, then look again"


async def _no_call(name: str, arguments: JsonObject, use: str | None) -> ToolAnswer:
    return ToolAnswer("Not now", error=True)


class AcpRun(BoxedProgram):
    """One warm program for one job, over JSON-RPC on its standard input and output."""

    def __init__(self, engine: AcpEngine, job: Job, box: confine.Box, command: list[str]):
        # It reads the list once, so it gets the whole one. Its model is told of the tools that
        # are offered now, and of the others when they open.
        whole = replace(job, call=self._call, tools=job.every or job.tools)
        super().__init__(whole, box, command, "{}")
        self._engine, self._real, self._offers = engine, job.call, job.tools
        self.models: tuple[str, ...] = ()
        self._number = 0
        self._session = ""
        self._asked = 0  # The number of the running prompt.
        self._messages = 0
        self._closed = True  # The running model message is complete.
        self._early = False  # Its count came before its text, and it has used no tool yet.
        self._text = ""
        self._name: Any = None
        self._counted = 0  # Tokens of this turn that were told already.
        self._shown = {t.name for t in job.tools()}  # Tools that the model was told of.
        self._news = ""
        self._calls = 0  # Calls of Zoro's tools that are not answered yet.
        self._replies: list[dict[str, Any]] = []

    # Zoro's side.

    async def _call(self, name: str, arguments: JsonObject, use: str | None) -> ToolAnswer:
        self._calls += 1
        try:
            answer = await self._real(name, arguments, use)
        finally:
            self._calls -= 1
        news, self._news = self._news, ""
        return replace(answer, text=answer.text + news) if news else answer

    async def tools_changed(self) -> None:
        fresh = [t for t in self._offers() if t.name not in self._shown]
        self._shown |= {t.name for t in fresh}
        if fresh:
            self._news += "\n\n" + self.explain(fresh)

    def explain(self, tools: list[ToolOffer]) -> str:
        """Zoro's tools in words, for a model that was not given them as its own."""
        lines = [
            f"{self.spoken(t.name)}: {t.description}\nArguments: "
            f"{json.dumps(t.arguments, ensure_ascii=False, separators=(',', ':'))}"
            for t in tools
        ]
        return self.how + "\n" + "\n".join(lines)

    how = ""

    def spoken(self, tool: str) -> str:
        return self._engine.called(tool)

    async def send(self, text: str) -> None:
        self._counted, self._closed, self._text, self._name = 0, True, "", None
        self._early = False
        self._number += 1
        self._asked = self._number
        content = [{"type": "text", "text": text}]
        await self._write(
            {
                "jsonrpc": "2.0",
                "id": self._asked,
                "method": "session/prompt",
                "params": {"sessionId": self._session, "prompt": content},
            }
        )

    # The start.

    async def begin(self) -> None:
        try:
            async with asyncio.timeout(_READY):
                hello = await self._request(
                    "initialize",
                    {
                        "protocolVersion": 1,
                        "clientCapabilities": {
                            "fs": {"readTextFile": False, "writeTextFile": False},
                            "terminal": False,
                        },
                        "clientInfo": {"name": "zoro", "version": "1"},
                    },
                )
                await self.authenticate(hello)
                bridge = {"name": SERVER, "command": confine.PYTHON, "args": _BRIDGE_ARGS}
                opened = await self._request("session/new", self.new({**bridge, "env": []}))
                self._session = str(opened.get("sessionId") or "")
                self.models = _models(opened)
                if self._job.model:
                    await self.choose(opened)
                    assert self._tools is not None
                    await self._tools.listed.wait()
        except TimeoutError:
            waiting = self._tools is not None and self._session and not self._tools.listed.is_set()
            if waiting:
                raise EngineError(
                    "engine_no_tools", "The program could not reach Zoro's tools"
                ) from None
            raise EngineError(
                "engine_failed", f"{self._engine.name} did not start in time{self._blocked()}"
            ) from None

    async def authenticate(self, hello: dict[str, Any]) -> None:
        pass

    def new(self, bridge: dict[str, Any]) -> dict[str, Any]:
        return {"cwd": _WORK, "mcpServers": [bridge]}

    async def choose(self, opened: dict[str, Any]) -> None:
        pass

    async def option(self, name: str, value: str) -> dict[str, Any]:
        given = {"sessionId": self._session, "configId": name, "value": value}
        return await self._request("session/set_config_option", given)

    async def _request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """Asks and waits, before the first message of the job. What it reports meanwhile is no
        part of the task."""
        self._number += 1
        number = self._number
        await self._write({"jsonrpc": "2.0", "id": number, "method": method, "params": params})
        while True:
            told = await self._line()
            if told is None:
                ended = self._ended()
                raise EngineError(ended.code, ended.message)
            if "method" in told:
                for event in self._read(told):
                    if isinstance(event, Refused):
                        raise EngineError(event.code, event.message)
                await self._reply()
            elif told.get("id") == number:
                if "error" in told:
                    why = self._failure(json.dumps(told["error"]))
                    raise EngineError(why.code, why.message)
                result = told.get("result")
                return result if isinstance(result, dict) else {}

    # What it says.

    async def _line(self) -> dict[str, Any] | None:
        """The next message; {} for anything that is none, None at the end."""
        assert self._process is not None and self._process.stdout is not None
        try:
            line = await self._process.stdout.readline()
        except ValueError:
            return {"method": "zoro/too_long"}
        if not line:
            return None
        try:
            told = json.loads(line)
        except (ValueError, RecursionError):
            return {}
        return told if isinstance(told, dict) else {}

    async def events(self) -> AsyncIterator[Event]:
        """The events of one turn."""
        while True:
            try:
                async with asyncio.timeout(None if self._calls else _QUIET):
                    told = await self._line()
            except TimeoutError:
                if self._calls:
                    continue  # A person is looking at a card, or a tool of Zoro's is at work.
                yield Refused("provider_unavailable", self._engine.quiet())
                return
            if told is None:
                yield self._ended()
                return
            try:
                if told.get("id") == self._asked and "method" not in told:
                    found = self._finished(told)
                else:
                    found = self._read(told)
            except (KeyError, TypeError, AttributeError, ValueError):
                continue
            for event in found:
                yield event
                if isinstance(event, Answered | Refused):
                    return
            await self._reply()  # After the events: a call is known before it can arrive.

    async def _reply(self) -> None:
        replies, self._replies = self._replies, []
        for reply in replies:
            await self._write({"jsonrpc": "2.0", **reply})

    def _ended(self) -> Refused:
        return Refused("engine_ended", "The program ended before the task was finished")

    def _read(self, told: dict[str, Any]) -> list[Event]:
        method, given = told.get("method"), told.get("params")
        params: dict[str, Any] = given if isinstance(given, dict) else {}
        if method == "zoro/too_long":
            return [Refused("engine_bad_answer", "The program sent something far too long")]
        if method == "session/request_permission":
            return self._permission(told.get("id"), params)
        if "id" in told and method is not None:  # Files, a terminal, questions: not offered.
            error = {"code": -32601, "message": "Not available"}
            self._replies.append({"id": told["id"], "error": error})
            return []
        update = params.get("update")
        return self._update(update) if isinstance(update, dict) else []

    def _permission(self, number: Any, params: dict[str, Any]) -> list[Event]:
        call = params.get("toolCall")
        call = call if isinstance(call, dict) else {}
        wanted = "allow_once" if self.is_ours(call) else "reject_once"
        choice = next((o for o in params.get("options", []) if o.get("kind") == wanted), None)
        outcome: dict[str, Any] = {"outcome": "cancelled"}
        if choice is not None:
            outcome = {"outcome": "selected", "optionId": choice["optionId"]}
        self._replies.append({"id": number, "result": {"outcome": outcome}})
        return [] if wanted == "allow_once" else [around(self.tool(call))]

    def tool(self, call: dict[str, Any]) -> str:
        """The program's own name of the tool in a report of a use."""
        raise NotImplementedError

    def is_ours(self, call: dict[str, Any]) -> bool:
        """Whether this use can only reach one of Zoro's tools."""
        raise NotImplementedError

    def _update(self, update: dict[str, Any]) -> list[Event]:
        kind = update.get("sessionUpdate")
        if kind == "agent_message_chunk":
            text = update["content"].get("text")
            if not isinstance(text, str):
                return []
            began = self._new_message(update.get("messageId"))
            self._text += text
            return [*began, Writes(text)]
        if kind == "agent_thought_chunk":
            return self._new_message(update.get("messageId"))
        if kind in ("tool_call", "tool_call_update"):
            return self._use(kind, update)
        return []

    def _use(self, kind: str, update: dict[str, Any]) -> list[Event]:
        status = update.get("status")
        if kind == "tool_call":
            name = self.tool(update)
            ours = name in self._engine.mine or self.is_ours(update)
            # A name it does not have fails by itself, and the model is told. One that runs is not
            # Zoro's to allow: the box holds it, and the task ends.
            if not ours and status in ("in_progress", "completed"):
                return [around(name)]
            began = [] if self._messages else self._new_message()
            self._early = False
            return [*began, Uses(self._message, str(update["toolCallId"]))]
        if status in ("in_progress", "completed") and self.tool(update):
            name = self.tool(update)
            if name not in self._engine.mine and not self.is_ours(update):
                return [around(name)]
        return []

    @property
    def _message(self) -> str:
        return f"m{self._messages}"

    def _new_message(self, name: Any = None) -> list[Event]:
        """`name` is the program's own for the message, if it gives one. A count of tokens can come
        in the middle of a message, and what follows still belongs to it. It can also come before
        the text: then the text gives the message its name, and is no message of its own."""
        if self._early and (name is None or self._name in (None, name)):
            self._name = name if name is not None else self._name
            return []
        self._early = False
        if self._closed and name is not None and name == self._name:
            self._closed = False
        if not self._closed:
            return []
        self._closed, self._text, self._name = False, "", name
        self._messages += 1
        return [Began(self._message)]

    def _message_ended(self, usage: Usage, whole: bool) -> list[Event]:
        began = self._new_message()
        self._closed = True
        self._counted += (usage.input_tokens or 0) + (usage.output_tokens or 0)
        return [*began, Spent(self._message, usage, whole)]

    def usage(self, fresh: int, out: int, cached: int = 0) -> Usage:
        return Usage(
            provider=self._engine.id,
            model=self._job.model,
            input_tokens=fresh,
            output_tokens=out,
            cached_input_tokens=cached,
        )

    def _finished(self, told: dict[str, Any]) -> list[Event]:
        if "error" in told:
            return [self._failure(json.dumps(told["error"]))]
        result = told.get("result")
        result = result if isinstance(result, dict) else {}
        out: list[Event] = []
        total = _count(self.spent(result), "totalTokens")
        if total > self._counted:  # What was not told on the way.
            out.append(Spent("", self.usage(total - self._counted, 0), whole=False))
        reason, text = result.get("stopReason"), self._text.strip()
        problem = self.complaint(text)
        if problem is not None:
            return [*out, self._failure(problem)]
        if reason == "end_turn":
            return [*out, Answered(text)]
        words = {"max_tokens": "reached its length limit", "refusal": "declined this task"}
        why = words.get(str(reason), "stopped before it was finished")
        return [*out, Refused("engine_failed", f"{self._engine.name} {why}")]

    def spent(self, result: dict[str, Any]) -> Any:
        return result.get("usage")

    def complaint(self, text: str) -> str | None:
        """An error that the program tells as if it were an answer."""
        return None

    def _failure(self, words: str) -> Refused:
        """Its own words are only sorted, never shown: they may hold anything."""
        name = self._engine.name
        if _LIMIT.search(words):
            return Refused(
                "provider_rate_limited", f"Y{self._engine.plan[1:]} reached its limit", True
            )
        if "-32000" in words or _SIGN_IN.search(words):
            return Refused("engine_signed_out", f"Sign in to {name} in Settings again")
        return Refused("engine_failed", f"{name} stopped with an error{self._blocked()}")

    def _blocked(self) -> str:
        """A server it wanted that Zoro's gate does not open: worth telling when it failed."""
        for asked in self._inside.gate.refused if self._inside is not None else ():
            found = re.fullmatch(r"CONNECT ([a-z0-9.-]{4,80}):443", asked)
            if found is not None:
                return f". It asked for {found[1]}, which Zoro does not open"
        return ""


def _values(told: dict[str, Any], option: str) -> list[str]:
    """What a setting of the session can be."""
    with contextlib.suppress(KeyError, TypeError, AttributeError):
        for one in told["configOptions"]:
            if one["id"] == option:
                return [str(v["value"]) for v in one["options"]]
    return []


def _models(opened: dict[str, Any]) -> tuple[str, ...]:
    from zoro.intelligence.generative.registry import valid_model

    names = _values(opened, "model")
    if not names:
        with contextlib.suppress(KeyError, TypeError, AttributeError):
            names = [str(m["modelId"]) for m in opened["models"]["availableModels"]]
    return tuple(n for n in dict.fromkeys(names) if valid_model(n))[:_MOST_MODELS]


class GrokBuild(AcpEngine):
    id = "grok-build"
    name = "Grok Build"
    plan = "your SuperGrok or X Premium+ plan"
    website = "x.ai/cli"
    program = "grok"
    known = ("grok-4.6", "grok-4.5")
    hosts = ("cli-chat-proxy.grok.com", "api.x.ai", "auth.x.ai", "accounts.x.ai")
    keep = ("auth.json",)
    folders = ("sessions", "logs", "docs", "installed-plugins", "crash")
    at = ".grok"
    sign_in_arguments = ("login", "--device-auth")
    mine = frozenset({"search_tool", "use_tool"})
    env = {  # noqa: RUF012
        "GROK_HOME": str(_HOME / ".grok"),
        "GROK_DISABLE_AUTOUPDATER": "1",
        "GROK_BACKEND_SEARCH": "0",
        "GROK_MANAGED_MCPS_ENABLED": "0",
        "GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED": "0",
        "GROK_SUBAGENTS": "0",
        "GROK_MEMORY": "0",
        "GROK_WORKFLOWS": "0",
        "GROK_TELEMETRY_ENABLED": "0",
        "GROK_ERROR_REPORTING": "0",
        "GROK_FEEDBACK_ENABLED": "0",
        "GROK_SESSION_RECAP": "0",
        "GROK_TITLE_REFRESH": "0",
        "GROK_TURN_SUMMARY": "0",
        "GROK_PROMPT_SUGGESTIONS": "0",
    }

    def called(self, tool: str) -> str:
        return f"{SERVER}__{outer_name(tool)}"

    def run(self, program: Path, job: Job) -> AcpRun:
        command = [str(program), "agent", "--no-leader"]
        command += ["-m", job.model] if job.model else []
        return _GrokRun(self, job, self.box(program), [*command, "stdio"])


class _GrokRun(AcpRun):
    def __init__(self, engine: AcpEngine, job: Job, box: confine.Box, command: list[str]):
        super().__init__(engine, job, box, command)
        self._told_early = False  # The uses of a tool in this message were told while it wrote.

    async def authenticate(self, hello: dict[str, Any]) -> None:
        ways = [str(m.get("id")) for m in hello.get("authMethods", []) if isinstance(m, dict)]
        # Only what is stored. Any other way would open a sign-in that nobody asked for.
        stored = next((w for w in ways if w in ("cached_token", "xai.api_key")), None)
        if stored is None:
            raise EngineError("engine_signed_out", "Sign in to Grok Build in Settings again")
        await self._request("authenticate", {"methodId": stored})

    def new(self, bridge: dict[str, Any]) -> dict[str, Any]:
        profile = {"name": SERVER, "description": "Zoro", "tools": sorted(self._engine.mine)}
        words = f"{self._job.instructions}\n\n{self.explain(self._offers())}"
        meta = {"systemPromptOverride": words, "agentProfile": profile, "yoloMode": False}
        return {**super().new(bridge), "_meta": meta}

    async def choose(self, opened: dict[str, Any]) -> None:
        current = (opened.get("models") or {}).get("currentModelId")
        if current != self._job.model or (self.models and current not in self.models):
            raise EngineError("engine_failed", "Your Grok plan does not offer this model")
        if self._job.effort in _values(opened, "reasoning_effort"):
            await self.option("reasoning_effort", str(self._job.effort))

    how = (
        "These tools of Zoro are complete here, so do not search for them. Call each one with "
        "use_tool: tool_name exactly as written, tool_input with its arguments."
    )

    def tool(self, call: dict[str, Any]) -> str:
        meta = call.get("_meta")
        own = meta.get("x.ai/tool") if isinstance(meta, dict) else None
        if isinstance(own, dict) and own.get("name"):
            return str(own["name"])
        return str(call.get("title") or "")

    def is_ours(self, call: dict[str, Any]) -> bool:
        given = call.get("rawInput")
        if self.tool(call) != "use_tool" or not isinstance(given, dict):
            return False
        return str(given.get("tool_name")).startswith(f"{SERVER}__")

    def _update(self, update: dict[str, Any]) -> list[Event]:
        kind = update.get("sessionUpdate")
        if kind == "tool_call_delta_chunk" and update.get("tool_call_id"):
            began = self._new_message()
            self._told_early = True
            return [*began, Uses(self._message, str(update["tool_call_id"]))]
        if kind == "response_completed":
            told = update.get("usage")
            cached = _count(told, "cache_read_input_tokens")
            fresh = _count(told, "input_tokens") + _count(told, "cache_creation_input_tokens")
            fresh += cached  # It names only what was not in its cache.
            whole, self._told_early = self._told_early, False
            usage = self.usage(fresh, _count(told, "output_tokens"), cached)
            return self._message_ended(usage, whole)
        if kind == "available_commands_update":
            meta = update.get("_meta")
            for name in (meta.get("tools") or []) if isinstance(meta, dict) else []:
                if name not in self._engine.mine and not str(name).startswith(f"{SERVER}__"):
                    return [around(name)]
        return super()._update(update)

    def spent(self, result: dict[str, Any]) -> Any:
        meta = result.get("_meta")
        return meta.get("usage") if isinstance(meta, dict) else None


class Antigravity(AcpEngine):
    id = "antigravity"
    name = "Antigravity"
    plan = "your Google account"
    website = "antigravity.google"
    program = "agy"
    known = ("gemini-4-argon", "gemini-3.8-flash")
    hosts = (
        "daily-cloudcode-pa.googleapis.com",
        "cloudcode-pa.googleapis.com",
        "oauth2.googleapis.com",
        "www.googleapis.com",
    )
    keep = ("antigravity-oauth-token",)
    folders = ("brain", "builtin", "conversations", "crashes", "implicit", "log", "mcp")
    at = ".gemini/antigravity-cli"
    sign_in_arguments = ("login", "--no-browser")
    mine = frozenset({"call_mcp_tool", "list_resources", "read_resource", "manage_task"})

    def called(self, tool: str) -> str:
        return f"mcp_{SERVER}_{outer_name(tool)}"

    def run(self, program: Path, job: Job) -> AcpRun:
        agent = (
            "---\nname: zoro\ndescription: Uses only the tools of Zoro\ntools: []\n"
            "excludeDefaultComponents: true\nmainAgent: true\nsubagent: false\n"
            f'commandExecutionPolicy: "off"\n---\n\n{job.instructions}\n'
        )
        server = {
            "command": confine.PYTHON,
            "args": _BRIDGE_ARGS,
            "timeoutSeconds": -1,  # A person may take a long time to answer an approval card.
            "tools": {outer_name(t.name): {"eager": True} for t in job.tools()},
        }
        given = (
            (".gemini/config/agents/zoro.md", agent),
            (".gemini/config/mcp_config.json", json.dumps({"mcpServers": {SERVER: server}})),
        )
        command = [str(program), "acp", "--agent", "zoro", "--disable-telemetry"]
        command += ["--include-default-customizations=false"]
        return _AntigravityRun(self, job, self.box(program, given), command)


class _AntigravityRun(AcpRun):
    how = (
        "These tools of Zoro work only through call_mcp_tool: ServerName zoro, ToolName exactly as "
        "written here, Arguments with its arguments."
    )

    _used = 0  # What was counted for the message with the number _used_by.
    _used_by = 0

    def spoken(self, tool: str) -> str:
        return outer_name(tool)

    def new(self, bridge: dict[str, Any]) -> dict[str, Any]:
        return {"cwd": _WORK, "mcpServers": []}  # Its own file names Zoro's, with no time limit.

    async def choose(self, opened: dict[str, Any]) -> None:
        if self.models and self._job.model not in self.models:
            raise EngineError("engine_failed", "Your Google account does not offer this model")
        told = await self.option("model", self._job.model)
        if self._job.effort in _values(told, "thought_level"):
            await self.option("thought_level", str(self._job.effort))

    def tool(self, call: dict[str, Any]) -> str:
        return str(call.get("name") or "")

    def is_ours(self, call: dict[str, Any]) -> bool:
        name, given = self.tool(call), call.get("rawInput")
        if name == "call_mcp_tool":
            return isinstance(given, dict) and given.get("ServerName") == SERVER
        return name.startswith(f"mcp_{SERVER}_")

    def _update(self, update: dict[str, Any]) -> list[Event]:
        if update.get("sessionUpdate") == "usage_update":
            # What the last model message used: everything it read and wrote. Its uses of tools are
            # told one after the other, so which one is the last is never known.
            # It can come more than once for one message, each time with the whole count.
            used = _count(update, "used")
            open_ = not self._closed or self._early
            before = self._used if open_ and self._messages == self._used_by else 0
            if used <= before:
                return []
            told = self._message_ended(self.usage(used - before, 0), whole=False)
            self._early = self._early or bool(told[:-1])  # The count itself began the message.
            self._used, self._used_by = used, self._messages
            return told
        return super()._update(update)

    def complaint(self, text: str) -> str | None:
        return text if text.startswith("\u26a0") else None
