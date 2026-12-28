"""The one platform seam (D127).

Every operating-system-dependent feature is named here with the platforms that implement it.
A feature asked for where it has no implementation refuses with PlatformUnavailable: it never
falls back to something weaker and is never silently skipped. Windows implements every feature,
so on Windows `require` never raises.

A later stage adds a platform to a feature's row only together with that implementation.
"""

import os
import sys
from enum import StrEnum


class System(StrEnum):
    WINDOWS = "windows"
    LINUX = "linux"
    OTHER = "other"


class Feature(StrEnum):
    MODEL_CREDENTIALS = "model key storage"
    CONNECTOR_CREDENTIALS = "connector sign-in storage"
    WORKSPACE = "workspace folder access"
    ISOLATION = "isolated execution"
    SHELL = "the Zoro window"
    HOTKEY = "the global hotkey"
    VOICE = "voice"
    DESKTOP = "desktop control"
    OBSERVATION = "program observation"
    KNIGHT_BROWSER = "the knights' isolated browser"


_IMPLEMENTED: dict[Feature, frozenset[System]] = {
    feature: frozenset({System.WINDOWS}) for feature in Feature
}
# L1a: the Secret Service (zoro.platform.secrets). L1b: the POSIX workspace backend.
# Feature rows below add Linux only together with an implementation (D127.4).
_IMPLEMENTED[Feature.MODEL_CREDENTIALS] |= {System.LINUX}
_IMPLEMENTED[Feature.CONNECTOR_CREDENTIALS] |= {System.LINUX}
_IMPLEMENTED[Feature.WORKSPACE] |= {System.LINUX}
# L1c: Bubblewrap launched directly (zoro.isolation.backend.BwrapIsolation). The knight browser
# stays Windows-only.
_IMPLEMENTED[Feature.ISOLATION] |= {System.LINUX}
# L2: the window (pywebview GTK) and a Unix-socket singleton. No global hotkey on Wayland.
_IMPLEMENTED[Feature.SHELL] |= {System.LINUX}
# L3: the same voice engines (PortAudio -> PipeWire; CUDA from the cu12 wheels, else CPU).
_IMPLEMENTED[Feature.VOICE] |= {System.LINUX}
# L4 (D141): AT-SPI with Hyprland or Sway.
_IMPLEMENTED[Feature.DESKTOP] |= {System.LINUX}


class PlatformUnavailable(Exception):
    """A typed refusal: this feature has no implementation on the running platform.

    Domain errors that callers already catch combine with it (PlatformUnavailable first), so an
    existing `except CredentialError` still handles the refusal and `except PlatformUnavailable`
    can tell it apart."""

    code = "platform_unavailable"

    def __init__(
        self, feature: Feature, system: System | None = None, *, reason: str | None = None
    ) -> None:
        self.feature = feature
        self.system = system or current()
        self.reason = reason
        name = sys.platform if self.system is System.OTHER else self.system.value
        text = f"{feature.value} is unavailable on this platform ({name})"
        super().__init__(text + (f": {reason}" if reason else ""))


def current() -> System:
    if sys.platform == "win32":
        return System.WINDOWS
    if sys.platform.startswith("linux"):
        return System.LINUX
    return System.OTHER


def available(feature: Feature) -> bool:
    return current() in _IMPLEMENTED[feature]


def refusal(feature: Feature) -> PlatformUnavailable:
    return PlatformUnavailable(feature)


def require(feature: Feature) -> None:
    if not available(feature):
        raise PlatformUnavailable(feature)


def local_data(default: str | None = None) -> str | None:
    """The folder that holds Zoro's per-user data folder ("Zoro"). On Windows exactly
    os.environ.get("LOCALAPPDATA", default), as before D127. Elsewhere LOCALAPPDATA if set (tests
    and harnesses redirect it), else $XDG_DATA_HOME, else ~/.local/share."""
    if current() is System.WINDOWS:
        return os.environ.get("LOCALAPPDATA", default)
    value = os.environ.get("LOCALAPPDATA")
    if value:
        return value
    xdg = os.environ.get("XDG_DATA_HOME", "")
    return xdg if os.path.isabs(xdg) else os.path.join(os.path.expanduser("~"), ".local", "share")


def exit_unless_available(feature: Feature) -> None:
    """For a program's entry point: print the refusal and exit 1 before loading anything else."""
    if not available(feature):
        print(str(refusal(feature)), file=sys.stderr)
        raise SystemExit(1)
