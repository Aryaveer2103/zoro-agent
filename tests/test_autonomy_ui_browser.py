"""Phase 7: the autonomy window, the watch bar and the card's check line in real Chromium with a
stand-in bridge (marker: browser)."""

import pytest
from ui_harness import base_view, calls, open_page, set_view

pytestmark = pytest.mark.browser

RUN = "ab" * 16
ITEM = "cd" * 16
SCHEDULE = "ef" * 16
HOSTILE = '<img src=x onerror="window.__pwned=1"> ‮evil'


def autonomy(**changes):
    view = {
        "on": True,
        "problem": None,
        "gate": {
            "mode": "advisory",
            "text": "Advisory: a second check is shown on each card and changes nothing.",
            "rules": {
                "block_tools": [],
                "block_paths": [],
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
        "tools": [
            {"name": "browser.get_page_state", "write": False},
            {"name": "workspace.create", "write": True},
        ],
    }
    view.update(changes)
    return view


def mine(page, view):
    set_view(page, base_view(autonomy=view))


def autonomy_calls(page):
    return [c for c in calls(page) if c[0] == "autonomy"]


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
    page.keyboard.press("Control+3")
    page.wait_for_selector("#view-autonomy:not([hidden])")
    return page


def test_the_tab_is_there_and_ctrl_3_opens_it(page):
    open_page(page)
    assert page.locator("#tab-autonomy").inner_text() == "Routines"
    page.keyboard.press("Control+3")
    assert page.locator("#view-autonomy").is_visible()
    assert page.locator("#tab-autonomy").get_attribute("aria-selected") == "true"
    page.keyboard.press("Control+1")
    assert not page.locator("#view-autonomy").is_visible()


def test_when_autonomy_is_off_the_window_says_why_and_offers_nothing(window):
    mine(window, {"on": False, "problem": "Autonomy is off"})
    assert window.locator("#autonomy-root .restart").inner_text() == "Autonomy is off"
    assert autonomy_calls(window) == []


def test_the_write_check_modes_and_the_unmeasured_note(window):
    mine(window, autonomy())
    pressed = window.locator("#autonomy-root .segmented button[aria-pressed=true]")
    assert pressed.inner_text() == "Advisory"
    assert "has not been measured" in window.locator("#autonomy-root").inner_text()
    window.get_by_role("button", name="Strict").click()
    window.get_by_role("button", name="Off", exact=True).click()
    assert [c[1:] for c in autonomy_calls(window)] == [
        ["gate.set", {"mode": "enforcing"}],
        ["gate.set", {"mode": "off"}],
    ]


def test_saving_rules_sends_exactly_what_was_typed_and_typing_survives_a_refresh(window):
    mine(window, autonomy())
    window.fill("#au-rule-words", "delete, pay")
    window.fill("#au-rule-sites", "bank.example.com")
    window.fill("#au-rule-max", "3")
    mine(window, autonomy(notices=[{"id": 1, "kind": "x", "text": "a new notice"}]))
    assert window.input_value("#au-rule-words") == "delete, pay"  # not overwritten
    window.click("#au-save-rules")
    (call,) = autonomy_calls(window)
    assert call[1] == "gate.rules"
    assert call[2]["rules"] == {
        "block_tools": [],
        "block_paths": [],
        "block_words": ["delete", "pay"],
        "block_sites": ["bank.example.com"],
        "max_writes_per_task": 3,
    }


def test_every_text_field_has_a_label_and_no_rule_control_can_allow_anything(window):
    mine(window, autonomy())
    unlabelled = window.evaluate(
        """() => [...document.querySelectorAll(
            '#autonomy-root input, #autonomy-root textarea, #autonomy-root select')]
            .filter((n) => !n.labels || n.labels.length === 0).map((n) => n.id)"""
    )
    assert unlabelled == []
    text = window.locator("#autonomy-root").inner_text().lower()
    assert "allow" not in text.replace("allow nothing", "")  # nothing offers an allow-list


def test_an_unfinished_task_shows_its_steps_and_each_button_sends_one_request(window):
    row = {
        "id": RUN,
        "goal": HOSTILE,
        "started": "2026-10-15 09:00",
        "status": "needs_decision",
        "damaged": None,
        "steps": [
            {
                "id": "a1",
                "text": "workspace.create: {}",
                "state": "uncertain",
                "redo": True,
                "why": None,
            },
            {
                "id": "a2",
                "text": "workspace.create: {}",
                "state": "pending",
                "redo": True,
                "why": None,
            },
        ],
    }
    mine(window, autonomy(unfinished=[row]))
    assert window.evaluate("window.__pwned") is None  # stored text is text, never markup
    assert "A step may or may not have happened" in window.locator("#autonomy-root").inner_text()
    assert window.get_by_role("button", name="Finish the steps").count() == 0  # not ready yet
    window.get_by_role("button", name="It happened").click()
    window.get_by_role("button", name="It did not happen").click()
    window.get_by_role("button", name="Forget this task…").click()
    assert [c[1:] for c in autonomy_calls(window)] == [
        ["unfinished.resolve", {"id": RUN, "step": "a1", "choice": "done"}],
        ["unfinished.resolve", {"id": RUN, "step": "a1", "choice": "not_done"}],
        ["unfinished.discard", {"id": RUN}],
    ]
    ready = dict(row, status="ready", steps=[row["steps"][1]])
    mine(window, autonomy(unfinished=[ready]))
    window.get_by_role("button", name="Finish the steps").click()
    assert autonomy_calls(window)[-1][1:] == ["unfinished.resume", {"id": RUN}]


def test_a_waiting_step_that_cannot_be_redone_has_no_open_button_enabled(window):
    waiting = [
        {
            "id": ITEM,
            "from": "Morning check",
            "text": "workspace.create: {}",
            "page": None,
            "redo": True,
            "why": None,
            "created": "2026-10-15 09:00",
        },
        {
            "id": "12" * 16,
            "from": "Morning check",
            "text": "browser.type: {}",
            "page": None,
            "redo": False,
            "why": "I can't redo this kind of step",
            "created": "2026-10-15 09:01",
        },
    ]
    mine(window, autonomy(waiting=waiting))
    buttons = window.get_by_role("button", name="Open it")
    assert buttons.nth(0).is_enabled() and not buttons.nth(1).is_enabled()
    buttons.nth(0).click()
    window.get_by_role("button", name="Drop it…").first.click()
    assert [c[1:] for c in autonomy_calls(window)] == [
        ["queue.open", {"id": ITEM}],
        ["queue.dismiss", {"id": ITEM}],
    ]


def test_the_scheduled_switch_asks_and_the_page_follows_the_real_state(window):
    mine(window, autonomy())
    box = window.locator("#au-unattended")
    box.click()
    assert autonomy_calls(window)[-1][1:] == ["unattended.set", {"on": True}]
    assert not box.is_checked()  # the card decides; nothing changes until the view says so
    mine(window, autonomy(unattended=True))
    assert box.is_checked()


def test_adding_a_scheduled_task_sends_the_exact_typed_values(window):
    mine(window, autonomy())
    window.fill("#au-s-name", "Morning check")
    window.fill("#au-s-goal", "Look at the page")
    window.fill("#au-s-every", "30")
    window.check("input[value='browser.get_page_state']")
    window.check("input[value='workspace.create']")
    assert "(waits for you)" in window.locator("label", has_text="workspace.create").inner_text()
    window.click("#au-s-add")
    (call,) = autonomy_calls(window)
    assert call[1] == "schedule.create"
    assert call[2] == {
        "name": "Morning check",
        "goal": "Look at the page",
        "scope": {"name": "Morning check", "tools": ["browser.get_page_state", "workspace.create"]},
        "kind": "interval",
        "missed": "skip",
        "every_s": 1800,
    }


def test_the_schedule_form_shows_only_the_fields_of_its_kind(window):
    mine(window, autonomy())
    visible = lambda: [  # noqa: E731
        i
        for i in ("au-s-every", "au-s-at", "au-s-when", "au-s-folder", "au-s-ext")
        if window.locator(f"#{i}").is_visible()
    ]
    assert visible() == ["au-s-every"]
    window.select_option("#au-s-kind", "daily")
    assert visible() == ["au-s-at"]
    window.select_option("#au-s-kind", "trigger")
    assert visible() == ["au-s-folder", "au-s-ext"]
    window.fill("#au-s-name", "Reports")
    window.fill("#au-s-goal", "Summarise new reports")
    window.fill("#au-s-folder", "C:\\Reports")
    window.fill("#au-s-ext", ".pdf, .docx")
    window.click("#au-s-add")
    sent = autonomy_calls(window)[-1][2]
    assert sent["kind"] == "trigger"
    assert sent["trigger"] == {
        "kind": "folder",
        "path": "C:\\Reports",
        "extensions": [".pdf", ".docx"],
    }


def test_schedules_are_listed_with_their_times_and_the_home_screen_shows_them(window):
    rows = [
        {
            "id": SCHEDULE,
            "name": HOSTILE,
            "goal": "g",
            "when": "every 1 h",
            "tools": ["echo"],
            "enabled": True,
            "project": None,
            "missed": "skip",
        }
    ]
    mine(window, autonomy(schedules=rows))
    assert window.evaluate("window.__pwned") is None
    window.get_by_role("button", name="Turn off").click()
    window.get_by_role("button", name="Remove…").click()
    assert [c[1:] for c in autonomy_calls(window)] == [
        ["schedule.enable", {"id": SCHEDULE, "on": False}],
        ["schedule.remove", {"id": SCHEDULE}],
    ]
    window.keyboard.press("Control+1")
    assert "every 1 h" in window.locator("#scheduled-list").inner_text()
    assert window.locator("#scheduled-empty").is_hidden()


def test_the_watch_bar_is_hidden_when_off_and_shows_scope_and_a_pause_button_when_on(window):
    mine(window, autonomy())
    assert window.locator("#watchbar").is_hidden()
    watching = {
        "state": "on",
        "places": ["Pramaan", "excel.exe"],
        "count": 2,
        "line": "I'm watching.",
        "pause_key": "Ctrl+Alt+P",
        "records": [],
    }
    mine(window, autonomy(observe=watching))
    bar = window.locator("#watchbar")
    assert bar.is_visible() and "Pramaan, excel.exe" in bar.inner_text()
    assert bar.get_attribute("role") == "status"
    window.keyboard.press("Control+1")  # visible from every screen
    assert bar.is_visible()
    window.click("#watchbar-pause")
    assert autonomy_calls(window)[-1][1:] == ["observe.pause", {}]
    mine(window, autonomy(observe={**watching, "state": "paused"}))
    assert "paused" in bar.inner_text().lower() and window.locator("#watchbar-resume").is_visible()
    assert window.locator("#watchbar-pause").is_hidden()
    window.click("#watchbar-resume")
    window.click("#watchbar-stop")
    assert [c[1] for c in autonomy_calls(window)][-2:] == ["observe.resume", "observe.stop"]
    mine(window, autonomy())
    assert bar.is_hidden()


def test_starting_to_watch_sends_the_named_places_only(window):
    mine(window, autonomy())
    window.fill("#au-w-folders", "C:\\Work\\Pramaan\nC:\\Work\\Atlas")
    window.fill("#au-w-apps", "excel.exe, code.exe")
    window.click("#au-w-start")
    assert autonomy_calls(window)[-1][1:] == [
        "observe.start",
        {"folders": ["C:\\Work\\Pramaan", "C:\\Work\\Atlas"], "apps": ["excel.exe", "code.exe"]},
    ]
    watching = {
        "state": "on",
        "places": ["Pramaan"],
        "count": 1,
        "line": "x",
        "records": [{"kind": "file", "where": "Pramaan", "name": HOSTILE, "time": "09:01"}],
    }
    mine(window, autonomy(observe=watching))
    assert window.locator("#au-w-start").is_disabled()
    assert window.evaluate("window.__pwned") is None


def test_a_suggestion_is_a_sentence_with_two_buttons_and_accepting_asks_the_core(window):
    live = [
        {
            "id": "11" * 16,
            "text": "5 new files showed up in “Pramaan”. Want me to tidy them up?",
            "goal": "Tidy",
        }
    ]
    mine(window, autonomy(suggestions={"on": True, "live": live}))
    assert window.locator("#au-suggest-on").is_checked()
    window.get_by_role("button", name="Not now").click()
    window.get_by_role("button", name="Do it").click()
    assert [c[1:] for c in autonomy_calls(window)] == [
        ["suggestion.dismiss", {"id": "11" * 16}],
        ["suggestion.accept", {"id": "11" * 16}],
    ]
    names = {c[0] for c in calls(window)}
    assert not names & {"approve", "deny", "take_over", "resume", "quit", "cancel", "submit"}


def test_nothing_in_the_window_can_reach_an_approval_or_a_runtime_control(window):
    full = autonomy(
        unfinished=[
            {
                "id": RUN,
                "goal": "g",
                "started": "",
                "status": "ready",
                "damaged": None,
                "steps": [{"id": "a", "text": "t", "state": "pending", "redo": True, "why": None}],
            }
        ],
        waiting=[
            {
                "id": ITEM,
                "from": "s",
                "text": "t",
                "page": None,
                "redo": True,
                "why": None,
                "created": "",
            }
        ],
        schedules=[
            {
                "id": SCHEDULE,
                "name": "n",
                "goal": "g",
                "when": "w",
                "tools": [],
                "enabled": True,
                "project": None,
                "missed": "skip",
            }
        ],
        suggestions={"on": True, "live": [{"id": "11" * 16, "text": "t", "goal": "g"}]},
        observe={"state": "on", "places": ["x"], "count": 0, "line": "l", "records": []},
    )
    mine(window, full)
    for index in range(window.locator("#autonomy-root button").count()):
        button = window.locator("#autonomy-root button").nth(index)
        if button.is_enabled() and button.is_visible():
            button.click()
    for bar in ("#watchbar-pause", "#watchbar-stop"):
        window.click(bar)
    names = {c[0] for c in calls(window)}
    assert names <= {"autonomy"}


def card_view(gate):
    approval = {
        "call_id": "aa" * 16,
        "tool": "browser.click",
        "risk": "external_write",
        "fields": [],
        "details": [],
        "consequence": "c",
        "arming_ms": 600,
        "title": "Before I do this",
        "line": "I'd like to click the button “Pay”.",
        "go": "Go ahead",
        "stop": "Not now",
        "voice_note": "",
        "facts": [["Tool", "browser.click"]],
        "gate": gate,
    }
    return base_view(approval=approval, running=True)


def test_the_card_shows_the_write_check_and_updates_it_in_place_without_changing_the_buttons(page):
    open_page(page)
    set_view(
        page,
        card_view(
            {
                "mode": "advisory",
                "state": "checking",
                "line": "A second check is looking at this first.",
                "reason": "",
            }
        ),
    )
    assert page.locator("#card-gate").is_visible()
    assert "looking at this" in page.locator("#card-gate-line").inner_text()
    focused = page.evaluate("document.activeElement && document.activeElement.id")
    set_view(
        page,
        card_view(
            {
                "mode": "advisory",
                "state": "concern",
                "line": "The write check thinks this may not fit your goal. You decide.",
                "reason": '"does not serve the goal"',
            }
        ),
    )
    assert page.locator("#card-gate").get_attribute("data-state") == "concern"
    assert "may not fit your goal" in page.locator("#card-gate-line").inner_text()
    assert "does not serve the goal" in page.locator("#card-gate-reason").inner_text()
    assert page.evaluate("document.activeElement && document.activeElement.id") == focused
    assert (
        page.locator("#approve").inner_text() == "Go ahead"
        and page.locator("#deny").inner_text() == "Not now"
    )
    box = lambda sel: page.locator(sel).bounding_box()  # noqa: E731
    assert (
        abs(box("#approve")["width"] - box("#deny")["width"]) < 2
    )  # equal weight, whatever it said
    set_view(page, card_view(None))
    assert page.locator("#card-gate").is_hidden()


def test_the_checks_own_words_are_text_not_markup(page):
    open_page(page)
    set_view(
        page,
        card_view(
            {"mode": "advisory", "state": "concern", "line": "x", "reason": json_quote(HOSTILE)}
        ),
    )
    assert page.evaluate("window.__pwned") is None
    assert page.locator("#card-gate-reason img").count() == 0


def json_quote(text):
    import json

    return json.dumps(text, ensure_ascii=True)


def test_the_page_loads_nothing_remote_and_has_no_console_errors(page):
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    open_page(page)
    page.keyboard.press("Control+3")
    mine(page, autonomy())
    assert errors == []


def test_a_schedule_can_belong_to_a_project_and_the_page_can_be_wiped(window):
    projects = [{"id": "aa" * 16, "name": HOSTILE}, {"id": "bb" * 16, "name": "Atlas"}]
    mine(window, autonomy(projects=projects))
    assert window.evaluate("window.__pwned") is None
    window.fill("#au-s-name", "Deadlines")
    window.fill("#au-s-goal", "What is due?")
    window.select_option("#au-s-project", "bb" * 16)
    window.click("#au-s-add")
    assert autonomy_calls(window)[-1][2]["project_id"] == "bb" * 16
    window.select_option("#au-s-project", "")
    window.click("#au-s-add")
    assert "project_id" not in autonomy_calls(window)[-1][2]
    window.click("#au-wipe")
    assert autonomy_calls(window)[-1][1:] == ["data.wipe", {}]
