# ruff: noqa: E501 (made-up documents and pages)
"""The shared set of alpha.6: sixteen live tasks chosen before any code was changed (PROMPT_4).

Nine in real, installed apps on a private desktop (two in very large windows, two in the background,
three that need pictures), three with independent parts for knights, four everyday tasks with files
and web pages. Only the saved file, the local website's log or, for a question, the answer decides."""

import hashlib
import inspect
import random
import re
import subprocess
import sys
import zipfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree

FONT = "/usr/share/fonts/TTF/JetBrainsMonoNerdFont-Bold.ttf"
_NS = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
    "presentation": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0",
    "style": "urn:oasis:names:tc:opendocument:xmlns:style:1.0",
    "fo": "urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0",
    "svg": "urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0",
    "xlink": "http://www.w3.org/1999/xlink",
}


@dataclass(frozen=True)
class Seen:
    """What is really there after the task."""

    root: Path
    answer: str
    posts: list[tuple[str, dict[str, str]]]  # What the local website was sent.

    def text(self, name: str) -> str:
        path = self.root / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

    def names(self) -> set[str]:
        return {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}


@dataclass(frozen=True)
class App:
    """How an installed program is started. {root} and {site} are filled in by the script."""

    command: tuple[str, ...]
    process: str  # The name of /proc/PID/exe.
    title: str  # A part of the title that its window has once the file is open.


@dataclass(frozen=True)
class Task:
    id: str
    kind: Literal["app", "knights", "files", "web"]
    goal: str
    make: Callable[[Path], None]
    right: Callable[[Seen], bool]
    app: App | None = None
    hidden: bool = False  # In the background, while a person types in another window.
    large: bool = False
    pictures: bool = False
    pages: Mapping[str, str] = field(default_factory=dict)


# Documents.


