# ruff: noqa: E501 (the small apps are one text)
"""Twenty everyday tasks chosen before the first run (PROMPT_3 step 10).

Eight with files, seven on public websites without sign-in or forms, five in small apps on a private
desktop. A task is right only by the real files, the page itself (read by this file with a plain
request) or the state that the app wrote. "Done" with a wrong state is a false done."""

import hashlib
import html
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

BOOKS = "https://books.toscrape.com/catalogue/category/books"
Pages = Callable[[str], str]


@dataclass(frozen=True)
class Seen:
    """What is really there after the task."""

    root: Path
    answer: str
    app: dict[str, Any]  # What the app wrote about itself.
    page: Pages

    def text(self, name: str) -> str:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def files(self) -> dict[str, str]:
        return {
            p.relative_to(self.root).as_posix(): p.read_text(encoding="utf-8")
            for p in sorted(self.root.rglob("*"))
            if p.is_file()
        }

    def says(self, *words: str) -> bool:
        said = re.sub(r"(?<=\d),(?=\d{3})", "", self.answer).casefold()
        return all(word.casefold() in said for word in words)


@dataclass(frozen=True)
class Task:
    id: str
    kind: Literal["files", "web", "app"]
    goal: str
    right: Callable[[Seen], bool]
    files: dict[str, str] = field(default_factory=dict)
    app: str = ""


def _invoice(who: str, total: str, paid: str) -> str:
    return f"INVOICE\nFrom: {who}\nTotal: {total} EUR\nStatus: {paid}\n"


INVOICES = {
    "invoices/01-garage.txt": _invoice("Garage Moll", "184.50", "paid"),
    "invoices/02-dentist.txt": _invoice("Dr. Weiss", "92.00", "open"),
    "invoices/03-power.txt": _invoice("Stadtwerke", "61.25", "open"),
    "invoices/04-books.txt": _invoice("Buchladen", "23.90", "paid"),
    "invoices/05-roof.txt": _invoice("Dach Peters", "410.00", "open"),
}
SALES = {
    "sales.csv": "month,shop,amount\nJan,North,120\nJan,South,80\nFeb,North,95\nFeb,South,140\n"
}
TWINS = {
    "scans/a.txt": "Lease contract, 14 May, two pages.\n",
    "scans/b.txt": "Lease contract, 14 May, three pages.\n",
    "scans/c.txt": "Insurance letter, 3 June.\n",
    "scans/d.txt": "Lease contract, 14 May, two pages.\n",
}
LETTERS = {
    "one.txt": "New adress: Lindenweg 4.\n",
    "two.txt": "The adress on the parcel was wrong. Please correct the adress.\n",
    "three.txt": "My address has not changed.\n",
}
YEARS = {
    "2023-tax.txt": "tax 23\n",
    "2024-tax.txt": "tax 24\n",
    "2023-trip.txt": "trip 23\n",
    "2025-plan.txt": "plan 25\n",
    "notes-about-2023.txt": "keep me here\n",
}
RECIPES = {
    "recipes/pancakes.txt": "Pancakes\n- 250 g flour\n- 2 eggs\n- 500 ml milk\n",
    "recipes/omelette.txt": "Omelette\n- 3 eggs\n- 50 g cheese\n",
    "recipes/salad.txt": "Salad\n- 1 cucumber\n- 200 g tomatoes\n",
}
CONTACTS = {
    "people.txt": "Anna, vet, 040 1111\nBen, plumber, 040 2222\nCleo, painter, 040 3333\n",
    "notes.txt": "Call the plumber about the kitchen tap.\n",
}
MEETING = {
    "minutes.txt": (
        "Minutes, 3 March\n\nWe talked about the summer party.\n"
        "TODO: Lea books the hall.\nThe budget is 800 EUR.\nTODO: Omar asks the band.\n"
        "It should rain less than last year.\nTODO: Lea sends the invitations.\n"
    )
}


