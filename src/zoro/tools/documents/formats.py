"""Word, Excel and PDF files to and from plain text. Files are untrusted: macros, scripts, links
and embedded objects are never followed or run, and sizes are checked before unpacking.

`text` uses a small Markdown: headings, lists, **bold**, *italic* and tables. The heavy parsers
are imported on first use."""

import html
import io
import re
import zipfile
from typing import Any, Literal

from pydantic import Field

from zoro.contracts import Model
from zoro.tools.base import ToolError

MAX_UNPACKED_BYTES = 80_000_000
MAX_PARTS = 5000
MAX_PAGES = 300
MAX_ROWS = 5000
MAX_COLUMNS = 60
MAX_TEXT_CHARS = 400_000
KINDS = (".docx", ".xlsx", ".pdf")

type Cell = str | int | float | bool | None


class Sheet(Model):
    name: str = Field(min_length=1, max_length=31, pattern=r"^[^\[\]:*?/\\]+$")
    rows: list[list[Cell]] = Field(min_length=1, max_length=2000)


class Block(Model):
    kind: Literal["heading", "text", "bullet", "number", "table"]
    text: str = ""
    level: int = 0
    rows: list[list[str]] = Field(default_factory=list)


def blocks(text: str) -> list[Block]:
    out: list[Block] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            out.append(Block(kind="text", text=" ".join(paragraph)))
            paragraph.clear()

    for raw in text.splitlines():
        line = raw.strip()
        heading = re.match(r"(#{1,6})\s+(.*)", line)
        item = re.match(r"([-*+]|\d{1,3}[.)])\s+(.*)", line)
        if line.startswith("|") and line.endswith("|") and len(line) > 1:
            flush()
            row = [cell.strip() for cell in line[1:-1].split("|")]
            if not out or out[-1].kind != "table":
                out.append(Block(kind="table"))
            if not all(re.fullmatch(r":?-+:?", cell) for cell in row):
                out[-1].rows.append(row)
            continue
        if not line:
            flush()
        elif heading:
            flush()
            out.append(Block(kind="heading", text=heading[2], level=len(heading[1])))
        elif item:
            flush()
            kind: Literal["bullet", "number"] = "bullet" if item[1] in "-*+" else "number"
            out.append(Block(kind=kind, text=item[2]))
        else:
            paragraph.append(line)
    flush()
    return [b for b in out if b.kind != "table" or b.rows]


def _runs(text: str) -> list[tuple[str, str]]:
    """(style, text) parts of one line; style is '', 'b' or 'i'."""
    parts = re.split(r"(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)", text)
    return [
        ("b", p[2:-2]) if p.startswith("**") and len(p) > 4
        else ("i", p[1:-1]) if p.startswith("*") and p.endswith("*") and len(p) > 2
        else ("", p)
        for p in parts
        if p
    ]  # fmt: skip


def to_docx(text: str) -> bytes:
    from docx import Document

    document = Document()

    def fill(paragraph: Any, line: str) -> None:
        for style, part in _runs(line):
            run = paragraph.add_run(part)
            run.bold, run.italic = style == "b" or None, style == "i" or None

    for block in blocks(text):
        if block.kind == "heading":
            fill(document.add_heading(level=min(block.level, 4)), block.text)
        elif block.kind == "table":
            width = max(len(row) for row in block.rows)
            table = document.add_table(
                rows=len(block.rows), cols=width, style="Light Grid Accent 1"
            )
            for row, cells in zip(table.rows, block.rows, strict=True):
                for cell, value in zip(row.cells, cells, strict=False):
                    fill(cell.paragraphs[0], value)
        else:
            style = {"bullet": "List Bullet", "number": "List Number"}.get(block.kind)
            fill(document.add_paragraph(style=style), block.text)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


# A formula may calculate; it may not fetch, link, start anything or read another file.
_OUTSIDE = re.compile(
    r"[|\[]|://|\\\\|\b(WEBSERVICE|HYPERLINK|IMPORT\w*|CALL|REGISTER\w*|EXEC|DDE\w*|RTD|IMAGE|"
    r"FILTERXML|INDIRECT|STOCKHISTORY|CUBE\w*|SQL\.REQUEST)\b",
    re.IGNORECASE,
)