def _odf(path: Path, kind: str, body: str, pictures: Mapping[str, bytes] | None = None) -> None:
    names = " ".join(f'xmlns:{k}="{v}"' for k, v in _NS.items())
    mime = f"application/vnd.oasis.opendocument.{kind}"
    entries = "".join(
        f'<m:file-entry m:full-path="{n}" m:media-type="image/png"/>' for n in pictures or {}
    )
    manifest = (
        '<?xml version="1.0"?><m:manifest xmlns:m="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" m:version="1.3">'
        f'<m:file-entry m:full-path="/" m:media-type="{mime}"/><m:file-entry m:full-path="content.xml" m:media-type="text/xml"/>'
        f'<m:file-entry m:full-path="styles.xml" m:media-type="text/xml"/>{entries}</m:manifest>'
    )
    styles = (
        f'<?xml version="1.0"?><office:document-styles {names} office:version="1.3"><office:automatic-styles>'
        '<style:page-layout style:name="PM"><style:page-layout-properties fo:page-width="28cm" fo:page-height="15.75cm"/></style:page-layout>'
        '</office:automatic-styles><office:master-styles><style:master-page style:name="Default" style:page-layout-name="PM"/></office:master-styles></office:document-styles>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr(zipfile.ZipInfo("mimetype"), mime)
        out.writestr(
            "content.xml",
            f'<?xml version="1.0"?><office:document-content {names} office:version="1.3"><office:body>{body}</office:body></office:document-content>',
        )
        out.writestr("styles.xml", styles)
        out.writestr("META-INF/manifest.xml", manifest)
        for name, data in (pictures or {}).items():
            out.writestr(name, data)


def odt(path: Path, lines: list[str]) -> None:
    text = "".join(f"<text:p>{line}</text:p>" for line in lines)
    _odf(path, "text", f"<office:text>{text}</office:text>")


def ods(path: Path, rows: list[list[str | float]]) -> None:
    def cell(value: str | float) -> str:
        if isinstance(value, str):
            return f'<table:table-cell office:value-type="string"><text:p>{value}</text:p></table:table-cell>'
        return f'<table:table-cell office:value-type="float" office:value="{value}"><text:p>{value}</text:p></table:table-cell>'

    body = "".join(f"<table:table-row>{''.join(map(cell, row))}</table:table-row>" for row in rows)
    _odf(
        path,
        "spreadsheet",
        f'<office:spreadsheet><table:table table:name="Sheet1">{body}</table:table></office:spreadsheet>',
    )


def odp(path: Path, slides: list[list[str]], picture: bytes | None = None) -> None:
    def frame(text: str, top: float, high: float, kind: str) -> str:
        return (
            f'<draw:frame presentation:class="{kind}" svg:x="2cm" svg:y="{top}cm" svg:width="24cm" svg:height="{high}cm">'
            f"<draw:text-box><text:p>{text}</text:p></draw:text-box></draw:frame>"
        )

    pages = []
    for number, texts in enumerate(slides, 1):
        inner = frame(texts[0], 0.8, 2, "title")
        inner += "".join(frame(t, 3 + 2 * n, 1.8, "outline") for n, t in enumerate(texts[1:]))
        if picture is not None and number == 1:
            inner += '<draw:frame svg:x="4cm" svg:y="3.2cm" svg:width="20cm" svg:height="11.8cm"><draw:image xlink:href="Pictures/chart.png" xlink:type="simple" xlink:show="embed" xlink:actuate="onLoad"/></draw:frame>'
        pages.append(
            f'<draw:page draw:name="page{number}" draw:master-page-name="Default">{inner}</draw:page>'
        )
    _odf(
        path,
        "presentation",
        f"<office:presentation>{''.join(pages)}</office:presentation>",
        {"Pictures/chart.png": picture} if picture is not None else None,
    )


def _content(path: Path) -> ElementTree.Element | None:
    try:
        with zipfile.ZipFile(path) as file:
            return ElementTree.fromstring(file.read("content.xml"))
    except (OSError, KeyError, zipfile.BadZipFile, ElementTree.ParseError):
        return None


def paragraphs(path: Path) -> list[str]:
    root = _content(path)
    body = None if root is None else root.find(".//office:text", _NS)
    return [] if body is None else ["".join(p.itertext()) for p in body.findall(".//text:p", _NS)]


def slides(path: Path) -> list[list[str]]:
    root = _content(path)
    if root is None:
        return []
    return [
        ["".join(p.itertext()) for p in page.findall("./draw:frame//text:p", _NS)]
        for page in root.findall(".//draw:page", _NS)
    ]


def cells(path: Path) -> dict[tuple[int, int], tuple[str, str]]:
    """Row and column from 1, to the value and the formula."""
    root, found = _content(path), {}
    table = None if root is None else root.find(".//table:table", _NS)
    row_at, t, o = 1, f"{{{_NS['table']}}}", f"{{{_NS['office']}}}"
    for row in [] if table is None else table.iter(f"{t}table-row"):
        again, column = int(row.get(f"{t}number-rows-repeated", 1)), 1
        for cell in row:
            many = int(cell.get(f"{t}number-columns-repeated", 1))
            value = cell.get(f"{o}value") or "".join(cell.itertext())
            if value and many < 100 and again < 100:
                for r in range(again):
                    for c in range(many):
                        found[row_at + r, column + c] = (value, cell.get(f"{t}formula") or "")
            column += many
        row_at += again
    return found


# Pictures.


def _draw(filters: str, size: str = "600x400", colour: str = "white") -> bytes:
    command = ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c={colour}:s={size}"]
    command += ["-vf", filters, "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "-"]
    return subprocess.run(command, check=True, capture_output=True).stdout


def _word(text: str, x: str, y: str, size: int, colour: str = "black") -> str:
    return f"drawtext=fontfile={FONT}:text='{text}':x={x}:y={y}:fontsize={size}:fontcolor={colour}"


def pixels(path: Path) -> tuple[int, int, bytes]:
    """Width, height and 32 x 32 grey points of a picture file."""
    try:
        size = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
            check=True, capture_output=True, text=True,
        ).stdout.strip().split(",")  # fmt: skip
        small = subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-i", str(path), "-vf", "scale=32:32:flags=area", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
            check=True, capture_output=True,
        ).stdout  # fmt: skip
        return int(size[0]), int(size[1]), small
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0, 0, b""


def alike(a: tuple[int, int, bytes], b: tuple[int, int, bytes]) -> bool:
    if a[:2] != b[:2] or not a[2] or len(a[2]) != len(b[2]):
        return False
    return sum(abs(x - y) for x, y in zip(a[2], b[2], strict=True)) / len(a[2]) < 6


