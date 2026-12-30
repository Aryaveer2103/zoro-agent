"""`zoro doctor` (D199): what works on this computer, and one exact fix per problem.

It only looks. No model is asked, nothing is recorded, no app is touched. A fix that is a command
of the person's own account can be run from here, one by one, and only after a typed yes; a command
that needs an administrator is only printed."""

import argparse
import asyncio
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from zoro import platform, powers
from zoro.platform import Feature, System

LOW_DISK = 2 * 1024**3
_SCREEN_READERS = ("gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility")
_FLAG = "--force-renderer-accessibility"
# What install.sh asks for, by the part that needs it: Arch, Fedora, Debian and Ubuntu.
_PACKAGES = {
    "bubblewrap": ("bubblewrap",) * 3,
    "at-spi": ("at-spi2-core", "at-spi2-core", "at-spi2-core gir1.2-atspi-2.0"),
    "portaudio": ("portaudio", "portaudio", "libportaudio2"),
    "widget": (
        "gtk4-layer-shell",
        "gtk4-layer-shell",
        "gir1.2-gtk4layershell-1.0",  # From Debian 13 and Ubuntu 26.04 on.
    ),
    "webkit": ("gtk3 webkit2gtk-4.1", "gtk3 webkit2gtk4.1", "gir1.2-gtk-3.0 gir1.2-webkit2-4.1"),
}


@dataclass(frozen=True)
class Finding:
    area: str
    state: Literal["ok", "fix", "off"]  # off: the person's own choice, or not built here
    words: str
    fix: str = ""
    command: tuple[str, ...] = ()  # The same fix, when a yes may run it from here.

    def lines(self) -> list[str]:
        mark = {"ok": "OK ", "fix": "FIX", "off": "-- "}[self.state]
        return [f"{mark} {self.area}: {self.words}"] + [f"      -> {self.fix}"] * bool(self.fix)


def _run(command: Sequence[str]) -> str:
    return shlex.join(command)


def _good(area: str, words: str) -> Finding:
    return Finding(area, "ok", words)


def _command(area: str, words: str, *command: str) -> Finding:
    return Finding(area, "fix", words, f"Run: {_run(command)}", command)


def package(name: str, release: str | None = None) -> str:
    """The one command that installs it here. Printed, never run: it needs an administrator."""
    if release is None:
        try:
            release = Path("/etc/os-release").read_text(encoding="utf-8")
        except OSError:
            release = ""
    ids = " ".join(
        line.partition("=")[2].strip('"')
        for line in release.splitlines()
        if line.startswith(("ID=", "ID_LIKE="))
    ).split()
    arch, fedora, debian = _PACKAGES[name]
    for known, start, wanted in (
        ({"arch"}, "sudo pacman -S --needed", arch),
        ({"fedora", "rhel"}, "sudo dnf install", fedora),
        ({"debian", "ubuntu"}, "sudo apt install", debian),
    ):
        if known & set(ids):
            return f"Run: {start} {wanted}"
    return f"Install {arch} with your system's package manager"


async def model(name: str | None = None) -> list[Finding]:
    import httpx

    from zoro.cli import chosen_model
    from zoro.intelligence.generative.base import ProviderError
    from zoro.intelligence.generative.credentials import CredentialError
    from zoro.intelligence.generative.hub import ModelHub
    from zoro.intelligence.generative.registry import ModelChoice, discover_models

    name = chosen_model() if name is None else name
    choose = "Open Zoro, then Settings, Models, and choose one"
    if not name:
        return [Finding("Model", "fix", "none is chosen", choose)]
    try:
        choice = ModelChoice.parse(name)
    except ValueError:
        return [Finding("Model", "fix", "the saved name is not a model Zoro knows", choose)]
    async with httpx.AsyncClient(timeout=httpx.Timeout(8.0)) as client:
        hub = ModelHub(client)
        if choice.adapter == "engine":
            status = await hub.engines[choice.provider.id].status()
            if status.next:
                return [Finding("Model", "fix", f"{choice.id} is not ready", status.next)]
            return [_good("Model", f"{choice.id}, signed in, version {status.version}")]
        try:
            await hub.initialize(choice)
        except CredentialError:
            words = "the key store is locked or missing"
            return [Finding("Model", "fix", words, "Unlock your keyring, then try again")]
        except (ValueError, ProviderError):
            if choice.adapter == "chatgpt":
                fix = "Open Zoro, then Settings, Models, and continue with ChatGPT"
                return [Finding("Model", "fix", f"{choice.id} cannot be used", fix)]
            return [
                Finding(
                    "Model",
                    "fix",
                    f"there is no key for {choice.provider.id}",
                    f"Run: zoro-models add {choice.provider.id}",
                )
            ]
        if choice.provider.auth_kind != "none":
            return [_good("Model", f"{choice.id} is ready (its key or sign-in is stored)")]
        try:
            there = await discover_models(client, choice, "")
        except ProviderError:
            fix = {"ollama": "Run: ollama serve"}.get(
                choice.provider.id, f"Start the server of {choice.provider.id}"
            )
            return [Finding("Model", "fix", f"nothing answers at {choice.base_url}", fix)]
        if choice.model not in there:
            fix = {"ollama": f"Run: ollama pull {shlex.quote(choice.model)}"}.get(
                choice.provider.id, choose
            )
            return [Finding("Model", "fix", f"{choice.model} is not on this computer", fix)]
        return [_good("Model", f"{choice.id} runs on this computer")]


