"""The operator's app allowlist (`--desktop-config`). Model output only names an entry."""

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoro import platform
from zoro.storage import FormatRefused, read_document

MAX_CONFIG_BYTES = 64 * 1024
MAX_APPS = 50
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,39}")
_PROCESS = re.compile(r"[a-z0-9][a-z0-9 _.-]{0,59}\.exe")
_LINUX_PROCESS = re.compile(r"[a-z0-9][a-z0-9 _.+-]{0,63}")  # The name of /proc/PID/exe.
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]{0,31}):")
# Schemes that run or open arbitrary content are never launch targets (rule 25 is for app
# protocols such as steam://).
_REFUSED_SCHEMES = frozenset(
    {"file", "javascript", "vbscript", "data", "http", "https", "ms-msdt", "search-ms", "shell"}
)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class App:
    name: str
    process: str  # lowercase executable basename
    launch: tuple[str, str] | None  # ("uri", uri) or ("exe", absolute path); uri wins (rule 25)


class AllowList:
    def __init__(self, apps: tuple[App, ...]):
        self._apps = apps
        self._by_name = {a.name: a for a in apps}
        self._processes = frozenset(a.process for a in apps)
        self._lent = ""  # D231: the app of the window that the person handed to this task.

    @classmethod
    def load(cls, path: Path) -> "AllowList":
        try:
            data = read_document(path, MAX_CONFIG_BYTES)
        except FormatRefused as exc:
            raise ConfigError(str(exc)) from exc
        except OSError:
            raise ConfigError("Desktop config cannot be read") from None
        except (ValueError, RecursionError):
            raise ConfigError("Desktop config is not UTF-8 JSON") from None
        return cls.parse(data)

    @classmethod
    def parse(cls, data: Any) -> "AllowList":
        if (
            not isinstance(data, dict)
            or set(data) != {"apps"}
            or not isinstance(data["apps"], list)
        ):
            raise ConfigError('Desktop config must be {"apps": [...]}')
        if len(data["apps"]) > MAX_APPS:
            raise ConfigError(f"At most {MAX_APPS} apps")
        apps = tuple(_app(item) for item in data["apps"])
        if len({a.name for a in apps}) != len(apps) or len({a.process for a in apps}) != len(apps):
            raise ConfigError("App names and processes must be unique")
        return cls(apps)

    def allows(self, process: str) -> bool:
        name = process.casefold()
        return name in self._processes or (bool(name) and name == self._lent)

    def lend(self, process: str) -> None:
        """Only from the person's own click, and only until the task ends (`lend("")`)."""
        self._lent = process.casefold()

    @property
    def empty(self) -> bool:
        return not self._apps and not self._lent

    def entry(self, name: str) -> App | None:
        return self._by_name.get(name)

    def names(self) -> tuple[str, ...]:
        return tuple(a.name for a in self._apps)


def _app(item: Any) -> App:
    if not isinstance(item, dict) or not {"name", "process"} <= set(item) <= {
        "name",
        "process",
        "launch",
    }:
        raise ConfigError("Each app has name, process and optional launch")
    name, process = item["name"], item["process"]
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise ConfigError("App name: 1-40 letters, digits, spaces, dot, underscore or hyphen")
    linux = platform.current() is platform.System.LINUX
    pattern, example = (_LINUX_PROCESS, "firefox") if linux else (_PROCESS, "notepad.exe")
    if not isinstance(process, str) or not pattern.fullmatch(process.casefold()):
        raise ConfigError(f"App process must be an executable file name such as {example}")
    launch = item.get("launch")
    target: tuple[str, str] | None = None
    if launch is not None:
        if not isinstance(launch, dict) or len(launch) != 1:
            raise ConfigError("launch needs exactly one of uri or exe")
        ((kind, value),) = launch.items()
        if kind == "uri" and isinstance(value, str) and len(value) <= 2048:
            scheme = _SCHEME.match(value)
            if scheme is None or scheme.group(1) in _REFUSED_SCHEMES or value != value.strip():
                raise ConfigError("launch uri must be an app protocol such as steam://")
            target = ("uri", value)
        elif kind == "exe" and isinstance(value, str):
            path = Path(value)
            if not path.is_absolute() or (not linux and path.suffix.casefold() != ".exe"):
                raise ConfigError(
                    "launch exe must be an absolute path"
                    if linux
                    else "launch exe must be an absolute .exe path"
                )
            if not path.is_file():
                raise ConfigError("launch exe does not exist")
            if linux and not os.access(path, os.X_OK):
                raise ConfigError("launch exe is not a program")
            target = ("exe", value)
        else:
            raise ConfigError("launch needs exactly one of uri or exe")
    return App(name, process.casefold(), target)