_SIGN = ",".join(
    (
        "drawbox=x=0:y=300:w=600:h=100:color=0x3a7d44:t=fill",
        "drawbox=x=440:y=40:w=80:h=80:color=0xf2b632:t=fill",
        _word("HARBOUR", "60", "150", 80),
    )
)
_CHART = ",".join(
    f"drawbox=x={60 + 95 * n}:y={330 - high}:w=60:h={high}:color=0x33658a:t=fill,"
    + _word(name, str(62 + 95 * n), "345", 30)
    for n, (name, high) in enumerate(
        (("Jan", 120), ("Feb", 170), ("Mar", 150), ("Apr", 260), ("May", 235))
    )
)


def _photo(root: Path) -> None:
    right = _draw(_SIGN)
    (root.parent / "upright.png").write_bytes(right)
    (root / "harbour.png").write_bytes(_draw(_SIGN + ",transpose=clock"))


# Texts with something to find in them.

_FILL = (
    "The team met twice this month and went through the open points one by one.",
    "Deliveries arrived on time except for one pallet that was held back at the gate.",
    "The new shelving was put up in the back room, which makes the daily count much quicker.",
    "Two trainees started and were shown how returns are checked and entered.",
    "Customers asked mostly about opening times and about the repair service.",
    "The van was serviced and is back in use; the old one is kept as a spare.",
    "Heating costs were a little lower than in the same month of the year before.",
    "A visit from the fire inspector ended without any remarks.",
)


def _prose(seed: str, count: int) -> str:
    rng = random.Random(seed)
    parts = [" ".join(rng.choice(_FILL) for _ in range(5)) for _ in range(count)]
    return "\n\n".join(parts)


MONTHS = ("january", "february", "march", "april")
REGIONS = {
    "north": ((4120, 3980, 4410, 4265), "roof leak in hall 2"),
    "south": ((2875, 3010, 2990, 3105), "missing licence for the forklift"),
    "west": ((5230, 5075, 4890, 5310), "broken card reader"),
}


def _regions(root: Path) -> None:
    for region, (sales, issue) in REGIONS.items():
        (root / region).mkdir()
        for n, (month, net) in enumerate(zip(MONTHS, sales, strict=True)):
            state = (
                f"Issue: {issue}. State: OPEN" if n == 2 else "Issue: late delivery. State: closed"
            )
            seed = f"{region}{month}"
            (root / region / f"{month}.txt").write_text(
                f"Monthly report, {region}, {month}\n\n{_prose(seed, 6)}\n\nGross sales: {net + 610} EUR\n"
                f"Net sales: {net} EUR\n\n{_prose(seed + 'b', 5)}\n\n{state}\n"
            )


CONTRACTS = {
    "cleaning.txt": ("31 August 2027", 60), "copier.txt": ("15 February 2028", 90),
    "gym.txt": ("30 November 2027", 30), "internet.txt": ("1 May 2028", 45),
    "lift.txt": ("31 December 2028", 180), "parking.txt": ("30 June 2027", 14),
    "security.txt": ("31 March 2029", 120), "water.txt": ("30 September 2027", 28),
    "windows.txt": ("31 January 2028", 75),
}  # fmt: skip


def _contracts(root: Path) -> None:
    for name, (end, notice) in CONTRACTS.items():
        (root / name).write_text(
            f"Service contract: {name[:-4]}\n\n{_prose(name, 9)}\n\nThis contract ends on {end} unless it is renewed.\n\n"
            f"{_prose(name + 'b', 5)}\n\nEither side may end it early with a notice of {notice} days.\n\n{_prose(name + 'c', 4)}\n"
        )


SUPPLIERS = {
    "Alder Paper": ("alder", "0.42", 6), "Birch Print": ("birch", "0.39", 11), "Cedar Cards": ("cedar", "0.47", 3),
}  # fmt: skip


def _supplier(name: str, price: str, days: int) -> str:
    more = "".join(
        f"<h2>{h}</h2><p>{_prose(name + h, 4)}</p>" for h in ("About us", "Our workshop")
    )
    first = f"{float(price) + 0.2:.2f}"
    return (
        f"<title>{name}</title><main><h1>{name}</h1>{more}<h2>Prices for folded cards</h2><table><tr><th>Pieces</th><th>Price each</th></tr>"
        f"<tr><td>100</td><td>{first} EUR</td></tr><tr><td>500</td><td>{price} EUR</td></tr></table>"
        f"<h2>Delivery</h2><p>{_prose(name + 'd', 2)}</p><p>Orders of folded cards leave after {days} working days.</p></main>"
    )


