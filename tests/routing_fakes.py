"""Doubles for the Phase 9 routing tests: fake tools under the real tool names, scripted model
providers that record every request, and a fake model hub. No model, network or device."""

import asyncio
import json

from pydantic import Field

from zoro.contracts import Model, Usage
from zoro.intelligence.generative.base import Generation, ProviderError
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, Tool
from zoro.tools.registry import ToolRegistry


class UrlArgs(Model):
    url: str = Field(min_length=1)


class PathArgs(Model):
    path: str = Field(default=".", min_length=1)


class AppArgs(Model):
    app: str = Field(min_length=1, max_length=40)


class NoArgs(Model):
    pass


class PageResult(Model):
    url: str
    title: str
    text: str = ""


class Entry(Model):
    path: str
    kind: str


class ListResult(Model):
    path: str
    entries: list[Entry]
    complete: bool = True


class ReadResult(Model):
    path: str
    text: str
    truncated: bool = False


class Done(Model):
    status: str = "ok"


class WindowsResult(Model):
    windows: list[dict[str, str]] = Field(default_factory=list)


def tools(effects, *, page_text="Example page", file_text="hello from notes"):
    """Fake tools with the names the fast path maps to. Every effect is appended to `effects`."""

    async def navigate(args):
        effects.append(("browser.navigate", args.url))
        return PageResult(url=args.url, title="Example", text=page_text)

    async def page_state(args):
        effects.append(("browser.get_page_state", ""))
        return PageResult(url="https://example.com/", title="Example", text=page_text)

    async def listing(args):
        effects.append(("workspace.list", args.path))
        return ListResult(path=args.path, entries=[Entry(path="notes.txt", kind="file")])

    async def read(args):
        effects.append(("workspace.read", args.path))
        return ReadResult(path=args.path, text=file_text)

    async def launch(args):
        effects.append(("desktop.launch_app", args.app))
        return Done()

    async def windows(args):
        effects.append(("desktop.list_windows", ""))
        return WindowsResult(windows=[{"title": "Notepad"}])

    async def undo(args):
        effects.append(("workspace.undo", ""))
        return Done(status="undone")

    async def create(args):
        effects.append(("workspace.create", args.path))
        return Done()

    return [
        Tool("browser.navigate", "open", UrlArgs, PageResult, ActionRisk.READ, navigate),
        Tool("browser.get_page_state", "page", NoArgs, PageResult, ActionRisk.READ, page_state),
        Tool("workspace.list", "list", PathArgs, ListResult, ActionRisk.READ, listing),
        Tool("workspace.read", "read", PathArgs, ReadResult, ActionRisk.READ, read),
        Tool(
            "desktop.launch_app",
            "launch",
            AppArgs,
            Done,
            ActionRisk.LOCAL_WRITE,
            launch,
            lambda a: ApprovalDisplay((("App", a.app),), "Opens the app"),
        ),
        Tool("desktop.list_windows", "windows", NoArgs, WindowsResult, ActionRisk.READ, windows),
        Tool(
            "workspace.undo",
            "undo",
            NoArgs,
            Done,
            ActionRisk.LOCAL_WRITE,
            undo,
            lambda a: ApprovalDisplay((("Steps", "1"),), "Reverses the last file change"),
        ),
        Tool(
            "workspace.create",
            "create",
            PathArgs,
            Done,
            ActionRisk.LOCAL_WRITE,
            create,
            lambda a: ApprovalDisplay((("Path", a.path), ("Bytes", "1")), "Creates a file"),
        ),
    ]


def registry(effects, **kwargs):
    reg = ToolRegistry()
    for tool in tools(effects, **kwargs):
        reg.register(tool)
    return reg


def act(name, **arguments):
    return {"kind": "tool", "call": {"name": name, "arguments": arguments}}


def finish(text="done", ids=()):
    return {"kind": "finish", "result": text, "evidence_call_ids": list(ids)}


class Recorder:
    """A scripted model that records every request (as canonical JSON) and its usage."""

    def __init__(
        self,
        *steps,
        name="fake:model",
        tokens=(10, 5),
        cost=None,
        delay=0.0,
        error=None,
        bounds_output=True,
    ):
        self.steps = list(steps)
        self.bounds_output = bounds_output  # Honours each request's max_output_tokens.
        self.name = name
        self.tokens = tokens
        self.cost = cost
        self.delay = delay
        self.error = error
        self.requests = []
        self.limits = []  # max_output_tokens of every request, in order.
        self.calls = 0
        self.started = asyncio.Event()

    async def generate(self, request):
        self.calls += 1
        self.limits.append(request.max_output_tokens)
        self.requests.append(
            json.dumps(
                {"instructions": request.instructions, "context": request.context},
                sort_keys=True,
            )
        )
        self.started.set()
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise ProviderError(self.error, "scripted failure")
        data = self.steps.pop(0) if self.steps else {"kind": "fail", "reason": "script ended"}
        provider, _, model = self.name.partition(":")
        inp, out = self.tokens if self.tokens is not None else (None, None)
        return Generation(
            data=data,
            usage=Usage(
                provider=provider,
                model=model or None,
                input_tokens=inp,
                output_tokens=out,
                cost_usd=self.cost,
            ),
        )


class FakeHub:
    """The parts of ModelHub the router uses: choices, availability and a provider per choice."""

    def __init__(self, models, selected="fake:default"):
        self.models = dict(models)  # choice id -> provider (None = no key stored)
        self.selected = selected
        self.built = []

    def view(self):
        return {"selected": self.selected, "choices": [{"id": c} for c in self.models]}

    def available(self, choice_id):
        return self.models.get(choice_id) is not None

    async def provider_for(self, choice_id):
        provider = self.models.get(choice_id)
        if provider is None:
            raise ValueError("No key stored; use zoro-models add for this provider")
        self.built.append(choice_id)
        return provider
