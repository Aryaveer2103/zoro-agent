"""Registered READ tools bind observation budgeting to the exact prepared call ID."""

import hashlib
import json
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from zoro.agent.context import input_bytes
from zoro.agent.runtime import UNSUPPORTED_EVIDENCE_FEEDBACK, RuntimeConfig
from zoro.agent.state import MEMORY_RECALL_ID
from zoro.intelligence.generative.base import (
    Generation,
    GenerationRequest,
    GenerativeModelProvider,
    ProviderError,
)
from zoro.platform import System, current
from zoro.policy.risk import ActionRisk
from zoro.tools.base import (
    ApprovalDisplay,
    PreparedCall,
    ToolCall,
    ToolError,
    ToolSpec,
    lean_schema,
    whole,
)
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.contracts import (
    _DIRECTION,
    MAX_OBSERVATION_BYTES,
    WorkspaceCreateArgs,
    WorkspaceCreateResult,
    WorkspaceFindArgs,
    WorkspaceFindResult,
    WorkspaceListArgs,
    WorkspaceListResult,
    WorkspaceReadArgs,
    WorkspaceReadResult,
)
from zoro.tools.workspace.freshness import ReadFiles
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability


def _evidence_reserve(max_iterations: int) -> int:
    # Mirror the runtime's largest feedback and trusted UUID-hex call IDs using
    # the same JSON serialization as context.input_bytes (including escaping).
    feedback = UNSUPPORTED_EVIDENCE_FEEDBACK
    return (
        len(json.dumps(["f" * 32] * max_iterations).encode("utf-8"))
        - len(b"[]")
        + (len(json.dumps(feedback).encode("utf-8")) - len(b"null"))
    )


# Fixed headroom for iteration/counter growth and historical admission compatibility.
# Default input 24,000 - observation 11,000 - margin - actual evidence = 8,000.
ADMISSION_MARGIN_BYTES = 4410


def _first_look(observation: object) -> bool:
    return isinstance(observation, dict) and observation.get("tool") == "desktop.observe"


class WorkspaceAdmissionProvider:
    """Validate the actual first prefix before delegating any model call; never alter it."""

    def __init__(self, provider: GenerativeModelProvider, config: RuntimeConfig | None = None):
        self.provider = provider
        self.admitted = False
        config = config or RuntimeConfig()
        self.evidence_reserve_bytes = _evidence_reserve(config.max_iterations)
        self.prefix_limit_bytes = (
            config.max_input_bytes - MAX_OBSERVATION_BYTES - ADMISSION_MARGIN_BYTES
        )

    async def generate(self, request: GenerationRequest) -> Generation:
        if not self.admitted or request.context.get("iteration") == 1:
            seen = request.context.get("observations")
            # Remembered text (D91) and the first look at an open window (D206) are put there
            # before the first call; nothing else may be. The window makes room for later reads.
            before = seen if isinstance(seen, list) else []
            stays = [o for o in before if not _first_look(o)]
            early = [
                o for o in stays if not isinstance(o, dict) or o.get("call_id") != MEMORY_RECALL_ID
            ]
            prefix = request
            if len(stays) < len(before):
                prefix = request.model_copy(
                    update={"context": {**request.context, "observations": stays}}
                )
            if early or (
                input_bytes(prefix) + self.evidence_reserve_bytes > self.prefix_limit_bytes
            ):
                raise ProviderError(
                    "workspace_configuration_error",
                    "Workspace prefix plus serialized evidence exceeds configured admission "
                    "budget (default historical ceiling: 12,000 bytes)",
                )
            self.admitted = True
        return await self.provider.generate(request)


@dataclass(frozen=True)
class _BoundTool[Args: BaseModel, Result: BaseModel]:
    name: str
    description: str
    arguments: type[Args]
    result: type[Result]
    handler: Callable[[Args, str], Awaitable[Result]]

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description=self.description,
            arguments=lean_schema(self.arguments),
            result=self.result.model_json_schema(),
            risk=ActionRisk.READ,
        )

    def prepare(self, call: ToolCall) -> PreparedCall:
        try:
            args = self.arguments.model_validate(call.arguments)
        except ValidationError as exc:
            fields = ", ".join(".".join(map(str, e["loc"])) for e in exc.errors())
            raise ToolError("invalid_arguments", f"Invalid fields: {fields}") from exc

        async def execute() -> BaseModel:
            result = await self.handler(args, call.id)
            return self.result.model_validate(result.model_dump())

        return PreparedCall(self.spec(), execute)


