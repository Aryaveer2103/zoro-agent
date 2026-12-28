"""Builds installer/zoro.ico from installer/icon.svg (dev tool; Playwright's Chromium renders).

    uv run python installer/make_icon.py
An ICO may hold PNG images (Windows Vista and later): 256, 48, 32 and 16 px.
"""

import struct
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parents[1]
SIZES = (256, 48, 32, 16)


def main() -> None:
    svg = (ROOT / "installer" / "icon.svg").read_text(encoding="utf-8")
    images = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for size in SIZES:
            page = browser.new_page(viewport={"width": size, "height": size})
            page.set_content(
                "<html><body style='margin:0;background:transparent'>"
                f"<div style='width:{size}px;height:{size}px'>{svg}</div></body></html>"
            )
            page.locator("svg").evaluate(
                f"s => {{ s.style.width='{size}px'; s.style.height='{size}px'; }}"
            )
            images.append(page.locator("div").screenshot(omit_background=True))
            page.close()
        browser.close()
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries, data = b"", b""
    for size, png in zip(SIZES, images, strict=True):
        side = 0 if size == 256 else size
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    (ROOT / "installer" / "zoro.ico").write_bytes(header + entries + data)
    (ROOT / "installer" / "zoro.png").write_bytes(images[0])
    print(f"zoro.ico: {len(header + entries + data)} bytes")


if __name__ == "__main__":
    main()
