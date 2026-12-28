"""Bounded chunk scans for every Zoro key; reports counts, never matched bytes or filenames."""

from pathlib import Path
from typing import Any


def scan(roots: list[Path], keys: list[str]) -> dict[str, Any]:
    needles = [key.encode("utf-8") for key in keys if key]
    overlap = max((len(n) for n in needles), default=1) - 1
    files = matches = 0
    for root in roots:
        paths = root.rglob("*") if root.is_dir() else iter([root])
        for path in paths:
            if not path.is_file():
                continue
            files += 1
            if files > 100_000:
                raise ValueError("Secret scan file bound exceeded; scan incomplete")
            matched = any(n in str(path).encode() for n in needles)
            with path.open("rb") as source:
                tail = b""
                while chunk := source.read(65536):
                    data = tail + chunk
                    matched = matched or any(n in data for n in needles)
                    tail = data[-overlap:] if overlap else b""
            matches += matched
    return {"files": files, "stored_keys": len(needles), "matches": matches, "complete": True}
