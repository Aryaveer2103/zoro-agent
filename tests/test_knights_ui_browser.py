"""Phase K: the knights window and the card's knight label in real Chromium with a stand-in
bridge (marker: browser)."""

import pytest
from ui_harness import base_view, calls, open_page, set_view

pytestmark = pytest.mark.browser

HOSTILE = '<img src=x onerror="window.__pwned=1"> ‮evil'
B = {
    "model_calls": {"used": 3, "limit": 16},
    "tool_calls": {"used": 1, "limit": 32},
    "output_bytes": {"used": 0, "limit": 16384},
    "wall_s": {"used": 4.0, "limit": 300},
}


def knight(name, index, state, *, code=None, leases=(), subgoal="part"):
    return {
        "id": f"{index:032x}",
        "name": name,
        "index": index,
        "look": ["pebble", "sprout", "cloud", "comet"][index % 4],
        "accent": "amber",
        "role": "worker",
        "subgoal": subgoal,
        "model": "session:x",
        "state": state,
        "code": code,
        "leases": list(leases),
        "budget": B,
    }


def task(**changes):
    value = {
        "task_id": "t" * 32,
        "goal": "Compare two shops",
        "state": "running",
        "active": 2,
        "queued": 0,
        "limits": {"max_concurrent": 3, "max_knights": 6, "max_depth": 1},
        "budget": {**B, "model_calls": {"used": 6, "limit": 60}},
        "knights": [
            knight("Ash", 0, "waiting_approval", leases=["desktop"]),
            knight("Briar", 1, "running"),
            knight("Cove", 2, "queued"),
        ],
        "leases": {"desktop": "Ash", "microphone": None},
        "approvals": [
            {
                "ticket_id": "a" * 32,
                "knight": "Ash",
                "knight_id": "0" * 32,
                "tool": "browser.click",
                "call_id": "c" * 32,
                "state": "open",
                "why": '"part"',
            }
        ],
        "merged": None,
    }
    value.update(changes)
    return value


def knights(available=True, running=False, task_view=None):
    return {
        "available": available,
        "ready": available,
        "note": "Helpers are off." if available else "Helpers aren't available in this window",
        "running": running,
        "task": task_view,
        "limits": {"max_concurrent": 3, "max_knights": 6},
    }


def mine(page, view, **extra):
    set_view(page, base_view(knights=view, **extra))


def knight_calls(page):
    return [c for c in calls(page) if c[0] == "knights"]


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        chromium = p.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser):
    page = browser.new_page(viewport={"width": 960, "height": 680})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    yield page
    assert errors == []
    page.close()


@pytest.fixture
def window(page):
    open_page(page)
    mine(page, knights())
    page.keyboard.press("Control+4")
    page.wait_for_selector("#view-knights:not([hidden])")
    return page


def test_there_is_no_team_where_it_cannot_work(page):
    open_page(page)
    assert not page.locator("#tab-knights").is_visible()
    page.keyboard.press("Control+4")
    assert page.locator("#view-chat").is_visible()


def test_the_tab_is_there_and_ctrl_4_opens_it(page):
    open_page(page)
    mine(page, knights())
    assert page.locator("#tab-knights").inner_text() == "Team"
    page.keyboard.press("Control+4")
    assert page.locator("#view-knights").is_visible()
    page.keyboard.press("Control+1")
    assert not page.locator("#view-knights").is_visible()


def test_unavailable_knights_offer_no_start(window):
    mine(window, knights(available=False))
    assert "aren't available" in window.locator("#knights-note").inner_text()
    assert not window.locator("#knights-start").is_visible()
    assert knight_calls(window) == []


def test_starting_only_sends_a_start_request(window):
    mine(window, knights())
    assert "Helpers are off" in window.locator("#knights-note").inner_text()
    window.fill("#knights-goal", "Compare two shops")
    window.fill("#knights-parts", "only one part")
    window.click("#knights-start")
    assert knight_calls(window) == []
    window.fill("#knights-parts", "shop A\n\n shop B ")
    window.click("#knights-start")
    window.wait_for_function("window.__zoro.calls.some(c => c[0] === 'knights')")
    assert [c[1:] for c in knight_calls(window)] == [
        ["start", {"goal": "Compare two shops", "subgoals": ["shop A", "shop B"], "browser": False}]
    ]


