"""The parts of a look that live outside settings.json (D230): the colours and wallpaper of the
desktop, the person's own background, and a look as a file to share. All of it is data: a picture,
a clip or a few checked values. No look can carry markup, styles or code into this window.
"""

import base64
import json
import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Any

from zoro.persona.settings import LOOK_FIELDS, Companion
from zoro.shell.palette import HEX, own

BACKGROUND = "background"  # In the data folder, with the ending of its kind.
MOST = 60 * 1024 * 1024
CHUNK = 768 * 1024
KINDS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
}
LOOK_FORMAT = "zoro-look-1"


def kind_of(head: bytes) -> str | None:
    """The kind by its first bytes; a name proves nothing."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[4:8] == b"ftyp":
        return ".mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return ".webm"
    return None


def current(folder: Path) -> Path | None:
    return next((p for end in KINDS if (p := folder / (BACKGROUND + end)).is_file()), None)


def keep(source: Path, folder: Path) -> str:
    """Copies the chosen file, so moving or deleting the original changes nothing here."""
    with source.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        kind = kind_of(file.read(16))
        if kind is None:
            raise ValueError("That is not a picture or clip (PNG, JPG, WebP, GIF, MP4, WebM)")
        if not 0 < size <= MOST:
            raise ValueError("A background may be up to 60 MB")
        file.seek(0)
        coming = folder / (BACKGROUND + ".coming")
        with coming.open("wb") as copy:
            shutil.copyfileobj(file, copy)
    remove(folder)
    coming.replace(folder / (BACKGROUND + kind))
    return kind


def remove(folder: Path) -> None:
    for end in KINDS:
        (folder / (BACKGROUND + end)).unlink(missing_ok=True)


def part(folder: Path, at: int) -> dict[str, Any]:
    """One piece of the background for the page, which has no way to open files itself."""
    path = current(folder)
    if path is None:
        return {"kind": "", "size": 0, "data": ""}
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size
        file.seek(at)
        data = base64.b64encode(file.read(CHUNK)).decode("ascii")
    return {"kind": KINDS[path.suffix], "size": size, "data": data, "next": at + CHUNK}


def desktop_folder(env: dict[str, str] | None = None) -> Path | None:
    """The current theme of an Omarchy desktop, new place first."""
    env = dict(os.environ) if env is None else env
    home = Path(env.get("HOME") or Path.home())
    state = Path(env.get("XDG_STATE_HOME") or home / ".local/state")
    for folder in (state / "omarchy/current", home / ".config/omarchy/current"):
        if (folder / "theme/colors.toml").is_file():
            return folder
    return None


def desktop_colours(folder: Path | None) -> tuple[str, str] | None:
    """Background and accent, or None when this desktop does not say."""
    if folder is None:
        return None
    try:
        text = (folder / "theme/colors.toml").read_text(encoding="utf-8")[:65536]
        data = tomllib.loads(text)
    except (OSError, ValueError):
        return None
    found = [str(data.get(key, "")).lower() for key in ("background", "accent")]
    return (found[0], found[1]) if all(HEX.fullmatch(c) for c in found) else None


def wallpaper(folder: Path | None) -> Path | None:
    picture = folder / "background" if folder else None
    return picture.resolve() if picture is not None and picture.is_file() else None


def colours(companion: Companion, desktop: tuple[str, str] | None) -> dict[str, Any] | None:
    """The computed colours for the page: only for a scheme that is not in palettes.css."""
    if companion.palette == "own":
        pair = (companion.own_base, companion.own_accent)
    elif companion.palette == "desktop" and desktop is not None:
        pair = desktop
    else:
        return None
    return {"dark": own(*pair, True), "light": own(*pair, False)}


def share(companion: Companion) -> str:
    values = {key: getattr(companion, key) for key in LOOK_FIELDS}
    if values["palette"] == "desktop":
        values["palette"] = "zoro"  # Someone else's desktop has other colours.
    if values["scene"] == "picture":
        values["scene"] = "none"  # The picture is the person's own file and stays here.
    return json.dumps({"format": LOOK_FORMAT} | values, indent=1) + "\n"


def read_shared(path: Path) -> dict[str, Any]:
    """The changes a look file asks for; its values are checked again by the settings."""
    if path.stat().st_size > 8192:
        raise ValueError("That is not a Zoro look")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("That is not a Zoro look") from exc
    if not isinstance(data, dict) or data.pop("format", "") != LOOK_FORMAT:
        raise ValueError("That is not a Zoro look")
    unknown = [key for key in data if key not in LOOK_FIELDS]
    if unknown or not data:
        raise ValueError("That look has something this Zoro does not know")
    if any(isinstance(v, str) and not re.fullmatch(r"[a-z0-9#]{1,16}", v) for v in data.values()):
        raise ValueError("That is not a Zoro look")
    return data