def to_xlsx(sheets: list[Sheet]) -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    book.remove(book.active)
    for sheet in sheets:
        page = book.create_sheet(sheet.name)
        for row in sheet.rows:
            for value in row:
                if isinstance(value, str) and (
                    value.startswith("@") or (value.startswith("=") and _OUTSIDE.search(value))
                ):
                    raise ToolError(
                        "unsafe_formula",
                        "A formula may only calculate inside this workbook; use plain text instead",
                    )
            page.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def to_html(text: str) -> str:
    def line(value: str) -> str:
        return "".join(
            f"<{style}>{html.escape(part)}</{style}>" if style else html.escape(part)
            for style, part in _runs(value)
        )

    body: list[str] = []
    for block in blocks(text):
        if block.kind == "heading":
            level = min(block.level, 4)
            body.append(f"<h{level}>{line(block.text)}</h{level}>")
        elif block.kind == "table":
            rows = "".join(
                "<tr>" + "".join(f"<td>{line(cell)}</td>" for cell in row) + "</tr>"
                for row in block.rows
            )
            body.append(f"<table>{rows}</table>")
        elif block.kind == "text":
            body.append(f"<p>{line(block.text)}</p>")
        else:
            body.append(f"<li class={block.kind}>{line(block.text)}</li>")
    return (
        "<!doctype html><meta charset=utf-8><style>body{font:11pt/1.5 sans-serif;color:#111}"
        "table{border-collapse:collapse;margin:1em 0}td{border:1px solid #bbb;padding:4px 8px}"
        "tr:first-child{font-weight:600}li{margin-left:1.4em}li.number{list-style:decimal}"
        "h1,h2,h3,h4{line-height:1.2}</style>" + "".join(body)
    )


async def to_pdf(text: str) -> bytes:
    """Printed by an offline Chromium of its own, with scripts off."""
    from playwright.async_api import Error, async_playwright

    try:
        async with async_playwright() as driver:
            browser = await driver.chromium.launch()
            context = await browser.new_context(java_script_enabled=False, offline=True)
            page = await context.new_page()
            await page.set_content(to_html(text), wait_until="load")
            margin = {"top": "20mm", "bottom": "20mm", "left": "18mm", "right": "18mm"}
            data = await page.pdf(format="A4", margin=margin)  # type: ignore[arg-type]
            await browser.close()
            return data
    except Error as exc:
        raise ToolError("document_failed", "The PDF could not be made") from exc


def _check_zip(data: bytes) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = archive.infolist()
        if len(parts) > MAX_PARTS or sum(p.file_size for p in parts) > MAX_UNPACKED_BYTES:
            raise ToolError("document_too_large", "This document is too large to open safely")


def _docx_text(data: bytes) -> str:
    from docx import Document
    from docx.table import Table

    lines: list[str] = []
    for item in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Table):
            lines += [" | ".join(cell.text.strip() for cell in row.cells) for row in item.rows]
        elif item.text.strip():
            level = re.fullmatch(r"Heading (\d)", item.style.name if item.style else "")
            lines.append(("#" * int(level[1]) + " " if level else "") + item.text)
    return "\n".join(lines)


def _xlsx_text(data: bytes) -> str:
    from openpyxl import load_workbook

    def rows(values: bool) -> dict[str, list[tuple[Any, ...]]]:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=values, keep_links=False)
        try:
            return {
                sheet.title: list(
                    sheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLUMNS, values_only=True)
                )
                for sheet in book.worksheets
            }
        finally:
            book.close()

    shown, raw = rows(True), rows(False)
    lines: list[str] = []
    for name, table in shown.items():
        lines.append(f"[{name}]")
        for row, formulas in zip(table, raw[name], strict=False):
            # A formula nobody has calculated yet has no stored value: show the formula.
            cells = [f if v is None else v for v, f in zip(row, formulas, strict=False)]
            while cells and cells[-1] is None:
                cells.pop()
            if cells:
                lines.append(" | ".join("" if c is None else str(c) for c in cells))
    return "\n".join(lines)


def _pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ToolError("document_unreadable", "This PDF is locked with a password")
    parts, size = [], 0
    for number, page in enumerate(reader.pages, 1):
        text = page.extract_text().strip()
        parts.append(f"[Page {number}]\n{text or '(no text: this page may be a picture)'}")
        size += len(text)
        if number >= MAX_PAGES or size > MAX_TEXT_CHARS:
            break
    return "\n\n".join(parts)


def read(path: str, data: bytes) -> str:
    kind = path[path.rfind(".") :].casefold()
    try:
        if kind != ".pdf":
            _check_zip(data)
        reader = {".docx": _docx_text, ".xlsx": _xlsx_text, ".pdf": _pdf_text}[kind]
        return reader(data)[:MAX_TEXT_CHARS]
    except ToolError:
        raise
    except Exception as exc:  # Third-party parsers raise many types for damaged files.
        raise ToolError(
            "document_unreadable", "This file is damaged or is not the type its name says"
        ) from exc