def _voice() -> list[Finding]:
    from zoro.voice import models, settings

    if not platform.available(Feature.VOICE):
        return [Finding("Voice", "off", "not built for this system")]
    try:
        import sounddevice
    except ImportError:
        return [Finding("Voice", "fix", "the sound program is missing", "Run: zoro update")]
    except OSError:
        return [Finding("Voice", "fix", "PortAudio is missing", package("portaudio"))]
    try:
        root = models.model_root()
        settings.load(settings.settings_path(root))
    except (models.ModelRefused, settings.SettingsRefused) as exc:
        return [Finding("Voice", "fix", str(exc), "Move that file away; Zoro then starts fresh")]
    files = models.wanted(())
    found = []
    if models.problems(root, files, deep=False):
        found.append(_command("Voice", "its files are not downloaded yet", models.SETUP_COMMAND))
    for kind, words in (("input", "microphone"), ("output", "speaker")):
        try:
            sounddevice.query_devices(kind=kind)
        except Exception:  # PortAudio has its own error class, and none when no device exists.
            fix = f"Connect a {words}, or choose one in your system's sound settings"
            found.append(Finding("Voice", "fix", f"no {words} was found", fix))
    return found or [_good("Voice", "files, microphone and speaker are there")]


async def voice() -> list[Finding]:
    return await asyncio.to_thread(_voice)


async def browser() -> list[Finding]:
    from playwright.async_api import Error, async_playwright

    install = (sys.executable, "-m", "playwright", "install", "chromium")
    try:
        async with async_playwright() as play:
            if not await asyncio.to_thread(Path(play.chromium.executable_path).exists):
                return [_command("Browser", "Zoro's own browser is not installed", *install)]
            program = await play.chromium.launch(headless=True)
            await program.close()
    except Error:
        # The browser is there and does not start: a system library is missing.
        fix = f"Run: {_run((*install[:-2], 'install-deps', 'chromium'))} (asks for your password)"
        return [Finding("Browser", "fix", "Zoro's own browser does not start", fix)]
    return [_good("Browser", "Zoro's own browser starts")]


def chromium_based(pid: int) -> bool:
    """Chrome, Electron and everything built on them carry the same resource files."""
    try:
        folder = Path(f"/proc/{pid}/exe").resolve(strict=True).parent
    except OSError:
        return False
    return any((folder / name).exists() for name in ("chrome_100_percent.pak", "icudtl.dat"))


def _starts_with(pid: int, app: str) -> str:
    """The command that opens this app again with its controls visible."""
    program = shutil.which(app) or shutil.which(app.lower())
    if program is None:
        try:  # Not its command line: Chromium writes its own words there.
            program = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            program = app
    name = Path(program).name
    return _run([name if shutil.which(name) else program, _FLAG])


def hiding(backend: Any) -> list[tuple[str, str]]:
    """(app, command) of each open Chrome or Electron app that shows no controls."""
    from zoro.desktop.backend import DesktopError

    found: dict[str, str] = {}
    for window in backend.windows(100):
        if window.pid == os.getpid() or not chromium_based(window.pid):
            continue
        try:
            controls = [n for n in backend.tree(window.hwnd, 40, 60).nodes if n.name]
        except DesktopError as exc:
            if exc.code != "desktop_no_accessibility":
                continue
            controls = []
        if len(controls) < 3:
            name = window.app or window.process
            found[name] = _starts_with(window.pid, name)
    return sorted(found.items())


def _desktop() -> list[Finding]:
    from zoro.desktop.backend import DesktopError

    if not platform.available(Feature.DESKTOP):
        return [Finding("Desktop", "off", "not built for this system")]
    if platform.current() is not System.LINUX:
        return [_good("Desktop", "Windows describes its controls by itself")]
    from zoro.desktop.atspi import AtspiBackend

    found = []
    try:
        backend = AtspiBackend()
        backend.only_looking = True
        windows = backend.windows(100)
    except DesktopError as exc:
        if "at-spi" in str(exc) or "accessibility" in str(exc):
            return [Finding("Desktop", "fix", str(exc), package("at-spi"))]
        fix = "Use Zoro inside a Hyprland or Sway session; files, web and voice work without it"
        return [Finding("Desktop", "off", str(exc), fix)]
    if _switched_on() is False:  # Chrome and Electron need this and their own flag.
        words = "your system tells apps to hide their controls"
        found.append(_command("Desktop", words, *_SCREEN_READERS, "true"))
    for app, command in hiding(backend):
        words = f"{app} is open and hides its controls"
        found.append(Finding("Desktop", "fix", words, f"Close it, then open it with: {command}"))
    found = found or [_good("Desktop", f"{len(windows)} open windows can be read")]
    from zoro.shell.pet_panel import possible

    if not possible():  # D231
        words = "Zoro beside your windows needs one more package"
        found.append(Finding("Desktop", "fix", words, package("widget")))
    return found