def test_running_task_shows_count_states_leases_budget_and_labelled_approvals(window):
    mine(window, knights(running=True, task_view=task()))
    assert window.locator(".knight-dot").count() == 3
    assert "2 active of 3" in window.locator("#knights-summary").inner_text()
    assert window.locator("#knights-leases").inner_text() == "Desktop: Ash · Microphone: nobody"
    assert "Model calls 6/60" in window.locator("#knights-budget").inner_text()
    rows = window.locator(".knight-row")
    assert rows.count() == 3
    assert "Waiting for your OK" in rows.nth(0).inner_text()
    assert "holds desktop" in rows.nth(0).inner_text()
    assert "Working" in rows.nth(1).inner_text() and "Queued" in rows.nth(2).inner_text()
    assert window.locator("#knights-approvals li").inner_text() == "Ash asks to run browser.click"
    assert not window.locator("#knights-start").is_visible()
    window.click("#knights-cancel")
    window.wait_for_function("window.__zoro.calls.some(c => c[0] === 'knights')")
    assert [c[1] for c in knight_calls(window)] == ["cancel"]
    names = {c[0] for c in calls(window)}
    assert not names & {"approve", "deny", "take_over", "resume", "quit"}


def test_final_state_shows_merged_answers_and_unresolved_conflicts_as_text(window):
    merged = {
        "state": "conflict",
        "sections": [
            {
                "subgoal_id": "part-1",
                "key": "q",
                "knight": "Ash",
                "knight_id": f"{0:032x}",
                "status": "done",
                "code": None,
                "text": "Opens at 9 " + HOSTILE,
                "truncated": False,
                "verification": "unverified",
                "evidence": [],
                "uncertain": [],
            },
            {
                "subgoal_id": "part-2",
                "key": "q",
                "knight": "Briar",
                "knight_id": f"{1:032x}",
                "status": "done",
                "code": None,
                "text": "Opens at 10",
                "truncated": False,
                "verification": "unverified",
                "evidence": [],
                "uncertain": [],
            },
        ],
        "conflicts": [
            {
                "key": "q",
                "answers": [
                    ["part-1", "Ash", "Opens at 9 " + HOSTILE],
                    ["part-2", "Briar", "Opens at 10"],
                ],
            }
        ],
        "agreed": [],
        "incomplete": ["part-3"],
        "truncated": False,
    }
    done = task(
        state="stopped_conflict",
        active=0,
        approvals=[],
        merged=merged,
        knights=[
            knight("Ash", 0, "done"),
            knight("Briar", 1, "done"),
            knight("Cove", 2, "failed", code="knight_budget_exhausted", subgoal=HOSTILE),
        ],
    )
    mine(window, knights(task_view=done))
    text = window.locator("#knights-task").inner_text()
    assert "nothing was picked" in text.lower()
    assert window.locator("#knights-conflicts li").count() == 2
    assert "Not done: 1 part(s)" in text
    assert "(knight_budget_exhausted)" in text
    assert "<img" in text  # Shown as text, never markup.
    assert window.evaluate("window.__pwned") is None
    assert window.locator("#knights-task img").count() == 0


def test_the_approval_card_names_the_knight(page):
    open_page(page)
    approval = {
        "call_id": "c" * 32,
        "tool": "browser.click",
        "risk": "local_write",
        "fields": [["Target", "button"]],
        "details": [],
        "consequence": "Clicks",
        "arming_ms": 600,
        "title": "Before I do this",
        "line": "I'd like to click it.",
        "go": "Go ahead",
        "stop": "Not now",
        "voice_note": "",
        "facts": [
            ["Knight", "Ash (knight 1 of 2, worker)"],
            ["Why", '"part"'],
            ["Tool", "browser.click"],
        ],
        "knight": {
            "name": "Ash",
            "index": 0,
            "of": 2,
            "role": "worker",
            "line": "Knight “Ash” is asking, for its part of this task.",
        },
    }
    set_view(
        page,
        base_view(approval=approval, running=True, knights=knights(running=True, task_view=task())),
    )
    page.wait_for_selector("#card:not([hidden])")
    assert page.locator("#card-knight").inner_text() == (
        "Knight “Ash” is asking, for its part of this task."
    )
    # Who asks and why is in sight; only the code names are under Details.
    assert "Ash (knight 1 of 2, worker)" in page.locator("#card-action").inner_text()
    assert "browser.click" not in page.locator("#card").inner_text()
    set_view(page, base_view(approval={**approval, "call_id": "d" * 32, "knight": None}))
    page.wait_for_function("document.getElementById('card-knight').hidden")


def test_an_unchanged_view_does_not_redraw(window):
    mine(window, knights(running=True, task_view=task()))
    window.evaluate("window.__row = document.querySelector('.knight-row')")
    mine(window, knights(running=True, task_view=task()))
    assert window.evaluate("document.querySelector('.knight-row') === window.__row")
