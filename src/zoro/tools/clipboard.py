"""The clipboard (D145). Both directions ask first: what was copied last may be private, and what
is put there gets pasted by the person, who must have seen it.

Linux with Wayland, through wl-clipboard (`wl-paste`, `wl-copy`). Text is passed on standard
input, never on a command line.
"""

import asyncio
import contextlib
import shutil

from pydantic import Field, field_validator

from zoro.contracts import Model
from zoro.memory.privacy import redact
from zoro.policy.risk import ActionRisk
from zoro.tools.base import ApprovalDisplay, Tool, ToolError, whole
from zoro.tools.registry import ToolRegistry

MAX_CHARS = 6000
_TIMEOUT_S = 3.0
_SECRET_HINT = "x-kde-passwordManagerHint"  # Password managers mark what they copy with it.
_TEXT = ("text/plain;charset=utf-8", "text/plain", "UTF8_STRING", "STRING")


class ReadArgs(Model):
    pass


class Copied(Model):
    text: str
    truncated: bool = False
    hidden: int = Field(default=0, exclude_if=lambda v: v == 0)  # Private values taken out.
    untrusted: bool = True


class WriteArgs(Model):
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def visible(cls, text: str) -> str:
        """Every character must be one the person can see on the card."""
        if any(not c.isprintable() and c not in "\n\t" for c in text):
            raise ValueError("The text has characters that cannot be shown")
        return text


class Written(Model):
    characters: int


def available() -> bool:
    return shutil.which("wl-paste") is not None and shutil.which("wl-copy") is not None


async def _run(*argv: str, text: str | None = None, limit: int = 1_000_000) -> bytes:
    """wl-copy keeps a copy of itself running to serve the text: its output is not waited for."""
    piped = asyncio.subprocess.PIPE
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdin=piped if text is not None else asyncio.subprocess.DEVNULL,
        stdout=piped if text is None else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    output = b""
    try:
        async with asyncio.timeout(_TIMEOUT_S):
            if process.stdin is not None and text is not None:
                process.stdin.write(text.encode())
                await process.stdin.drain()
                process.stdin.close()
            if process.stdout is not None:
                while len(output) <= limit and (chunk := await process.stdout.read(65536)):
                    output += chunk
                if len(output) > limit:
                    raise ToolError("clipboard_too_large", "What was copied is too large")
            code = await process.wait()
    except TimeoutError:
        raise ToolError("clipboard_unavailable", "The clipboard did not answer") from None
    except OSError:
        raise ToolError("clipboard_unavailable", "The clipboard cannot be used") from None
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
    if code != 0:
        raise ToolError("clipboard_empty", "The clipboard is empty or cannot be used")
    return output


async def read(args: ReadArgs) -> Copied:
    kinds = (await _run("wl-paste", "--list-types")).decode("utf-8", "replace").split("\n")
    if _SECRET_HINT in kinds:
        raise ToolError("clipboard_secret", "A password manager copied this; Zoro does not read it")
    kind = next((k for k in _TEXT if k in kinds), None)
    if kind is None:
        raise ToolError("clipboard_not_text", "What was copied is not text")
    raw = await _run("wl-paste", "--no-newline", "--type", kind)
    text, hidden = redact(raw.decode("utf-8", "replace"))
    return Copied(text=text[:MAX_CHARS], truncated=len(text) > MAX_CHARS, hidden=hidden)


async def write(args: WriteArgs) -> Written:
    await _run("wl-copy", "--type", "text/plain;charset=utf-8", text=args.text)
    return Written(characters=len(args.text))


def _read_card(args: ReadArgs) -> ApprovalDisplay:
    return ApprovalDisplay(
        fields=(("From", "the clipboard"),),
        consequence="Shows the text you copied last to the AI model of this task.",
    )


def _write_card(args: WriteArgs) -> ApprovalDisplay:
    return ApprovalDisplay(
        fields=(("Length", f"{len(args.text)} characters"),),
        consequence="Replaces what you copied last with this text. Read it before you paste it.",
        details=whole(args.text),
    )


def register_clipboard_tools(registry: ToolRegistry) -> None:
    registry.register(
        Tool(
            "clipboard.read",
            "Read the text the person copied last; only when the task is about it",
            ReadArgs,
            Copied,
            ActionRisk.LOCAL_WRITE,
            read,
            _read_card,
        )
    )
    registry.register(
        Tool(
            "clipboard.write",
            "Put text on the clipboard for the person to paste",
            WriteArgs,
            Written,
            ActionRisk.LOCAL_WRITE,
            write,
            _write_card,
        )
    )
