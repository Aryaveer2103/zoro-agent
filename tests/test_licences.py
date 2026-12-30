"""docs/LICENSES.md names every package that an installation can have (D166)."""

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
spec = importlib.util.spec_from_file_location("licences", ROOT / "scripts/licences.py")
licences = importlib.util.module_from_spec(spec)
spec.loader.exec_module(licences)


def test_every_locked_package_is_listed_with_its_version_and_a_licence():
    page = (ROOT / "docs/LICENSES.md").read_text(encoding="utf-8")
    rows = {
        name: (version, text)
        for name, version, text in re.findall(
            r"^\| ([a-z0-9-]+) \| ([0-9][^ ]*) \| (.+) \|$", page, re.M
        )
    }
    wanted = licences.packages()
    assert {name: row[0] for name, row in rows.items()} == wanted and len(wanted) > 60
    assert not [name for name, row in rows.items() if "UNKNOWN" in row[1] or not row[1].strip()]


def test_only_the_optional_graphics_packages_are_not_free():
    page = (ROOT / "docs/LICENSES.md").read_text(encoding="utf-8")
    closed = re.findall(r"^\| ([a-z0-9-]+) \| .*NVIDIA's own", page, re.M)
    assert sorted(closed) == ["nvidia-cublas-cu12", "nvidia-cuda-nvrtc-cu12", "nvidia-cudnn-cu12"]
    assert "ui/fonts/*.woff2" in page
    for font in ("Hanken Grotesk", "Newsreader", "Geist Mono", "Figtree"):
        assert font in page
    assert len(list((ROOT / "src/zoro/shell/ui/fonts").glob("OFL-*.txt"))) == 4


def test_the_licence_is_the_gpl_and_the_package_says_so():
    assert "GNU GENERAL PUBLIC LICENSE" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert 'license = "GPL-3.0-or-later"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
