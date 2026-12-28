"""P3: measured WCAG 2.1 contrast of the design tokens, light and dark, every accent."""

import re
from pathlib import Path

import pytest

CSS = (Path(__file__).parents[1] / "src" / "zoro" / "shell" / "ui" / "app.css").read_text(
    encoding="utf-8"
)
ACCENTS = ("amber", "coral", "teal", "violet", "sky")


def block(selector: str) -> dict[str, str]:
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, selector
    return dict(re.findall(r"(--[a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", match.group(1)))


def tokens(scheme: str, accent: str) -> dict[str, str]:
    values = block(":root")
    if scheme == "light":  # Dark is the base (D165).
        values.update(block(':root[data-scheme="light"]'))
    if accent != "amber":
        values.update(block(f':root[data-accent="{accent}"]'))
        if scheme == "light":
            values.update(block(f':root[data-scheme="light"][data-accent="{accent}"]'))
    return values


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
    ("--accent-text", "--accent-soft"),
    ("--accent-ink", "--accent"),
    ("--danger-text", "--danger-soft"),
    ("--danger-text", "--surface"),
    ("--ok-text", "--ok-soft"),
    ("--bg", "--text"),  # The toast is inverted.
]
UI_PAIRS = [("--line-strong", "--surface"), ("--line-strong", "--bg"), ("--accent-text", "--bg")]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("accent", ACCENTS)
def test_text_meets_wcag_aa(scheme, accent):
    values = tokens(scheme, accent)
    failures = [
        (fg, bg, round(ratio(values[fg], values[bg]), 2))
        for fg, bg in TEXT_PAIRS
        if ratio(values[fg], values[bg]) < 4.5
    ]
    assert failures == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("accent", ACCENTS)
def test_controls_and_focus_ring_meet_3_to_1(scheme, accent):
    values = tokens(scheme, accent)
    failures = [
        (fg, bg, round(ratio(values[fg], values[bg]), 2))
        for fg, bg in UI_PAIRS
        if ratio(values[fg], values[bg]) < 3.0
    ]
    assert failures == []


def report() -> list[str]:
    """For the Phase U report: the lowest ratio per scheme and accent."""
    lines = []
    for scheme in ("light", "dark"):
        for accent in ACCENTS:
            values = tokens(scheme, accent)
            worst = min(TEXT_PAIRS, key=lambda pair: ratio(values[pair[0]], values[pair[1]]))
            lines.append(
                f"{scheme} {accent}: lowest text pair {worst[0]} on {worst[1]} = "
                f"{ratio(values[worst[0]], values[worst[1]]):.2f}"
            )
    return lines


if __name__ == "__main__":
    print("\n".join(report()))