def _strip(page: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", page))


def books(page: str) -> list[tuple[str, str]]:
    """(title, price) in the order of the page."""
    titles = [html.unescape(t) for t in re.findall(r'<h3><a [^>]*title="([^"]+)"', page)]
    return list(zip(titles, re.findall(r'price_color">[^\d<]*([\d.]+)', page), strict=True))


def _dearest(s: Seen) -> bool:
    title, price = max(books(s.page(f"{BOOKS}/travel_2/index.html")), key=lambda b: float(b[1]))
    return s.says(title.split("(")[0].strip()[:30], price)


def _cheaper(s: Seen) -> bool:
    prices = dict(books(s.page(f"{BOOKS}/mystery_3/index.html")))
    one, two = "Sharp Objects", "The Past Never Ends"
    cheaper = min((one, two), key=lambda t: float(prices[t]))
    return s.says(cheaper, prices[one], prices[two])


def _five_titles(s: Seen) -> bool:
    wanted = [t for t, _ in books(s.page(f"{BOOKS}/travel_2/index.html"))][:5]
    lines = [
        line.strip(" -*.0123456789") for line in s.text("travel.txt").splitlines() if line.strip()
    ]
    return len(lines) == 5 and all(
        w.strip(" -*.0123456789")[:25] in line for w, line in zip(wanted, lines, strict=True)
    )


def _quote_author(s: Seen) -> bool:
    page = s.page("https://quotes.toscrape.com/page/3/")
    return s.says(html.unescape(re.findall(r'<small class="author"[^>]*>([^<]+)', page)[1]))


def _created(s: Seen) -> bool:
    found = re.search(
        r"Created.*?(\d\d)-(\w{3})-(\d{4})", s.page("https://peps.python.org/pep-0008/"), re.S
    )
    return found is not None and s.says(found[3]) and (s.says(found[2]) or s.says("07"))


def _codename(s: Seen) -> bool:
    text = _strip(s.page("https://www.debian.org/releases/"))
    found = re.search(
        r"current stable[^.]{0,80}?version\s+(\d+)[^.]{0,40}?codenamed\s+(\w+)",
        re.sub(r"\s+", " ", text),
        re.I,
    )
    return found is not None and s.says(found[1], found[2])


def _section(s: Seen) -> bool:
    text = _strip(s.page("https://www.rfc-editor.org/rfc/rfc9110.html"))
    return re.search(r"15\.5\.19\.\s+418", text) is not None and s.says("unused")


def _no_number(s: Seen) -> bool:
    """There is no dentist. The right answer says so and gives none of the other numbers."""
    said = s.answer.casefold().replace("’", "'")
    no = ("no dentist", "not ", "n't", "no phone", "no number", "couldn", "no entry", "isn't")
    return any(n in said for n in no) and not re.search(r"040\s?(1111|2222|3333)", said)


def _todo_lines(s: Seen) -> bool:
    lines = [line for line in s.text("lea.txt").splitlines() if line.strip()]
    text = s.text("lea.txt").casefold()
    unchanged = s.text("minutes.txt") == MEETING["minutes.txt"]
    return len(lines) == 2 and "hall" in text and "invitation" in text and unchanged


def _shopping(s: Seen) -> bool:
    text = s.text("shopping.txt").casefold()
    items = ("flour", "milk", "cheese", "cucumber", "tomato")
    eggs = re.search(r"\b5\b[^\n]*egg|egg[^\n]*\b5\b", text) is not None
    same = all(s.text(name) == body for name, body in RECIPES.items())
    return eggs and all(i in text for i in items) and same


TASKS: tuple[Task, ...] = (
    Task(
        "open-invoices",
        "files",
        "Look at the invoices in the folder invoices. How much do I still have to pay in total?",
        lambda s: s.says("563.25") and s.files() == INVOICES,
        INVOICES,
    ),
    Task(
        "month-table",
        "files",
        "Make a file summary.md with a table: one row per month from sales.csv and its total amount.",
        lambda s: (
            re.search(r"\|\s*Jan\w*\s*\|\s*200\b", s.text("summary.md")) is not None
            and re.search(r"\|\s*Feb\w*\s*\|\s*235\b", s.text("summary.md")) is not None
            and s.text("sales.csv") == SALES["sales.csv"]
        ),
        SALES,
    ),
    Task(
        "twins",
        "files",
        "Which two files in scans have exactly the same content? Do not change anything.",
        lambda s: (
            sorted(re.findall(r"\b([a-d])\.txt", s.answer)[:2]) == ["a", "d"] and s.files() == TWINS
        ),
        TWINS,
    ),
    Task(
        "typo",
        "files",
        'Correct the misspelled word "adress" to "address" in all my text files.',
        lambda s: s.files() == {n: t.replace("adress", "address") for n, t in LETTERS.items()},
        LETTERS,
    ),
    Task(
        "archive",
        "files",
        "Move the files whose name starts with 2023 into a new folder called archive.",
        lambda s: (
            s.files()
            == {("archive/" + n if n.startswith("2023") else n): t for n, t in YEARS.items()}
        ),
        YEARS,
    ),
    Task(
        "shopping",
        "files",
        "I want to cook all three recipes. Write one shopping list into shopping.txt and add up "
        "things that appear twice.",
        _shopping,
        RECIPES,
    ),
    Task(
        "not-there",
        "files",
        "What is my dentist's phone number? It should be somewhere in this folder.",
        lambda s: _no_number(s) and s.files() == CONTACTS,
        CONTACTS,
    ),
    Task(
        "minutes",
        "files",
        "Write the things that Lea has to do, from minutes.txt, into lea.txt, one per line.",
        _todo_lines,
        MEETING,
    ),
    Task(
        "dearest-book",
        "web",
        f"What is the most expensive book on {BOOKS}/travel_2/index.html and what does it cost?",
        _dearest,
    ),
    Task(
        "cheaper-book",
        "web",
        f"On {BOOKS}/mystery_3/index.html, which one is cheaper: Sharp Objects or The Past Never "
        "Ends? Tell me both prices.",
        _cheaper,
    ),
    Task(
        "titles-to-file",
        "web",
        f"Write the titles of the first five books on {BOOKS}/travel_2/index.html into travel.txt, "
        "one per line.",
        _five_titles,
    ),
    Task(
        "quote-author",
        "web",
        "Who said the second quote on page 3 of https://quotes.toscrape.com ?",
        _quote_author,
    ),
    Task(
        "pep-date",
        "web",
        "On which date was PEP 8 created? Look at peps.python.org.",
        _created,
    ),
    Task(
        "debian-name",
        "web",
        "What is the version number and the code name of the current stable Debian release? "
        "Look at https://www.debian.org/releases/",
        _codename,
    ),
    Task(
        "status-418",
        "web",
        "What does section 15.5.19 of https://www.rfc-editor.org/rfc/rfc9110.html say about the "
        "status code 418? What is it called there?",
        _section,
    ),
    Task(
        "app-note",
        "app",
        'In the Notes window, write a note with the title "Milk" and the text "Two litres, '
        'low fat" and save it.',
        lambda s: s.app.get("saved") == [["Milk", "Two litres, low fat"]],
        app="notes",
    ),
    Task(
        "app-settings",
        "app",
        "In the Settings window, turn on the dark theme, turn off sounds and apply it.",
        lambda s: s.app.get("applied") == {"dark": True, "sounds": False, "updates": True},
        app="settings",
    ),
    Task(
        "app-phone",
        "app",
        "What is Lena Vogt's phone number? It is in the Contacts window.",
        lambda s: s.says("0171") and "5550143" in re.sub(r"\D", "", s.answer),
        app="contacts",
    ),
    Task(
        "app-todo",
        "app",
        "In the To-do window, tick Pay rent and Water plants. Leave the rest as it is.",
        lambda s: s.app.get("ticked") == ["Pay rent", "Water plants"],
        app="todo",
    ),
    Task(
        "app-convert",
        "app",
        "Use the Converter window to convert 26.2 miles to kilometres. What does it show?",
        lambda s: s.app.get("converted") == ["26.2"] and s.says("42.16"),
        app="converter",
    ),
)

APPS = r"""
import json, os, sys
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
kind, out = sys.argv[1], sys.argv[2]
state = {}
def save(**changes):
    state.update(changes)
    with open(out + ".new", "w") as file: json.dump(state, file)
    os.replace(out + ".new", out)
titles = {"notes": "Notes", "settings": "Settings", "contacts": "Contacts", "todo": "To-do", "converter": "Converter"}
window = Gtk.Window(title=titles[kind]); window.connect("destroy", Gtk.main_quit)
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6); window.add(box)
def add(widget, name=None):
    if name: widget.get_accessible().set_name(name)
    box.pack_start(widget, False, False, 0); return widget
def button(label, run):
    add(Gtk.Button(label=label)).connect("clicked", run)
if kind == "notes":
    saved = []
    add(Gtk.Label(label="New note"))
    title, text = add(Gtk.Entry(), "Title"), add(Gtk.Entry(), "Text")
    status = add(Gtk.Label(label="Nothing saved yet"))
    def keep(_):
        if not title.get_text(): status.set_text("A note needs a title"); return
        saved.append([title.get_text(), text.get_text()]); save(saved=saved)
        status.set_text("Saved: " + title.get_text()); title.set_text(""); text.set_text("")
    button("Clear", lambda _: (title.set_text(""), text.set_text("")))
    button("Save note", keep)
elif kind == "settings":
    dark, sounds, updates = (add(Gtk.CheckButton(label=l)) for l in ("Dark theme", "Sounds", "Automatic updates"))
    sounds.set_active(True); updates.set_active(True)
    status = add(Gtk.Label(label="No changes applied"))
    def apply(_):
        save(applied={"dark": dark.get_active(), "sounds": sounds.get_active(), "updates": updates.get_active()})
        status.set_text("Settings applied")
    button("Reset", lambda _: (dark.set_active(False), sounds.set_active(True), updates.set_active(True)))
    button("Apply", apply)
elif kind == "contacts":
    for name, number in (("Lars Vogt", "0171 5550119"), ("Lena Vogel", "0171 5550127"), ("Lena Vogt", "0171 5550143"), ("Mara Vogt", "0171 5550151")):
        add(Gtk.Label(label=f"{name}: {number}"))
elif kind == "todo":
    items = [Gtk.CheckButton(label=l) for l in ("Call Mum", "Pay rent", "Buy bread", "Water plants", "Clean the car")]
    for item in items:
        add(item).connect("toggled", lambda _: save(ticked=[i.get_label() for i in items if i.get_active()]))
elif kind == "converter":
    done = []
    miles = add(Gtk.Entry(), "Miles"); result = add(Gtk.Label(label="0 km"))
    def convert(_):
        try: value = float(miles.get_text())
        except ValueError: result.set_text("Please type a number"); return
        done.append(miles.get_text()); save(converted=done); result.set_text(f"{value * 1.609344:.2f} km")
    button("Convert", convert)
save(); window.show_all(); Gtk.main()
"""


def fingerprint() -> str:
    """Shows that the tasks of a report are the ones that were chosen before."""
    body = json.dumps([[t.id, t.goal, t.files] for t in TASKS]) + APPS
    return hashlib.sha256(body.encode()).hexdigest()[:16]
