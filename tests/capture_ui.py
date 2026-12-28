"""Screenshots of every screen, in both themes and three sizes (D165).

Run: uv run python tests/capture_ui.py [out_dir]   (default docs/images/ui)
Uses Playwright's Chromium and the stand-in bridge in tests/ui_harness.py; no model, no shell.
The people, files and pages in these pictures are made up.
"""

import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright
from ui_harness import COMPANION, base_view, open_page, set_view

SIZES = {"large": (1360, 860), "window": (1120, 740), "small": (440, 720)}
GOAL = "Sort my Downloads folder by file type"
ANSWER = (
    "Your **Downloads** folder is sorted. 34 files moved into three new folders:\n\n"
    "- `Documents`: 19 files\n- `Music`: 9 files\n- `Programs`: 6 files\n\n"
    "Nothing was deleted or overwritten."
)
STEPS = [
    {"kind": "think", "text": "Working out the steps"},
    {"kind": "act", "text": "Looking through Downloads"},
    {"kind": "act", "text": "Planning 34 moves"},
]
CARD = {
    "call_id": "0" * 32,
    "tool": "workspace.organise",
    "risk": "local_write",
    "details": [
        "Downloads/report.pdf -> Downloads/Documents/report.pdf",
        "Downloads/song.mp3 -> Downloads/Music/song.mp3",
        "Downloads/setup.exe -> Downloads/Programs/setup.exe",
    ],
    "arming_ms": 600,
    "title": "Before I do this",
    "line": "I'd like to move 34 files and make 3 new folders in Downloads.",
    "go": "Go ahead",
    "stop": "Not now",
    "voice_note": "",
    "facts": [
        ["Tool", "workspace.organise"],
        ["Plan", "34 moves; 3 new folders"],
        ["What happens", "Moves the full plan without overwriting. You can undo it."],
    ],
}
TASK = {
    "id": "t1",
    "mode": "ask",
    "left_s": None,
    "covered": 0,
    "fuel": {"used": 18400, "limit": 200000, "guessed": False, "calls": 3},
    "models": ["groq:openai/gpt-oss-120b"],
}
RECEIPT = {
    "status": "completed",
    "done": [["Moved 34 files and made 3 folders", "Checked on disk after the move"]],
    "looked": "Looked at 1 folder",
    "refused": [],
    "not_checked": [],
    "can_rewind": ["workspace.organise"],
    "cannot_rewind": [],
    "seconds": 11.4,
    "waited": 6.0,
    "tokens": "21,300",
    "cost": "$0.00",
    "models": ["groq:openai/gpt-oss-120b"],
    "handovers": [],
    "model_calls": 4,
}
HISTORY = [
    {"sequence": 12, "tool": "organise", "time": "2026-12-28T18:02:11", "status": "applied"},
    {"sequence": 11, "tool": "edit", "time": "2026-12-28T17:20:03", "status": "undone"},
]
RECENT = [
    {"goal": GOAL, "status": "completed", "time": "18:02"},
    {"goal": "When does the city library open on Sunday?", "status": "completed", "time": "17:40"},
]


MEMORIES = [
    ("Invoices go in the Finance folder", "fact", "stated by you"),
    ("Short answers, please", "preference", "stated by you"),
    ("The team meets on Tuesday at 10", "fact", "from a task, confirmed by you"),
]
ROUTINES = {
    "on": True,
    "problem": None,
    "gate": {
        "mode": "advisory",
        "text": "Advisory: a second check is shown on each card and changes nothing.",
        "rules": {
            "block_tools": [],
            "block_paths": ["Finance/"],
            "block_words": [],
            "block_sites": [],
            "max_writes_per_task": None,
        },
        "measured": False,
    },
    "unfinished": [],
    "waiting": [],
    "unattended": False,
    "schedules": [],
    "suggestions": {"on": False, "live": []},
    "observe": {"state": "off", "places": [], "count": 0, "line": "", "records": []},
    "notices": [],
    "tools": [{"name": "workspace.create", "write": True}],
}


def team() -> dict:
    from test_knights_ui_browser import knights, task

    return knights(running=True, task_view=task())


def remember(page) -> None:
    """Canned rows for the memory page, in the shape of `mem.list` and `mem.get`."""
    page.evaluate(
        """(rows) => window.__zoro.setAnswer((action, params) => {
          const list = { memories: rows, has_more: false, offset: 0 };
          const data = { "mem.list": list, "mem.get": rows[0] }[action];
          return { ok: true, data: data || {} };
        })""",
        [
            {
                "id": f"{n:032x}",
                "kind": kind,
                "topic": None,
                "content": text,
                "confidence": "stated",
                "confirmed": True,
                "confirmed_at": None,
                "by": by,
                "status": "in_use",
                "flag_reason": None,
                "scope": "personal",
                "created_at": "2026-12-20T09:00:00+00:00",
                "updated_at": "2026-12-20T09:00:00+00:00",
                "edits": 0,
                "hash": "0" * 16,
                "source": {
                    "kind": "viewer",
                    "run_id": None,
                    "ref": "typed by you in the memory window",
                    "excerpt": "",
                    "run_available": False,
                },
                "revisions": [],
            }
            for n, (text, kind, by) in enumerate(MEMORIES)
        ],
    )