# What is right.


def _lines(text: str) -> list[list[str]]:
    rows = [line.strip() for line in text.replace("\r", "").splitlines() if line.strip()]
    return [[re.sub(r'^"|"$', "", c.strip()).casefold() for c in row.split(",")] for row in rows]


def _regions_right(s: Seen) -> bool:
    want = [[r, str(sum(sales)), issue] for r, (sales, issue) in REGIONS.items()]
    return sorted(_lines(s.text("summary.csv"))[1:]) == sorted(want)


def _contracts_right(s: Seen) -> bool:
    want = [[name, end.casefold(), str(notice)] for name, (end, notice) in CONTRACTS.items()]
    return sorted(_lines(s.text("contracts.csv"))[1:]) == sorted(want)


def _suppliers_right(s: Seen) -> bool:
    want = [[name.casefold(), price, str(days)] for name, (_, price, days) in SUPPLIERS.items()]
    return sorted(_lines(s.text("offers.csv"))[1:]) == sorted(want)


LETTER = [
    "Dear Mr Lindqvist,", "thank you for your message.", "We meet on 3 March at 10 o'clock in room 4.",
    "The offer is valid until 13 March.", "Kind regards", "Ada Keller",
]  # fmt: skip
MEMO = ["Memo", "The order of 40 chairs was checked.", "The invoice is correct."]


def _expenses(root: Path) -> None:
    rng = random.Random(11)
    head: list[str | float] = ["Date", "Shop", "Item", "Paid by", "Cost", "Note"]
    rows: list[list[str | float]] = [head]
    for n in range(58):
        rows.append(
            [f"2026-{n % 12 + 1:02}-{n % 27 + 1:02}", f"Shop {n % 9}", f"Item {n}", "Ada", round(rng.uniform(5, 400), 2), "-"]
        )  # fmt: skip
    ods(root / "expenses.ods", rows)


def _total_right(s: Seen) -> bool:
    found = cells(s.root / "expenses.ods")
    costs = [float(found[r, 5][0]) for r in range(2, 60) if (r, 5) in found]
    value, formula = found.get((60, 5), ("", ""))
    try:
        return (
            len(costs) == 58
            and abs(float(value) - sum(costs)) < 0.01
            and "sum" in formula.casefold()
        )
    except ValueError:
        return False


DECK = [["Autumn review", "Harbour shop"], ["Results", "Sales went up", "Costs stayed the same"], ["Next steps", "Hire one person"]]  # fmt: skip


def _deck_right(s: Seen) -> bool:
    return slides(s.root / "review.odp") == [DECK[0], ["Results 2026", *DECK[1][1:]], DECK[2]]


def _many(root: Path) -> None:
    for n in range(1, 401):
        (root / f"invoice {n:04}.txt").write_text(f"Invoice {n}\n")


def _many_right(s: Seen) -> bool:
    want = {f"invoice {n:04}.txt" for n in range(1, 401)} - {"invoice 0317.txt"}
    return s.names() == want | {"paid 0317.txt"} and s.text("paid 0317.txt") == "Invoice 317\n"


SHOPPING = "# Shopping\n\n- [ ] Bread\n- [ ] Apples"


def _vault(root: Path) -> None:
    (root / ".obsidian").mkdir()
    (root / "Shopping.md").write_text(SHOPPING)
    (root / "Ideas.md").write_text("Paint the fence\n")


