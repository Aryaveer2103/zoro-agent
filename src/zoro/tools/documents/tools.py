import asyncio
import hashlib
from typing import Self
from uuid import uuid4

from pydantic import Field, field_validator, model_validator

from zoro.contracts import Model
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, Tool, ToolError, whole
from zoro.tools.documents import formats
from zoro.tools.registry import ToolRegistry
from zoro.tools.workspace.capability import WorkspaceCapability
from zoro.tools.workspace.contracts import WorkspaceCreateResult, create_path
from zoro.tools.workspace.tools import files_read_by
from zoro.tools.workspace.write_capability import WorkspaceWriteCapability

_PART_CHARS = 6000
_PARSE_S = 40.0


def _kind(path: str) -> str:
    kind = path[path.rfind(".") :].casefold()
    if kind not in formats.KINDS:
        raise ValueError("Use a .docx, .xlsx or .pdf path")
    return kind


class DocumentReadArgs(Model):
    path: str = Field(min_length=1, max_length=1000)
    offset: int = Field(default=0, ge=0, le=formats.MAX_TEXT_CHARS)

    @field_validator("path")
    @classmethod
    def known(cls, value: str) -> str:
        _kind(value)
        return value


class DocumentText(Model):
    path: str
    text: str
    total_chars: int
    next_offset: int | None
    untrusted: bool = True


class DocumentCreateArgs(Model):
    path: str = Field(min_length=1, max_length=128)
    text: str | None = Field(default=None, max_length=60_000)
    sheets: list[formats.Sheet] | None = Field(default=None, min_length=1, max_length=10)

    _path = field_validator("path")(create_path)

    @model_validator(mode="after")
    def complete(self) -> Self:
        if (_kind(self.path) == ".xlsx") != (self.sheets is not None) or (
            (self.text is None) == (self.sheets is None)
        ):
            raise ValueError("Give sheets for .xlsx, and text for .docx and .pdf")
        return self


def register_document_tools(
    registry: ToolRegistry,
    reader: WorkspaceCapability | None,
    writer: WorkspaceWriteCapability | None,
) -> None:
    if reader is not None:
        granted, files = reader, files_read_by(registry)

        async def read(args: DocumentReadArgs) -> DocumentText:
            data = await granted.read_bytes(args.path)

            async def now() -> str:
                return hashlib.sha256(await granted.read_bytes(args.path)).hexdigest()

            files.shown(args.path, hashlib.sha256(data).hexdigest(), now)
            try:
                async with asyncio.timeout(_PARSE_S):
                    text = await asyncio.to_thread(formats.read, args.path, data)
            except TimeoutError as exc:
                raise ToolError("document_unreadable", "This file took too long to read") from exc
            end = args.offset + _PART_CHARS
            return DocumentText(
                path=args.path,
                text=text[args.offset : end],
                total_chars=len(text),
                next_offset=end if end < len(text) else None,
            )

        registry.register(
            Tool(
                "documents.read",
                "Read the text of a .docx, .xlsx or .pdf file in the workspace",
                DocumentReadArgs,
                DocumentText,
                ActionRisk.READ,
                read,
            )
        )
    if writer is None:
        return
    target = writer

    async def create(args: DocumentCreateArgs) -> WorkspaceCreateResult:
        if args.sheets is not None:
            data = await asyncio.to_thread(formats.to_xlsx, args.sheets)
        elif _kind(args.path) == ".pdf":
            data = await formats.to_pdf(args.text or "")
        else:
            data = await asyncio.to_thread(formats.to_docx, args.text or "")
        digest = hashlib.sha256(data).hexdigest()
        return await target.create(args.path, data, digest, uuid4().hex)

    def display(args: DocumentCreateArgs) -> ApprovalDisplay:
        if args.sheets is not None:
            lines = [
                f"[{sheet.name}] " + " | ".join("" if c is None else str(c) for c in row)
                for sheet in args.sheets
                for row in sheet.rows
            ]
            what = f"{len(args.sheets)} sheets, {sum(len(s.rows) for s in args.sheets)} rows"
        else:
            lines = (args.text or "").splitlines()
            what = f"{len(args.text or '')} characters"
        return ApprovalDisplay(
            fields=(("Path", args.path), ("Content", what)),
            consequence="Creates one new local file; never replaces an existing file.",
            details=whole("\n".join(lines)),
        )

    registry.register(
        Tool(
            "documents.create",
            "Create a .docx or .pdf from simple Markdown text, or an .xlsx from sheets of rows; "
            "requires approval",
            DocumentCreateArgs,
            WorkspaceCreateResult,
            ActionRisk.LOCAL_WRITE,
            create,
            approval_display=display,
        )
    )