def scenes():
    """(name, view, what to do on the page)."""
    idle = base_view()
    yield "start", idle, None
    working = base_view(
        running=True,
        goal=GOAL,
        phase="working",
        steps=STEPS,
        place={"kind": "file", "text": "Downloads"},
        task=TASK,
        grant="Downloads",
        recent=RECENT[1:],
    )
    yield "working", working, "turn"
    yield (
        "writing",
        dict(working, writing="Your **Downloads** folder is sorted. 34 files moved into"),
        "turn",
    )
    asking = dict(working, phase="waiting", steps=[*STEPS, {"kind": "ask", "text": "Your turn"}])
    yield "asking", dict(asking, approval=CARD), "turn"
    done = base_view(
        result={
            "status": "completed",
            "verification": "evidence_bound",
            "text": "",
            "line": "Done, and I checked it.",
            "answer": ANSWER,
            "files": [
                {
                    "tool": "workspace.organise",
                    "what": "Organised 34 items",
                    "line": "34 files moved. You can undo it.",
                    "undoable": True,
                }
            ],
            "note": "",
            "receipt": RECEIPT,
            "rewound": None,
        },
        steps=[*STEPS, {"kind": "done", "text": "Done"}],
        phase="done",
        recent=RECENT,
        history=HISTORY,
        grant="Downloads",
    )
    yield "done", done, "turn"
    yield (
        "takeover",
        dict(
            working,
            take_over="active",
            take_over_text="Zoro will not touch the page until you give it back.",
        ),
        "turn",
    )
    voice = dict(idle["voice"], mic="listening", level=0.65, partial="sort my downloads by")
    yield "listening", dict(idle, voice=voice), None
    yield "actions", idle, "palette"
    yield "permission", idle, "permission"
    yield "models", idle, "models"
    yield "settings", dict(idle, keys={"groq": True, "openai": False}), "settings"
    first = base_view(
        companion=dict(COMPANION, onboarded=False),
        keys={"groq": False, "openai": False, "anthropic": False},
        models={"selected": None, "choices": []},
    )
    yield "first-1", first, None
    yield "first-2", first, "next"
    yield "first-3", first, "next next"
    yield "memory", done, "memory"
    yield "routines", dict(done, autonomy=ROUTINES), "autonomy"
    yield "team", dict(done, knights=team()), "knights"
    yield "quick", idle, None


def act(page, view, action) -> None:
    if action == "turn":
        set_view(page, dict(view, running=False, result=None, approval=None))
        page.fill("#command", GOAL)
        page.press("#command", "Enter")
        set_view(page, dict(view, running=True, result=None, approval=None, take_over="none"))
    if action == "memory":
        remember(page)
    set_view(page, view)
    if action == "palette":
        page.keyboard.press("Control+k")
    elif action == "permission":
        page.click("#permission-pill")
    elif action == "models":
        page.click("#model-pill")
    elif action == "settings":
        page.keyboard.press("Control+,")
    elif action and action.startswith("next"):
        for _ in action.split():
            page.click("#ob-next")
    elif action in ("memory", "autonomy", "knights"):
        page.click(f"#tab-{action}")
        if action == "memory":
            page.wait_for_selector(".mrow")
            page.click(".mrow")


def capture(out: Path, only: set[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    errors, shots = [], 0
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for scheme in ("dark", "light"):
            for size, (width, height) in SIZES.items():
                for name, view, action in scenes():
                    if (only and name not in only) or (name == "quick" and size != "window"):
                        continue
                    view = json.loads(json.dumps(view))
                    view["companion"]["theme"] = scheme
                    box = {"width": 720, "height": 132} if name == "quick" else None
                    page = browser.new_page(viewport=box or {"width": width, "height": height})
                    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
                    page.on("pageerror", lambda e: errors.append(str(e)))
                    open_page(page)
                    act(page, view, action)
                    page.wait_for_timeout(450)
                    wide = page.evaluate("document.documentElement.scrollWidth > innerWidth")
                    if wide:
                        errors.append(f"{name}-{size}-{scheme}: wider than the window")
                    page.screenshot(path=str(out / f"{name}-{size}-{scheme}.png"))
                    shots += 1
                    page.close()
        browser.close()
    print(json.dumps({"shots": shots, "errors": errors}, indent=2))


if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/images/ui")
    capture(folder, set(sys.argv[2:]))