class _Continue:
    """Reading on: a missing `expected_version` means "the version you showed me last" (D169). A
    file that changed since is still refused, exactly as if the model had copied the code itself."""

    KEEP = 32

    def __init__(self, capability: WorkspaceCapability, files: ReadFiles) -> None:
        self.capability, self.files = capability, files
        self.shown: dict[str, str] = {}

    async def read(self, args: WorkspaceReadArgs, call_id: str) -> WorkspaceReadResult:
        if args.offset and args.expected_version is None and args.path in self.shown:
            args = args.model_copy(update={"expected_version": self.shown[args.path]})
        result = await self.capability.read(args, call_id)
        self.shown.pop(args.path, None)
        self.shown[args.path] = result.version
        while len(self.shown) > self.KEEP:
            del self.shown[next(iter(self.shown))]

        async def now() -> str:
            whole = WorkspaceReadArgs(path=args.path)
            return (await self.capability.read(whole, call_id)).version

        self.files.shown(args.path, result.version, now)
        return result


def files_read_by(registry: ToolRegistry) -> ReadFiles:
    if registry.read_files is None:
        registry.read_files = ReadFiles()
    return registry.read_files


def register_workspace_tools(registry: ToolRegistry, capability: WorkspaceCapability) -> None:
    registry.register(
        _BoundTool(
            "workspace.read",
            "Read untrusted workspace text. Use offset=next_offset until null. "
            "Only a read's version is valid for expected_version.",
            WorkspaceReadArgs,
            WorkspaceReadResult,
            _Continue(capability, files_read_by(registry)).read,
        )
    )
    registry.register(
        _BoundTool(
            "workspace.list",
            'List up to 10 entries of a workspace directory ("." is the workspace itself); '
            "blocked entries are marked.",
            WorkspaceListArgs,
            WorkspaceListResult,
            capability.list,
        )
    )

    if current() is System.LINUX:  # The Windows file layer has no search yet.
        registry.register(
            _BoundTool(
                "workspace.find",
                "Find files by words in their name or text; shows the line or the start",
                WorkspaceFindArgs,
                WorkspaceFindResult,
                lambda args, call_id: capability.find(args, call_id),
            )
        )


def _preview(content: str) -> str:
    prefix, marker = "[sanitised untrusted] ", " [shortened]"
    text = " ".join(
        "".join(
            c
            for c in content[:1024]
            if c not in _DIRECTION and (c.isspace() or unicodedata.category(c) != "Cc")
        ).split()
    )
    shortened = len(content) > 1024
    if not text:
        text = "[empty preview]"
    kept = ""
    for char in text:
        candidate = prefix + kept + char + marker
        if len(candidate) > 384 or len(json.dumps(candidate, ensure_ascii=True)) > 1024:
            shortened = True
            break
        kept += char
    return prefix + kept + (marker if shortened else "")


@dataclass(frozen=True)
class _CreateTool:
    capability: WorkspaceWriteCapability
    name: str = "workspace.create"

    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.name,
            description="Create a new UTF-8 file with approval. Never replace. "
            "Cite this receipt. content_sha256 is not a version.",
            arguments=lean_schema(WorkspaceCreateArgs),
            result=WorkspaceCreateResult.model_json_schema(),
            risk=ActionRisk.LOCAL_WRITE,
        )

    def prepare(self, call: ToolCall) -> PreparedCall:
        try:
            args = WorkspaceCreateArgs.model_validate(call.arguments)
        except ValidationError as exc:
            fields = ", ".join(
                dict.fromkeys(
                    str(e["loc"][0])
                    if e["loc"] and e["loc"][0] in {"path", "content"}
                    else "extra fields"
                    for e in exc.errors()
                )
            )
            raise ToolError("invalid_arguments", f"Invalid fields: {fields}") from exc
        path, payload, call_id = args.path, args.content.encode("utf-8"), call.id
        digest = hashlib.sha256(payload).hexdigest()
        display = ApprovalDisplay(
            fields=(
                ("Path", path),
                ("Bytes", str(len(payload))),
                ("Preview", _preview(args.content)),
            ),
            consequence="Creates one new local file; never replaces an existing file.",
            details=whole(args.content),
        )
        capability, used = self.capability, False

        async def execute() -> WorkspaceCreateResult:
            nonlocal used
            if used:
                raise ToolError("workspace_unavailable", "Prepared create is single-use")
            used = True
            return await capability.create(path, payload, digest, call_id)

        return PreparedCall(self.spec(), execute, display)


def register_workspace_create(registry: ToolRegistry, capability: WorkspaceWriteCapability) -> None:
    registry.register(_CreateTool(capability))
