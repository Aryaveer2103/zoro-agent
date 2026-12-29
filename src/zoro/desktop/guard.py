"""When Zoro keeps its hands off the desktop altogether (D192).

The names of lock screens and of the windows and layers that ask for a system password were learnt
from IlyasKhallouki/hypruse (MIT, Copyright (c) 2026 Ilyas Khallouki)."""

import re
from collections.abc import Iterable
from pathlib import Path

# Program names (/proc/PID/exe), and window classes for programs that run inside another one.
_MANAGERS = re.compile(
    r"keepass\w*|keeweb|1password\w*|bitwarden\w*|enpass|dashlane|lastpass\w*|nordpass|"
    r"proton-?pass|protonpass|buttercup\w*|passky|padloc|roboform|seahorse|kwalletmanager\w*|"
    r"kwalletd\w*|gnome-keyring\w*|gopass-ui|qtpass|authy\w*|authenticator|2fas\w*|"
    r"ente ?auth|enteauth|pass-?wall\w*|secrets"
)
# The same makers in any spelling: "Proton Pass", com.bitwarden.desktop, ente_auth.
_MAKERS = re.compile(
    r"keepass|keeweb|1password|bitwarden|dashlane|lastpass|nordpass|protonpass|buttercup|padloc|"
    r"roboform|enteauth|gnomekeyring|kwallet"
)
_PROMPTS = re.compile(
    r".*(polkit|policykit).*|pinentry.*|gcr-prompter|gcr4?-?(ssh-askpass|viewer|prompter)|.*askpass.*|"
    r"kwalletd\w*|hyprland-dialog|hyprland-share-picker|xdg-desktop-portal.*|"
    r"org\.(freedesktop|gnome)\.(secrets|seahorse).*|kdesu|gksu\w*"
)
_LOCK_LAYERS = re.compile(r".*lock-?screen.*|.*screen-?lock.*|gtklock|swaylock|hyprlock")
_LOCKERS = frozenset({"hyprlock", "swaylock", "gtklock", "waylock"})  # /proc/PID/comm


def _short(name: str) -> str:
    """org.keepassxc.KeePassXC -> keepassxc; KeePassXC.exe -> keepassxc."""
    return name.casefold().removesuffix(".exe").rsplit(".", 1)[-1].strip()


def is_password_manager(process: str, app: str = "") -> bool:
    return any(
        bool(
            _MANAGERS.fullmatch(_short(name))
            or _MANAGERS.fullmatch(name.casefold())
            or _MAKERS.search(re.sub(r"[\s._-]+", "", name.casefold()))
            or any(part == "enpass" for part in re.split(r"[\s._-]+", name.casefold()))
        )
        for name in (process, app)
        if name
    )


def asks_for_password(process: str, app: str = "") -> bool:
    """A window of the system that wants a password or a permission."""
    return any(bool(_PROMPTS.fullmatch(name.casefold())) for name in (process, app) if name)


def layer_problem(names: Iterable[str]) -> str | None:
    """What a panel above all windows is, when it is a lock screen or a password prompt."""
    for name in names:
        low = name.casefold()
        if _LOCK_LAYERS.fullmatch(low):
            return "locked"
        if "polkit" in low or "policykit" in low or "askpass" in low or "pinentry" in low:
            return "prompt"
    return None


def locker_running(proc: Path = Path("/proc")) -> bool:
    """A lock program of any user: for compositors that do not say whether they are locked."""
    try:
        entries = list(proc.iterdir())
    except OSError:
        return False
    for entry in entries:
        if entry.name.isdigit():
            try:
                name = (entry / "comm").read_bytes()
            except OSError:
                continue
            if name.decode("utf-8", "replace").strip() in _LOCKERS:
                return True
    return False
