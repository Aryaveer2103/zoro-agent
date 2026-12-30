"""Colours of the window (D230): every scheme, dark and light, from the same few steps in OKLCH.

A scheme is a hue, how much of it the greys carry, and one accent. Text is moved until it can be
read (WCAG 2.1 AA), so a new scheme, or the person's own two colours, can never hide words.
"""

import math
import re

HEX = re.compile(r"#[0-9a-f]{6}")
# name: (hue of the greys, their colour, accent on dark, accent on light)
SCHEMES = {
    "zoro": (55, 0.007, "#e2372b", "#e2372b"),
    "ember": (45, 0.022, "#ff8a3d", "#d9601a"),
    "ocean": (240, 0.034, "#4db3ff", "#1477d4"),
    "forest": (158, 0.022, "#45cf8f", "#17864f"),
    "plum": (315, 0.030, "#c98bff", "#8a45d6"),
    "rose": (5, 0.022, "#ff7d9c", "#d43a63"),
    "sand": (82, 0.026, "#e6b45c", "#a86f12"),
    "slate": (265, 0.016, "#8f9bff", "#4c56d8"),
    "midnight": (225, 0.0, "#2fd6e0", "#0b7f8c"),
    "carbon": (250, 0.004, "#ffd400", "#ffd400"),
}
DARK = {
    "bg": 0.185, "surface": 0.225, "surface-2": 0.265, "surface-3": 0.325, "line": 0.3,
    "line-strong": 0.56, "text": 0.955, "text-2": 0.83, "text-3": 0.725,
}  # fmt: skip
LIGHT = {
    "bg": 0.977, "surface": 0.997, "surface-2": 0.95, "surface-3": 0.905, "line": 0.915,
    "line-strong": 0.61, "text": 0.235, "text-2": 0.41, "text-3": 0.49,
}  # fmt: skip


def to_hex(light: float, colour: float, hue: float) -> str:
    """OKLCH to sRGB; a colour the screen cannot show loses chroma, not lightness."""
    while True:
        a, b = colour * math.cos(math.radians(hue)), colour * math.sin(math.radians(hue))
        l_ = (light + 0.3963377774 * a + 0.2158037573 * b) ** 3
        m_ = (light - 0.1055613458 * a - 0.0638541728 * b) ** 3
        s_ = (light - 0.0894841775 * a - 1.2914855480 * b) ** 3
        rgb = (
            4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
            -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
            -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_,
        )
        if colour <= 0 or all(-0.0005 <= c <= 1.0005 for c in rgb):
            break
        colour = max(0.0, colour - 0.004)
    clipped = [min(max(c, 0.0), 1.0) for c in rgb]
    coded = [12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055 for c in clipped]
    return "#" + "".join(f"{round(c * 255):02x}" for c in coded)


def to_oklch(colour: str) -> tuple[float, float, float]:
    r, g, b = _linear(colour)
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    light = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return light, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def _linear(colour: str) -> list[float]:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    return [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]


def ratio(a: str, b: str) -> float:
    lums = [0.2126 * r + 0.7152 * g + 0.0722 * bb for r, g, bb in (_linear(a), _linear(b))]
    return (max(lums) + 0.05) / (min(lums) + 0.05)


def readable(colour: str, grounds: list[str], step: float, least: float = 4.6) -> str:
    """The same hue, lighter or darker until it can be read on every ground."""
    light, chroma, hue = to_oklch(colour)
    while min(ratio(colour, g) for g in grounds) < least and 0 <= light + step <= 1:
        light += step
        colour = to_hex(light, chroma, hue)
    return colour


def scheme(name: str, dark: bool) -> dict[str, str]:
    hue, tone, on_dark, on_light = SCHEMES[name]
    floor = {"midnight": 0.0, "carbon": 0.15}.get(name) if dark else None
    return tokens(hue, tone, on_dark if dark else on_light, dark, floor)


def own(base: str, accent: str, dark: bool) -> dict[str, str]:
    """The person's two colours, or their desktop's: the ground keeps its hue and, when it is as
    dark or light as it has to be, its own lightness. Everything written on it stays readable."""
    light, chroma, hue = to_oklch(base)
    floor = light if (light <= 0.3 if dark else light >= 0.93) else None
    return tokens(hue, min(chroma, 0.06 if dark else 0.03), accent, dark, floor)


def tokens(
    hue: float, tone: float, accent: str, dark: bool, floor: float | None = None
) -> dict[str, str]:
    steps = dict(DARK if dark else LIGHT)
    if floor is not None and dark:
        shift = max(floor, 0.15) - steps["bg"]
        steps |= {"bg": floor, "surface": steps["surface"] + shift}
        steps |= {k: steps[k] + shift for k in ("surface-2", "surface-3", "line")}
    out = {}
    for key, light in steps.items():
        extra = 0.6 if key.startswith("text") else 1.0
        out[key] = to_hex(light, tone * extra, hue)
    _, chroma, accent_hue = to_oklch(accent)
    soft = to_hex(0.29 if dark else 0.94, min(chroma, 0.06 if dark else 0.045), accent_hue)
    step = 0.01 if dark else -0.01
    grounds = [out["bg"], out["surface"], out["surface-2"]]
    for key in ("text-2", "text-3"):
        out[key] = readable(out[key], grounds, step)
    out["line-strong"] = readable(out["line-strong"], grounds, step, 3.05)
    ink = max(("#ffffff", "#16100e"), key=lambda c: ratio(c, accent))
    if ratio(ink, accent) < 4.5:
        ink = "#000000"
    red = to_hex(0.74 if dark else 0.5, 0.17, 25)
    green = to_hex(0.78 if dark else 0.48, 0.13, 155)
    out |= {
        "accent": accent,
        "accent-ink": ink,
        "accent-soft": soft,
        "accent-text": readable(accent, [*grounds, soft], step),
        "danger-soft": to_hex(0.28 if dark else 0.94, 0.06 if dark else 0.03, 25),
        "ok-soft": to_hex(0.28 if dark else 0.95, 0.05 if dark else 0.04, 155),
    }
    out["danger-text"] = readable(red, [*grounds, out["danger-soft"]], step)
    out["ok-text"] = readable(green, [*grounds, out["ok-soft"]], step)
    return out