def _switched_on() -> bool | None:
    """What the accessibility bus tells every app that starts; None when it does not say."""
    try:
        from gi.repository import Gio, GLib

        answer = Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.a11y.Bus",
            "/org/a11y/bus",
            "org.freedesktop.DBus.Properties",
            "Get",
            GLib.Variant("(ss)", ("org.a11y.Status", "IsEnabled")),
            None,
            Gio.DBusCallFlags.NONE,
            3000,
            None,
        )
        return bool(answer.unpack()[0])
    except Exception:  # No session bus, or an older desktop.
        return None


async def desktop() -> list[Finding]:
    return await asyncio.to_thread(_desktop)


def _open_to_others(folder: Path) -> bool:
    """A closed home folder protects everything in it, whatever the folder itself allows."""
    return all(p.stat().st_mode & 0o001 for p in (folder, *folder.parents))


def _permissions() -> list[Finding]:
    from zoro.engines import confine

    found = []
    try:
        folder = powers.data_folder()
        on = powers.load(folder)
    except powers.PowersError as exc:
        return [Finding("Permissions", "fix", str(exc), "Move that file away, then choose again")]
    place = next(p for p in (folder, *folder.parents) if p.exists())
    if not os.access(place, os.W_OK):
        found.append(
            Finding(
                "Permissions",
                "fix",
                f"Zoro cannot write its own folder {place}",
                f"Run: chmod u+rwx {shlex.quote(str(place))}",
            )
        )
    elif os.name == "posix" and folder.exists() and _open_to_others(folder):
        words = "other people on this computer can look into Zoro's folder"
        found.append(_command("Permissions", words, "chmod", "700", str(folder)))
    if shutil.disk_usage(place).free < LOW_DISK:
        words = "less than 2 GB are free on this disk"
        found.append(Finding("Permissions", "fix", words, "Free some space; Rewind needs copies"))
    if platform.current() is System.LINUX and confine.available() is not None:
        words = "there is no sandbox, so code and other agents stay off"
        found.append(Finding("Permissions", "fix", words, package("bubblewrap")))
    if platform.current() is System.LINUX:
        try:
            import gi

            gi.require_version("Gtk", "3.0")
            gi.require_version("WebKit2", "4.1")
        except (ImportError, ValueError):
            words = "the Zoro window cannot open"
            found.append(Finding("Window", "fix", words, package("webkit")))
    names = [k.replace("_", " ") for k, v in on.model_dump().items() if not v]
    chosen = f"switched off by choice: {', '.join(names)}" if names else "every power is on"
    return found or [_good("Permissions", f"folder, disk and sandbox are fine; {chosen}")]


async def permissions() -> list[Finding]:
    return await asyncio.to_thread(_permissions)


CHECKS: tuple[tuple[str, Callable[[], Awaitable[list[Finding]]]], ...] = (
    ("Model", model),
    ("Voice", voice),
    ("Browser", browser),
    ("Desktop", desktop),
    ("Permissions", permissions),
)


async def examine(checks: Any = CHECKS) -> list[Finding]:
    """Every part, even when one check itself breaks: that is a finding too, never an OK."""
    found: list[Finding] = []
    for area, check in checks:
        try:
            async with asyncio.timeout(60):
                found += await check()
        except Exception as exc:
            words = f"this check did not work ({type(exc).__name__})"
            found.append(Finding(area, "fix", words, "Run: zoro update, then zoro doctor again"))
    return found


def offer(
    found: list[Finding],
    ask: Callable[[str], str],
    say: Callable[[str], None],
    run: Callable[[Sequence[str]], int],
) -> None:
    """One question per fix. Only a typed yes runs it; Enter and everything else means no."""
    for finding in found:
        if not finding.command:
            continue
        say(f"\n{finding.area}: {finding.words}\n  {_run(finding.command)}")
        try:
            answer = ask("Run this now? [yes/N] ").strip().casefold()
        except EOFError:
            return
        if answer != "yes":
            say("  Left as it is.")
            continue
        say("  Done." if run(finding.command) == 0 else "  That did not work; see above.")


def _start(command: Sequence[str]) -> int:
    try:
        return subprocess.run(list(command)).returncode
    except OSError:
        return 1


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="zoro doctor", description="Check model, voice, browser, desktop and permissions"
    )
    parser.add_argument("--no-questions", action="store_true", help="only print; offer no fix")
    args = parser.parse_args(argv)
    found = asyncio.run(examine())
    for finding in found:
        print("\n".join(finding.lines()))
    wrong = [f for f in found if f.state == "fix"]
    print(f"\n{len(wrong)} to fix." if wrong else "\nEverything Zoro needs is there.")
    if wrong and not args.no_questions and sys.stdin.isatty():
        offer(wrong, input, print, _start)
    raise SystemExit(1 if wrong else 0)
