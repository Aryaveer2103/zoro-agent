"""Phase T campaign preflight (D126): is this machine ready for one live gate run?

Checks free memory, which providers have a stored key (presence only; a key value is never
printed, logged or returned), installed local models, WSL/browser readiness and that every
measured feature is OFF unless the named gate needs it. Read-only: it starts no model server,
downloads nothing and changes no setting. Exit 0 only when nothing FAILs.

    python -m zoro.evals.preflight [--gate T.2] [--min-free-gb 6] [--json]
"""

import argparse
import asyncio
import ctypes
import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from zoro.product import DATA_FOLDER

# What each gate needs beyond the always-checked items. A feature listed here may be ON.
GATES: dict[str, dict[str, Any]] = {
    "none": {},
    "T.1": {"chromium": True},
    "T.2": {"chromium": True},
    "T.3": {"chromium": True},
    "T.4": {},
    "T.5": {},
    "T.6-G6": {"chromium": True},
    "T.6-G7": {
        "chromium": True,
        "features": {"write_gate_enforcing", "unattended_schedules", "suggestions", "observation"},
    },
    "T.6-GK": {"wsl": True, "features": {"knights"}},
    "T.6-G9": {"chromium": True, "features": {"routing"}},
}
FEATURES = (
    "routing",
    "unattended_schedules",
    "suggestions",
    "write_gate_enforcing",
    "observation",
    "knights",
)
KEY_ENV = (
    "ZORO_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GROQ_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "XAI_API_KEY",
    "OPENROUTER_API_KEY",
)
KNIGHT_BROWSER = "/opt/zoro-browser/153.0.8010.12"


@dataclass(frozen=True)
class Probes:
    free_gb: Callable[[], float | None]
    key_values: Callable[[], dict[str, str]]  # Read for presence only; values never leave here.
    env_key_names: Callable[[], list[str]]
    local_models: Callable[[], dict[str, list[str] | None]]  # None: server not reachable.
    wsl: Callable[[], dict[str, bool]]
    host_chromium: Callable[[], bool]
    features: Callable[[], dict[str, bool]]


def _presence(name: str, value: str) -> str:
    return f"{name}: key present" if value else f"{name}: no key"


def check_memory(free: float | None, minimum: float) -> tuple[bool, str]:
    if free is None:
        return False, "free memory UNKNOWN"
    return free >= minimum, f"{free:.2f} GB free (floor {minimum:g} GB)"


def check_features(found: dict[str, bool], allowed: set[str]) -> tuple[bool, list[str]]:
    notes, ok = [], True
    for name in FEATURES:
        on = found.get(name)
        if on is None:
            ok = False
            notes.append(f"{name} UNKNOWN")
        elif on and name not in allowed:
            ok = False
            notes.append(f"{name} ON")
        elif on:
            notes.append(f"{name} ON (needed by {{gate}})")
        else:
            notes.append(f"{name} off")
    return ok, notes


def run(probes: Probes, *, gate: str, min_free_gb: float, as_json: bool = False) -> int:
    need = GATES[gate]
    rows: list[tuple[str, str, str]] = []  # (PASS|FAIL|INFO, item, detail)

    ok, detail = check_memory(probes.free_gb(), min_free_gb)
    rows.append(("PASS" if ok else "FAIL", "free memory", detail))

    from zoro.intelligence.generative.registry import PROVIDERS

    values = probes.key_values()
    hosted = [p.id for p in PROVIDERS if p.auth_kind == "api_key" and p.id != "compatible"]
    presence = [_presence(name, values.get(name, "")) for name in hosted]
    stored = [name for name in hosted if values.get(name)]
    del values
    rows.append(("INFO", "stored keys", "; ".join(presence)))
    env = probes.env_key_names()
    if env:
        rows.append(("INFO", "key environment", ", ".join(f"{n} is set" for n in env)))
    local = probes.local_models()
    local_text = "; ".join(
        f"{server}: " + ("server not reachable" if names is None else ", ".join(names) or "none")
        for server, names in local.items()
    )
    rows.append(("INFO", "local models", local_text))
    usable = stored + [f"{s}:{n}" for s, names in local.items() for n in names or []]
    rows.append(
        (
            "PASS" if usable else "FAIL",
            "usable models",
            ", ".join(usable) if usable else "no stored key and no reachable local model",
        )
    )

    wsl = probes.wsl()
    wsl_ok = all(wsl.values())
    wsl_text = ", ".join(f"{k} {'ready' if v else 'missing'}" for k, v in wsl.items())
    rows.append(
        ("PASS" if wsl_ok else "FAIL", "WSL", wsl_text)
        if need.get("wsl")
        else ("INFO", "WSL", wsl_text)
    )
    chromium = probes.host_chromium()
    chromium_text = "pinned Playwright Chromium " + ("installed" if chromium else "missing")
    if need.get("chromium"):
        rows.append(("PASS" if chromium else "FAIL", "host browser", chromium_text))
    else:
        rows.append(("INFO", "host browser", chromium_text))

    ok, notes = check_features(probes.features(), set(need.get("features", ())))
    text = "; ".join(notes).replace("{gate}", gate)
    rows.append(("PASS" if ok else "FAIL", "measured features OFF", text))

    passed = all(status != "FAIL" for status, _, _ in rows)
    if as_json:
        print(
            json.dumps(
                {
                    "ok": passed,
                    "gate": gate,
                    "rows": [{"status": s, "item": i, "detail": d} for s, i, d in rows],
                }
            )
        )
    else:
        for status, item, detail in rows:
            print(f"{status} {item}: {detail}")
        print(f"Preflight for {gate}: {'READY' if passed else 'NOT READY'}")
    return 0 if passed else 1


