"""Which optional powers are on (D150). One small file, used by `zoro` and the window alike.

A power that is on only makes its tools exist. Every use still goes through the same policy: what
changes something asks first. The file holds no key and no permission to skip a question.
"""

import argparse
import asyncio
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from zoro import platform
from zoro.contracts import Model
from zoro.product import DATA_FOLDER
from zoro.storage import FormatRefused, read_document, write_document

EXPLAIN = {
    "web": "search the web and read pages in a helper tab",
    "documents": "read and make PDF, Word and Excel files in the folder you chose",
    "pictures": "look at a page or window, when the chosen model can see pictures",
    "clipboard": "use what you copied, and copy a result for you (asks each time)",
    "own_browser": "keep a separate browser profile that you sign into yourself",
    "tool_servers": "use the tool servers and plugins you added (zoro mcp, zoro plugin)",
    "notifications": "tell you on the desktop when a task needs you or ends",
}


class PowersError(ValueError):
    """Fixed words, safe to show."""


class Powers(Model):
    web: bool = True
    documents: bool = True
    pictures: bool = True
    clipboard: bool = False
    own_browser: bool = False
    tool_servers: bool = True
    notifications: bool = True


def data_folder() -> Path:
    data = platform.local_data()
    if data is None:
        raise PowersError("There is no folder for Zoro's data")
    return Path(data) / DATA_FOLDER


def load(folder: Path) -> Powers:
    path = folder / "powers.json"
    if not path.exists():
        return Powers()
    try:
        return Powers.model_validate(read_document(path)["powers"])
    except (FormatRefused, OSError, ValueError, KeyError, TypeError):
        # Not the defaults: a power the person switched off must not come back by itself.
        raise PowersError(f"The powers file cannot be used: {path}") from None


def save(folder: Path, powers: Powers) -> None:
    write_document(folder / "powers.json", {"powers": powers.model_dump(mode="json")})


def session_options(
    powers: Powers,
    folder: Path,
    can_see: Callable[[], bool],
    goes_to: Callable[[], str] | None = None,
) -> dict[str, Any]:
    """The matching arguments of `open_session`."""
    servers = folder / "mcp.json"
    return {
        "web": powers.web,
        "documents": powers.documents,
        "can_see": can_see if powers.pictures else None,
        "picture_goes_to": goes_to,
        "clipboard": powers.clipboard,
        "browser_profile": folder / "browser" if powers.own_browser else None,
        "mcp_config": servers if powers.tool_servers and servers.exists() else None,
    }


def window_arguments(profile: Path) -> list[str]:
    from zoro.tools.browser.playwright_backend import display_arguments

    return [
        f"--user-data-dir={profile}",
        "--password-store=basic",  # The same store as Zoro's own window, or sign-ins get lost.
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        "--disable-sync",
        *display_arguments(),
    ]


async def sign_in(folder: Path, page: str = "about:blank") -> None:
    """Open the profile in a plain browser window and wait until the person closes it.

    No agent, no automation port: Zoro cannot see what is typed there."""
    from playwright.async_api import async_playwright

    profile = folder / "browser"
    await asyncio.to_thread(profile.mkdir, 0o700, True, True)
    async with async_playwright() as playwright:
        program = playwright.chromium.executable_path
    if not await asyncio.to_thread(Path(program).exists):
        raise PowersError("The browser is not installed: playwright install chromium")
    process = await asyncio.create_subprocess_exec(
        program,
        *window_arguments(profile),
        page,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await process.wait()
    except asyncio.CancelledError:
        process.terminate()
        await process.wait()
        raise


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro powers", description="Switch optional powers")
    parser.add_argument("action", nargs="?", default="list", choices=["list", "on", "off"])
    parser.add_argument("name", nargs="?", choices=list(EXPLAIN))
    args = parser.parse_args(argv)
    try:
        folder = data_folder()
        powers = load(folder)
        if args.action != "list":
            if args.name is None:
                parser.error("Say which power")
            powers = powers.model_copy(update={args.name: args.action == "on"})
            save(folder, powers)
    except PowersError as exc:
        print(f"zoro powers: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    for name, words in EXPLAIN.items():
        print(f"{'on ' if getattr(powers, name) else 'off'}  {name:<14} {words}")


def browser_main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(prog="zoro browser", description="Zoro's own browser profile")
    parser.add_argument("action", choices=["sign-in", "forget"])
    args = parser.parse_args(argv)
    try:
        folder = data_folder()
        if args.action == "sign-in":
            print("Sign in to the sites Zoro may use, then close the window. Zoro cannot see it.")
            asyncio.run(sign_in(folder))
            save(folder, load(folder).model_copy(update={"own_browser": True}))
            print("Zoro now uses this browser profile. Remove it with: zoro browser forget")
            return
        save(folder, load(folder).model_copy(update={"own_browser": False}))
        if (folder / "browser").exists():
            answer = input("Delete Zoro's browser profile and all its sign-ins? Type yes: ")
            if answer.strip().lower() == "yes":
                shutil.rmtree(folder / "browser")
                print("Deleted.")
                return
        print("Zoro no longer uses its own profile.")
    except (PowersError, OSError) as exc:
        print(f"zoro browser: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