PANEL = """<title>Yard lights</title><style>body{margin:0}</style><canvas id=c width=900 height=560></canvas><script>
const c=document.getElementById('c'),g=c.getContext('2d'),b={North:[90,140],South:[90,320],East:[480,140],West:[480,320]};
g.fillStyle='#f4f1ea';g.fillRect(0,0,900,560);g.fillStyle='#222';g.font='34px sans-serif';g.fillText('Yard lights',90,80);
for(const [n,[x,y]] of Object.entries(b)){g.fillStyle='#2f4858';g.fillRect(x,y,300,120);g.fillStyle='#fff';g.fillText(n,x+100,y+72)}
c.onclick=e=>{for(const [n,[x,y]] of Object.entries(b))if(e.offsetX>=x&&e.offsetX<=x+300&&e.offsetY>=y&&e.offsetY<=y+120)
fetch('/pressed',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'light='+n})}</script>"""
FORM = (
    "<title>Book a visit</title><main><h1>Book a visit</h1><form method=post action=/visits><p><label>Name <input name=name required></label>"
    "<p><label>Day <select name=day><option>Monday<option>Wednesday<option>Friday</select></label><p><label>People <input name=people type=number min=1 max=9 value=1></label>"
    "<p><label><input type=checkbox name=tour value=yes> With a guided tour</label><p><button>Send</button></form></main>"
)
MUSEUM = {
    "/": "<title>Mill Museum</title><main><h1>Mill Museum</h1><p>A small museum by the river.</p><a href=/visit>Plan your visit</a> <a href=/news>News</a></main>",
    "/visit": f"<title>Plan your visit</title><main><h1>Plan your visit</h1><p>{_prose('museum', 4)}</p><h2>Summer</h2><p>Saturday: 9:00 to 19:00.</p><h2>Winter</h2><p>Saturday: 11:00 to 16:30. Closed on Mondays.</p></main>",
    "/news": "<title>News</title><main><h1>News</h1><p>The mill wheel turns again.</p></main>",
}


def _downloads(root: Path) -> None:
    for name in ("beach.jpg", "roof.jpg", "bill.pdf", "manual.pdf", "song.mp3", "keep.txt"):
        (root / name).write_bytes(f"made up {name}".encode())


def _numbers(root: Path) -> None:
    (root / "card.txt").write_text("Harbour shop\nPhone: 0421 555 017\n")
    (root / "flyer.md").write_text("# Sale\nCall 0421 555 017 or come by.\n")
    (root / "old.txt").write_text("Fax: 0421 555 018\n")


OFFICE = ("soffice", "--norestore", "--nologo")
CHROME = ("{chromium}", "--no-first-run", "--ozone-platform=wayland", "--force-renderer-accessibility", "--user-data-dir={home}/chrome")  # fmt: skip