# --- Real probes (Windows) ---------------------------------------------------------------


def _free_gb() -> float | None:
    if os.name != "nt":
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / 1024 / 1024
        except OSError:
            return None
        return None

    class Status(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("load", ctypes.c_ulong),
            ("total", ctypes.c_ulonglong),
            ("avail", ctypes.c_ulonglong),
            ("page_total", ctypes.c_ulonglong),
            ("page_avail", ctypes.c_ulonglong),
            ("virtual_total", ctypes.c_ulonglong),
            ("virtual_avail", ctypes.c_ulonglong),
            ("extended", ctypes.c_ulonglong),
        ]

    status = Status()
    status.length = ctypes.sizeof(Status)
    kernel32 = ctypes.windll.kernel32
    if not kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return float(status.avail) / 1024**3


def _key_values() -> dict[str, str]:
    from zoro.intelligence.generative.credentials import CredentialError, CredentialStore

    try:
        return dict(asyncio.run(CredentialStore().keys()))
    except CredentialError:
        return {}


def _env_key_names() -> list[str]:
    return [name for name in KEY_ENV if os.environ.get(name)]


def _local_models() -> dict[str, list[str] | None]:
    import httpx

    found: dict[str, list[str] | None] = {}
    for server, url, key in (
        ("ollama", "http://127.0.0.1:11434/api/tags", "models"),
        ("lmstudio", "http://127.0.0.1:1234/v1/models", "data"),
    ):
        try:
            reply = httpx.get(url, timeout=2.0)
            reply.raise_for_status()
            entries = reply.json().get(key, [])
            found[server] = sorted(str(e.get("name") or e.get("id")) for e in entries)[:50]
        except (httpx.HTTPError, ValueError):
            found[server] = None
    return found


def _wsl_test(*args: str) -> bool:
    if os.name != "nt":
        return False
    wsl = str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/wsl.exe")
    try:
        return (
            subprocess.run(
                [wsl, "--distribution", "Ubuntu", "--exec", "/usr/bin/test", *args],
                capture_output=True,
                timeout=60,
                check=False,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _wsl() -> dict[str, bool]:
    distro = _wsl_test("-d", "/")
    return {
        "distro": distro,
        "systemd": distro and _wsl_test("-d", "/run/systemd/system"),
        "bubblewrap": distro and _wsl_test("-x", "/usr/bin/bwrap"),
        "knight_browser": distro and _wsl_test("-d", KNIGHT_BROWSER),
    }


def _host_chromium() -> bool:
    import playwright

    spec = Path(playwright.__file__).parent / "driver" / "package" / "browsers.json"
    try:
        browsers = json.loads(spec.read_text(encoding="utf-8"))["browsers"]
        revision = next(b["revision"] for b in browsers if b["name"] == "chromium")
    except (OSError, ValueError, KeyError, StopIteration):
        return False
    root = os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or str(_playwright_default_folder())
    return (Path(root) / f"chromium-{revision}").is_dir()


def _playwright_default_folder() -> Path:
    """Where Playwright itself installs browsers: LOCALAPPDATA on Windows (unchanged), its cache
    folder on Linux (the Windows layout never exists there)."""
    if sys.platform.startswith("linux"):
        cache = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        return Path(cache) / "ms-playwright"
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"


def _features() -> dict[str, bool]:
    from zoro.autonomy.config import ConfigRefused, data_dir, load_config

    found = {"observation": False, "knights": False}  # Never stored: off at every start.
    local = os.environ.get("LOCALAPPDATA")
    routing = Path(local) / DATA_FOLDER / "routing.json" if local else None
    try:
        data = (
            json.loads(routing.read_text(encoding="utf-8")) if routing and routing.is_file() else {}
        )
        found["routing"] = bool(data.get("enabled"))
    except (OSError, ValueError, AttributeError):
        found["routing"] = True  # Unreadable: cannot show it is off.
    try:
        directory = data_dir()
        config = load_config(directory / "config.json") if directory else None
    except (ConfigRefused, ValueError):
        return found  # Unknown autonomy state; check_features reports it as UNKNOWN.
    found["unattended_schedules"] = bool(config and config.unattended.enabled)
    found["suggestions"] = bool(config and config.suggestions.enabled)
    found["write_gate_enforcing"] = bool(config and config.gate.mode == "enforcing")
    return found


REAL = Probes(
    free_gb=_free_gb,
    key_values=_key_values,
    env_key_names=_env_key_names,
    local_models=_local_models,
    wsl=_wsl,
    host_chromium=_host_chromium,
    features=_features,
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m zoro.evals.preflight", description=__doc__)
    parser.add_argument("--gate", choices=sorted(GATES), default="none")
    parser.add_argument("--min-free-gb", type=float, default=6.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    raise SystemExit(run(REAL, gate=args.gate, min_free_gb=args.min_free_gb, as_json=args.json))


if __name__ == "__main__":
    main()
