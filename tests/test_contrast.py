"""P3: measured WCAG 2.1 contrast of the colour schemes, light and dark (D230)."""

import re
import subprocess
import sys
from pathlib import Path

import pytest

from zoro.persona.settings import PALETTES
from zoro.shell.palette import SCHEMES, own

ROOT = Path(__file__).parents[1]
CSS = (ROOT / "src/zoro/shell/ui/palettes.css").read_text(encoding="utf-8")
# The person's own two colours, on purpose hard to write on (D230).
OWN = {
    "own-red-green": ("#ff0000", "#00ff00"),
    "own-grey": ("#808080", "#7f7f7f"),
    "own-black": ("#000000", "#000000"),
    "own-white": ("#ffffff", "#ffffff"),
    "own-kame": ("#0b1426", "#f29a1f"),
}


def tokens(scheme: str, palette: str) -> dict[str, str]:
    if palette in OWN:
        computed = own(*OWN[palette], scheme == "dark")
        return {f"--{name}": colour for name, colour in computed.items()}
    tone = '[data-scheme="light"]' if scheme == "light" else ""
    start = re.escape(f':root[data-palette="{palette}"]{tone},')
    match = re.search(start + r"[^{]*\{([^}]*)\}", CSS)
    assert match, (scheme, palette)
    return dict(re.findall(r"(--[a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", match.group(1)))


def luminance(hex_colour: str) -> float:
    channels = [int(hex_colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def ratio(a: str, b: str) -> float:
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


TEXT_PAIRS = [
    (fg, bg)
    for fg in ("--text", "--text-2", "--text-3")
    for bg in ("--bg", "--surface", "--surface-2")
] + [
    ("--text", "--accent-soft"),
    ("--accent-text", "--bg"),
    ("--accent-text", "--surface"),
    ("--accent-text", "--surface-2"),
    ("--accent-text", "--accent-soft"),
    ("--danger-text", "--bg"),
    ("--accent-ink", "--accent"),
    ("--danger-text", "--danger-soft"),
    ("--danger-text", "--surface"),
    ("--ok-text", "--ok-soft"),
    ("--bg", "--text"),  # The toast is inverted.
]
UI_PAIRS = [("--line-strong", "--surface"), ("--line-strong", "--bg"), ("--accent-text", "--bg")]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("palette", [*SCHEMES, *OWN])
def test_text_meets_wcag_aa(scheme, palette):
    values = tokens(scheme, palette)
    failures = [
        (fg, bg, round(ratio(values[fg], values[bg]), 2))
        for fg, bg in TEXT_PAIRS
        if ratio(values[fg], values[bg]) < 4.5
    ]
    assert failures == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("palette", [*SCHEMES, *OWN])
def test_controls_and_focus_ring_meet_3_to_1(scheme, palette):
    values = tokens(scheme, palette)
    failures = [
        (fg, bg, round(ratio(values[fg], values[bg]), 2))
        for fg, bg in UI_PAIRS
        if ratio(values[fg], values[bg]) < 3.0
    ]
    assert failures == []


def test_the_style_sheet_holds_what_the_rules_say_and_settings_know_every_scheme():
    run = [sys.executable, str(ROOT / "scripts/make_palettes.py"), "--check"]
    assert subprocess.run(run, capture_output=True, timeout=30).returncode == 0
    assert set(PALETTES) == {*SCHEMES, "own", "desktop"}


def report() -> list[str]:
    """For the Phase U report: the lowest ratio per colour scheme."""
    lines = []
    for scheme in ("light", "dark"):
        for palette in [*SCHEMES, *OWN]:
            values = tokens(scheme, palette)
            worst = min(TEXT_PAIRS, key=lambda pair: ratio(values[pair[0]], values[pair[1]]))
            lines.append(
                f"{scheme} {palette}: lowest text pair {worst[0]} on {worst[1]} = "
                f"{ratio(values[worst[0]], values[worst[1]]):.2f}"
            )
    return lines


if __name__ == "__main__":
    print("\n".join(report()))