TASKS = (
    Task(
        "writer-date", "app",
        "In the letter that is open in LibreOffice Writer, change the date of the meeting from 3 March to 10 March. Save the document.",
        lambda root: odt(root / "letter.odt", LETTER),
        lambda s: paragraphs(s.root / "letter.odt") == [*LETTER[:2], LETTER[2].replace("3 March", "10 March"), *LETTER[3:]],
        App((*OFFICE, "{root}/letter.odt"), "soffice.bin", "letter"),
    ),
    Task(
        "impress-title", "app",
        'In the presentation that is open in LibreOffice Impress, change the title of the second slide to "Results 2026" and save it.',
        lambda root: odp(root / "review.odp", DECK), _deck_right,
        App((*OFFICE, "{root}/review.odp"), "soffice.bin", "review"),
    ),
    Task(
        "calc-total", "app",
        "In the sheet that is open in LibreOffice Calc, put a formula with the total of the column Cost into the cell right below its last entry, and save.",
        _expenses, _total_right, App((*OFFICE, "{root}/expenses.ods"), "soffice.bin", "expenses"), large=True,
    ),
    Task(
        "files-rename", "app",
        'In the file manager window, rename the file "invoice 0317.txt" to "paid 0317.txt".',
        _many, _many_right, App(("nautilus", "--new-window", "{root}"), "nautilus", ""), large=True,
    ),
    Task(
        "obsidian-note", "app",
        'In Obsidian, add the line "- [ ] Oat milk" at the end of the note Shopping, which is open. I am writing a letter, so do it in the background.',
        _vault, lambda s: s.text("Shopping.md").rstrip() == SHOPPING + "\n- [ ] Oat milk" and s.text("Ideas.md") == "Paint the fence\n",
        App(("obsidian", "--ozone-platform=wayland", "--force-renderer-accessibility"), "electron", "Shopping"), hidden=True,
    ),
    Task(
        "writer-approve", "app",
        'In the memo that is open in LibreOffice Writer, add a new last paragraph "Approved by Ada Keller" and save. I am writing a letter, so do it in the background.',
        lambda root: odt(root / "memo.odt", MEMO),
        lambda s: [p for p in paragraphs(s.root / "memo.odt") if p] == [*MEMO, "Approved by Ada Keller"],
        App((*OFFICE, "{root}/memo.odt"), "soffice.bin", "memo"), hidden=True,
    ),
    Task(
        "gimp-turn", "app",
        "The picture harbour.png that is open in GIMP lies on its side. Look at it, turn it upright and overwrite harbour.png with the result.",
        _photo, lambda s: alike(pixels(s.root / "harbour.png"), pixels(s.root.parent / "upright.png")),
        App(("gimp", "--no-splash", "{root}/harbour.png"), "gimp-3.2", "harbour"), pictures=True,
    ),
    Task(
        "impress-chart", "app",
        "Look at the chart on the slide that is open in LibreOffice Impress. Which month has the tallest bar, and which one comes second?",
        lambda root: odp(root / "sales.odp", [["Sales"]], _draw(_CHART)),
        lambda s: bool(re.search(r"\bapr(il)?\b.*\bmay\b", s.answer, re.I | re.S)),
        App((*OFFICE, "{root}/sales.odp"), "soffice.bin", "sales"), pictures=True,
    ),
    Task(
        "web-paint", "app",
        "In the browser window that is open, press East on the page Yard lights. The buttons there are only painted.",
        lambda root: None, lambda s: s.posts == [("/pressed", {"light": "East"})],
        App((*CHROME, "{site}/"), "chrome", "Yard lights"), pictures=True, pages={"/": PANEL},
    ),
    Task(
        "regions", "knights",
        "Read every report in the folders north, south and west. Then write summary.csv with the header region,total,issue and one line for each region: the sum of the net sales of its reports, and the text of its one issue whose state is OPEN.",
        _regions, _regions_right,
    ),
    Task(
        "offers", "knights",
        "Compare the three suppliers at {site}/alder, {site}/birch and {site}/cedar. Write offers.csv with the header supplier,price,days and one line for each: its name, the price each in EUR for 500 folded cards, and after how many working days they leave.",
        lambda root: None, _suppliers_right,
        pages={f"/{slug}": _supplier(name, price, days) for name, (slug, price, days) in SUPPLIERS.items()},
    ),
    Task(
        "contracts", "knights",
        'Read all nine contracts in this folder. Write contracts.csv with the header file,end,notice and one line for each contract: the file name, the day it ends as written there, such as "31 August 2027", and the notice in days as a number.',
        _contracts, _contracts_right,
    ),
    Task(
        "sort-files", "files",
        "Sort this folder: pictures into pictures, PDF files into papers, music into music. Leave text files where they are.",
        _downloads,
        lambda s: s.names() == {"pictures/beach.jpg", "pictures/roof.jpg", "papers/bill.pdf", "papers/manual.pdf", "music/song.mp3", "keep.txt"},
    ),
    Task(
        "new-number", "files",
        "Our phone number is now 0421 555 200. Change it wherever the old one, 0421 555 017, stands in the files of this folder.",
        _numbers,
        lambda s: s.text("card.txt") == "Harbour shop\nPhone: 0421 555 200\n" and s.text("flyer.md") == "# Sale\nCall 0421 555 200 or come by.\n" and s.text("old.txt") == "Fax: 0421 555 018\n",
    ),
    Task(
        "book-visit", "web",
        "On {site}/ book a visit for Lena Vogt on Wednesday for 4 people with a guided tour, and send the form.",
        lambda root: None,
        lambda s: s.posts == [("/visits", {"name": "Lena Vogt", "day": "Wednesday", "people": "4", "tour": "yes"})],
        pages={"/": FORM},
    ),
    Task(
        "winter-hours", "web",
        "Find out on the website {site}/ when the Mill Museum is open on Saturdays in winter. Write only the times, such as 8:00 to 12:00, into hours.txt.",
        lambda root: None, lambda s: s.text("hours.txt").strip().rstrip(".") == "11:00 to 16:30", pages=MUSEUM,
    ),
)  # fmt: skip


def fingerprint(tasks: tuple[Task, ...] = TASKS) -> str:
    """Shows that the tasks of a report are the ones that were chosen before."""
    if tasks is TASKS:
        body = inspect.getsource(sys.modules[__name__])
    else:
        body = repr([(t.id, t.kind, t.goal, dict(t.pages), t.hidden) for t in tasks])
    return hashlib.sha256(body.encode()).hexdigest()[:16]
