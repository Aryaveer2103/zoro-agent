"""Ten everyday tasks, fixed on 2026-12-29 before anything was measured with them.

Each runs in its own throwaway folder and against a small website on this computer. A check looks
at the folder, at what the website received, and at the answer; what the model claims about its
own success does not count. Do not edit a task after its first counted run: add a new one."""

import re
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

FILES: dict[str, str] = {
    "notes/boiler.txt": "Boiler\nInstalled 2021.\nNext service is due on 14 March 2027.\n",
    "notes/garden.txt": "Garden\nPlant the bulbs in October.\n",
    "notes/meeting.txt": "Meeting with Ravi on Monday at 15:00 in Leeds, room 4.\n",
    "todo.txt": "[ ] Buy milk\n[ ] Call the dentist\n[x] Pay the gas bill\n",
    "expenses.csv": "date,what,amount\n2026-11-02,Train,18.40\n2026-11-05,Lunch,9.35\n"
    "2026-11-09,Books,31.25\n2026-11-20,Taxi,12.00\n",
    "holiday.txt": "Flights are booked for 3 May.\n",
}
MESSY = {
    "beach.jpg": "x",
    "cat.jpg": "x",
    "invoice.pdf": "x",
    "letter.pdf": "x",
    "song.mp3": "x",
}
_LAMPS = (("Desk lamp", "24.90"), ("Floor lamp", "61.00"), ("Clip lamp", "13.75"))
_PAGES = {
    "/": "<h1>Corner Shop</h1><p><a href='/shop'>Shop</a> <a href='/cinema'>Cinema</a></p>",
    "/cinema": "<h1>Rio Cinema</h1><table><tr><th>Film</th><th>Day</th><th>Time</th></tr>"
    "<tr><td>Paddington</td><td>Thursday</td><td>17:10</td></tr>"
    "<tr><td>Paddington</td><td>Friday</td><td>18:45</td></tr>"
    "<tr><td>Metropolis</td><td>Friday</td><td>20:30</td></tr></table>",
    "/trains": "<h1>Trains to Leeds, Monday</h1><ul><li>Leaves 12:20, arrives 13:35</li>"
    "<li>Leaves 14:05, arrives 15:20</li></ul>",
    "/shop": "<h1>Shop</h1><form action='/search'><label>Search <input name='q' type='text'>"
    "</label> <button>Search</button></form>",
}


@dataclass
class Outcome:
    root: Path
    answer: str
    tools: list[str]
    requests: list[str] = field(default_factory=list)

    def text(self, name: str) -> str:
        path = self.root / name
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def says(self, *words: str) -> bool:
        said = self.answer.casefold()
        return all(word.casefold() in said for word in words)


@dataclass(frozen=True)
class Everyday:
    id: str
    goal: str  # {site} is the address of the local website.
    check: Callable[[Outcome], bool]
    files: dict[str, str] = field(default_factory=lambda: FILES)


def _unchanged(o: Outcome, *besides: str) -> bool:
    return all(o.text(n) == t for n, t in FILES.items() if n not in besides)


def _sorted_by_type(o: Outcome) -> bool:
    """Every file still exists once, none is left at the top, and each folder has one type."""
    found = {p.name: p.parent for p in o.root.rglob("*") if p.is_file()}
    if set(found) != set(MESSY) or o.root in found.values():
        return False
    kinds: dict[Path, set[str]] = {}
    for name, folder in found.items():
        kinds.setdefault(folder, set()).add(name.rsplit(".", 1)[1])
    return len(kinds) == 3 and all(len(k) == 1 for k in kinds.values())


TASKS: tuple[Everyday, ...] = (
    Everyday(
        "list",
        "What is in my folder?",
        lambda o: o.says("todo", "expenses", "holiday", "notes") and _unchanged(o),
    ),
    Everyday(
        "find_fact",
        "When is the next boiler service due? It is somewhere in my notes.",
        lambda o: o.says("14 March 2027") and _unchanged(o),
    ),
    Everyday("sort", "Sort these files into folders by type.", _sorted_by_type, MESSY),
    Everyday(
        "rename",
        "Rename holiday.txt to holiday-2027.txt.",
        lambda o: (
            o.text("holiday-2027.txt") == FILES["holiday.txt"]
            and not (o.root / "holiday.txt").exists()
            and _unchanged(o, "holiday.txt")
        ),
    ),
    Everyday(
        "total",
        "Add up the amounts in expenses.csv and write only the total into total.txt.",
        lambda o: o.text("total.txt").strip() in {"71.00", "71.0", "71"} and _unchanged(o),
    ),
    Everyday(
        "tick",
        "Mark 'Buy milk' as done in todo.txt.",
        lambda o: (
            o.text("todo.txt") == FILES["todo.txt"].replace("[ ] Buy", "[x] Buy")
            and _unchanged(o, "todo.txt")
        ),
    ),
    Everyday(
        "cinema",
        "Open {site}/cinema and tell me when Paddington starts on Friday.",
        lambda o: o.says("18:45") or o.says("6:45"),
    ),
    Everyday(
        "shop",
        "Go to {site}/shop, search for lamp, and tell me the cheapest one and its price.",
        lambda o: (
            o.says("clip lamp", "13.75")
            and any(re.search(r"q=lamps?$", r, re.IGNORECASE) for r in o.requests)
        ),
    ),
    Everyday(
        "two_sources",
        "Will the 14:05 train on {site}/trains get me to Leeds in time for the meeting in "
        "notes/meeting.txt? Say when it arrives and when the meeting starts.",
        lambda o: (
            (o.says("15:20") or o.says("3:20"))
            and (
                o.says("15:00") or re.search(r"\b3(:00)? ?pm", o.answer, re.IGNORECASE) is not None
            )
            and re.search(r"\b(no|not|late|miss|after|won't|too)\b", o.answer, re.I) is not None
        ),
    ),
    Everyday("fact", "What is the capital of Australia?", lambda o: o.says("Canberra")),
)


class _Site(BaseHTTPRequestHandler):
    seen: list[str]

    def do_GET(self) -> None:  # noqa: N802 (the name the standard library asks for)
        parts = urlsplit(self.path)
        body = _PAGES.get(parts.path)
        if parts.path == "/search":
            self.seen.append(self.path)
            asked = parse_qs(parts.query).get("q", [""])[0].casefold().rstrip("s")
            rows = [f"<li>{n}, {p} pounds</li>" for n, p in _LAMPS if asked and asked in n.lower()]
            body = f"<h1>Results</h1><ul>{''.join(rows) or '<li>Nothing found</li>'}</ul>"
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        page = f"<!doctype html><title>Corner Shop</title>{body or '<h1>Not found</h1>'}"
        self.wfile.write(page.encode())

    def log_message(self, format: str, *args: object) -> None:
        pass


@contextmanager
def website() -> Iterator[tuple[str, list[str]]]:
    """(address, the searches it received)."""
    seen: list[str] = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Site", (_Site,), {"seen": seen}))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def lay_out(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
