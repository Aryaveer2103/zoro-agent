"""Trusted write registrations. Deferred preparation is awaited before any approval card.

Only the live PreparedCall owns preparation; serialized IDs cannot resume or execute it.
"""

from dataclasses import dataclass
from uuid import uuid4
from weakref import WeakValueDictionary

from pydantic import ValidationError

from zoro.contracts import JsonObject, Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, PreparedCall, ToolCall, ToolError, ToolSpec
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.mutation_contracts import EditArgs, MutationResult, OrganiseArgs, UndoArgs
from zoro.tools.workspace.mutations import PreparedMutation, WorkspaceMutations


@dataclass
class _Preparation:
    service: WorkspaceMutations
    tool: str
    call_id: str
    args: Model
    attempted: bool = False
    prepared: PreparedMutation | None = None

    async def resolve(self) -> ApprovalDisplay:
        if self.prepared is not None:
            return self.prepared.display
        if self.attempted:
            raise ToolError("workspace_unavailable", "Preparation failed or is already active")
        self.attempted = True
        self.prepared = await self.service.prepare(self.tool, self.args)
        return self.prepared.display


_live: WeakValueDictionary[str, _Preparation] = WeakValueDictionary()


async def resolve_display(token: str, call: ToolCall) -> ApprovalDisplay:
    preparation = _live.get(token)
    if (
        preparation is None
        or preparation.call_id != call.id
        or call.name != "workspace." + preparation.tool
    ):
        raise ToolError("workspace_unavailable", "No matching live workspace preparation")
    return await preparation.resolve()


@dataclass(frozen=True)
class _MutationTool:
    name: str
    description: str
    arguments: type[Model]
    service: WorkspaceMutations

    def spec(self) -> ToolSpec:
        # Compact proposal schema; strict Pydantic contracts remain authoritative.
        text: JsonObject = {"type": "string"}
        if self.arguments is EditArgs:
            properties: JsonObject = {
                "path": text,
                "replacements": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"old": text, "new": text},
                        "required": ["old", "new"],
                        "additionalProperties": False,
                    },
                },
            }
        elif self.arguments is OrganiseArgs:
            properties = {
                "moves": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"from": text, "to": text},
                        "required": ["from", "to"],
                        "additionalProperties": False,
                    },
                }
            }
        else:
            properties = {}
        schema: JsonObject = {
            "type": "object",
            "properties": properties,
            "required": list(properties),
            "additionalProperties": False,
        }
        return ToolSpec(
            name=self.name,
            description=self.description,
            arguments=schema,
            result=MutationResult.model_json_schema(),
            risk=ActionRisk.LOCAL_WRITE,
        )

    def prepare(self, call: ToolCall) -> PreparedCall:
        try:
            args = self.arguments.model_validate(call.arguments)
        except ValidationError as exc:
            fields = ", ".join(
                dict.fromkeys(str(e["loc"][0]) if e["loc"] else "arguments" for e in exc.errors())
            )[:120]
            raise ToolError("invalid_arguments", f"Invalid fields: {fields}") from None
        if len(_live) >= 64:
            raise ToolError("workspace_limit", "Too many live workspace preparations")
        token = uuid4().hex
        preparation = _Preparation(self.service, self.name.split(".")[1], call.id, args)
        _live[token] = preparation
        display = ApprovalDisplay(
            fields=(),
            consequence="Workspace preparation must finish before approval.",
            preparation_id=token,
        )
        used = False

        async def execute() -> MutationResult:
            nonlocal used
            if used:
                raise ToolError("workspace_unavailable", "Prepared workspace action is single-use")
            used = True
            if preparation.prepared is None:
                raise ToolError("workspace_unavailable", "Workspace preparation was not displayed")
            return await self.service.apply(preparation.prepared)

        return PreparedCall(self.spec(), execute, display)


def register_workspace_mutations(registry: ToolRegistry, service: WorkspaceMutations) -> None:
    for name, description, arguments in (
        (
            "edit",
            "Edit UTF-8 <=1 MiB; exact unique replacements; asks with diff",
            EditArgs,
        ),
        (
            "organise",
            "Move/rename <=500 pairs; same volume, no overwrite; asks with full plan",
            OrganiseArgs,
        ),
        (
            "undo",
            "Undo latest edit/organise exactly; changed files refuse; asks",
            UndoArgs,
        ),
    ):
        registry.register(_MutationTool("workspace." + name, description, arguments, service))
