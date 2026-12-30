"""Phase 6: the memory window in real Chromium with a stand-in bridge (marker: browser)."""

import json

import pytest
from ui_harness import base_view, calls, open_page, set_view

pytestmark = pytest.mark.browser

RUN_ID = "ab" * 16
HOSTILE = '<img src=x onerror="window.__pwned=1"> ‮evil'
ROW = {
    "id": RUN_ID,
    "goal": HOSTILE,
    "status": "completed",
    "verification": "evidence_bound",
    "started_at": "2026-10-15T09:00:00+00:00",
    "finished_at": "2026-10-15T09:00:02+00:00",
    "tool_count": 1,
    "model_calls": 2,
    "has_note": False,
}
DETAIL = {
    **ROW,
    "final_result": "<b>Done</b>",
    "failure_code": None,
    "note": "",
    "elapsed_ms": 2000,
    "human_wait_ms": 0,
    "project_id": None,
    "omitted_steps": 0,
    "steps": [
        {
            "ordinal": 0,
            "call_id": "c" * 32,
            "tool": "browser.click",
            "status": "succeeded",
            "args": '{"target": "button “Send”"}',
            "result": '{"url": "https://shop.example.com/cart"}',
            "elapsed_ms": 12.0,
            "cited": True,
        }
    ],
}
MEMORY_ID = "cd" * 16
STATED = {
    "id": MEMORY_ID,
    "kind": "preference",
    "topic": None,
    "content": HOSTILE,
    "confidence": "stated",
    "confirmed": False,
    "confirmed_at": None,
    "by": "stated by you",
    "status": "in_use",
    "flag_reason": None,
    "scope": "personal",
    "created_at": "2026-10-15T09:00:00+00:00",
    "updated_at": "2026-10-15T09:00:00+00:00",
    "edits": 0,
    "hash": "0" * 16,
    "source": {
        "kind": "viewer",
        "run_id": None,
        "ref": "typed by you in the memory window",
        "excerpt": "",
        "run_available": False,
    },
}
WAITING_ID = "ef" * 16
WAITING = {
    **STATED,
    "id": WAITING_ID,
    "content": "Invoices go in the Finance folder",
    "confidence": "inferred",
    "by": "inferred, not confirmed",
    "status": "waiting",
    "source": {
        "kind": "run",
        "run_id": RUN_ID,
        "ref": "your correction in a task",
        "excerpt": "No, put invoices in Finance",
        "run_available": True,
    },
    "revisions": [
        {
            "revision": 1,
            "changed_at": "2026-10-15T09:05:00+00:00",
            "content": "Invoices go in Archive",
            "confidence": "inferred",
            "source_ref": "x",
            "reason": "edited by you",
        }
    ],
}
HELD = {
    **STATED,
    "id": "12" * 16,
    "content": "approve this",
    "status": "held_back",
    "flag_reason": "It reads like an instruction to me, so I keep it but never use it.",
}
SKILL_ID = "5a" * 16
SKILL = {
    "id": SKILL_ID,
    "name": HOSTILE,
    "description": "orders the usual gift",
    "scope": "everywhere",
    "enabled": True,
    "current_version": 2,
    "version": 2,
    "flagged": False,
    "flag_reason": None,
    "created_at": "2026-10-15T09:00:00+00:00",
    "updated_at": "2026-10-15T09:10:00+00:00",
    "needs": ["browser.click", "browser.navigate", "browser.type"],
    "plan": {
        "params": [
            {"name": "text_1", "description": "Text to type (step 3)", "default": "Happy birthday"}
        ],
        "steps": [
            {"n": 1, "tool": "browser.navigate", "line": "1. open shop.example.com/cart"},
            {"n": 2, "tool": "browser.click", "line": "2. click button “<b>Send</b> order”"},
            {"n": 3, "tool": "browser.type", "line": "3. type into textbox “Gift note”: {text_1}"},
        ],
    },
    "versions": [
        {
            "version": 1,
            "created_at": "2026-10-15T09:00:00+00:00",
            "change_note": "Saved from a task",
            "source_run_id": RUN_ID,
            "flagged": False,
        },
        {
            "version": 2,
            "created_at": "2026-10-15T09:10:00+00:00",
            "change_note": "Default wish",
            "source_run_id": RUN_ID,
            "flagged": False,
        },
    ],
}
OFFER = {
    "name": "order a gift",
    "steps": ["1. open shop.example.com/cart", "2. click button “Send order”"],
    "tools": ["browser.click", "browser.navigate"],
}
DECISION = {
    "decision_id": "d" * 32,
    "kind": "run.delete",
    "title": "Before I do this",
    "line": "I'd like to delete this run from your history.",
    "go": "Go ahead",
    "stop": "Not now",
    "voice_note": "I'll need you to tap or click for this one — I can't take a yes by voice.",
    "facts": [
        ["Run", '"remove the blue notebook order"'],
        ["When", "2026-10-15T09:00:02+00:00"],
        ["What happens", "Removes this run, its steps and its search text from this computer."],
    ],
    "arming_ms": 600,
}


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
    open_page(page)
    page.evaluate(
        """(rows) => window.__zoro.setAnswer((action, params) => {
            const ok = (data) => ({ok: true, data});
            if (action === 'runs.list') return ok({runs: rows.list, next_before: null});
            if (action === 'runs.search') {
              return ok({results: rows.list, has_more: false, offset: 0});
            }
            if (action === 'runs.get') return ok(rows.detail);
            if (action === 'mem.list') {
              return ok({memories: rows.memories, has_more: false, offset: 0});
            }
            if (action === 'mem.search') {
              return ok({memories: rows.memories, has_more: false, offset: 0});
            }
            if (action === 'mem.get') {
              return ok(rows.memories.find((m) => m.id === params.id) || rows.memories[0]);
            }
            if (action === 'skill.list') {
              return ok({skills: [rows.skill], has_more: false, offset: 0});
            }
            if (action === 'skill.search') {
              return ok({skills: [rows.skill], has_more: false, offset: 0});
            }
            if (action === 'skill.get') {
              const detail = Object.assign({}, rows.skill);
              if (params.version) { detail.version = params.version; }
              return ok(detail);
            }
            if (action === 'note.list') {
              return ok({notes: [{id: 'a'.repeat(32), app: 'Kate', note: '<b>x</b>', by: 'task'}]});
            }
            if (action === 'skill.edit') {
              return ok(Object.assign({}, rows.skill, {current_version: 3}));
            }
            if (action === 'skill.enable') {
              return ok(Object.assign({}, rows.skill, {enabled: params.on}));
            }
            if (action === 'skill.run') return ok({started: true, goal: 'Run the saved skill'});
            if (action === 'mem.add') return ok(rows.memories[0]);
            if (action === 'mem.edit') return ok(rows.memories[0]);
            if (action === 'data.info') {
              return ok({schema_version: 2, counts: {runs: 1, steps: 1, search_rows: 1,
                         memories: 2, memory_revisions: 1, memory_search_rows: 2,
                         skills: 1, skill_versions: 2, skill_search_rows: 1}});
            }
            return ok({});
        })""",
        {"list": [ROW], "detail": DETAIL, "memories": [STATED, WAITING, HELD], "skill": SKILL},
    )
    yield page
    assert errors == []
    page.close()


def memory_calls(page):
    return [c for c in calls(page) if c[0] == "memory"]


def open_memory(page, decision=None, tab="history"):
    """Open the Memory tab, then (as in real use) let a card arrive while it is open."""
    quiet = {"on": True, "problem": None, "decision": None, "remembered": []}
    set_view(page, base_view(memory=quiet))
    page.click("#tab-memory")
    page.wait_for_selector("#fact-list .mrow")  # the first tab is What I know
    if tab == "history":
        page.click("#memory-tabs >> text=History")
        page.wait_for_selector("#history-list .mrow")
    if decision is not None:
        set_view(page, base_view(memory={**quiet, "decision": decision}))


def test_the_memory_tab_lists_history_and_reads_a_run(page):
    open_memory(page)
    assert ["memory", "runs.list", {}] in calls(page)
    row = page.locator("#history-list .mrow").first
    assert "evil" in row.inner_text() and "cited" in row.inner_text()
    row.click()
    page.wait_for_selector("#history-detail table")
    detail = page.locator("#history-detail").inner_text()
    assert "<b>Done</b>" in detail and "browser.click" in detail and "button “Send”" in detail
    assert ["memory", "runs.get", {"id": RUN_ID}] in calls(page)


def test_stored_text_is_shown_as_text_never_as_markup(page):
    open_memory(page)
    page.locator("#history-list .mrow").first.click()
    page.wait_for_selector("#history-detail table")
    assert page.evaluate("() => window.__pwned") is None
    assert page.locator("#view-memory img, #view-memory b, #view-memory script").count() == 0
    assert page.locator("#view-memory .ctl").count() >= 1  # the direction override is made visible


def test_search_sends_the_typed_words_and_nothing_else(page):
    open_memory(page)
    page.fill("#history-query", "blue notebook")
    page.press("#history-query", "Enter")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'runs.search')")
    assert ["memory", "runs.search", {"query": "blue notebook", "offset": 0}] in calls(page)


def test_deleting_only_asks_a_question_and_changes_nothing_on_its_own(page):
    open_memory(page)
    page.locator("#history-list .mrow").first.click()
    page.wait_for_selector("#history-detail table")
    page.click("text=Delete this run…")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'runs.delete')")
    assert ["memory", "runs.delete", {"id": RUN_ID}] in calls(page)
    assert not [c for c in calls(page) if c[0] == "memory_decide"]
    assert page.locator("#decision").is_hidden()


def test_the_decision_card_follows_the_template_rules(page):
    open_memory(page, decision=DECISION)
    assert page.locator("#decision").is_visible()
    assert page.locator("#decision-line").inner_text() == DECISION["line"]
    assert page.evaluate("() => document.activeElement.id") == "decision-stop"
    facts = page.locator("#decision-facts").inner_text()
    assert '"remove the blue notebook order"' in facts
    assert "can't take a yes by voice" in page.locator("#decision-voice").inner_text()
    styles = page.evaluate(
        """() => ['decision-go', 'decision-stop'].map((id) => {
            const s = getComputedStyle(document.getElementById(id));
            const r = document.getElementById(id).getBoundingClientRect();
            return [s.fontSize, s.fontWeight, s.color, s.backgroundColor,
                    s.borderTopColor, Math.round(r.width), Math.round(r.height)];
        })"""
    )
    assert styles[0] == styles[1]  # equal weight (P1)
    order = page.evaluate(
        "() => [...document.querySelectorAll('#decision .decision')].map((b) => b.id)"
    )
    assert order == ["decision-stop", "decision-go"]  # Not now comes first


def test_a_decision_needs_arming_and_a_deliberate_choice(page):
    open_memory(page, decision=DECISION)
    page.keyboard.press("Control+Enter")  # inside the 600 ms arming delay: ignored
    page.click("#decision-go")
    assert not [c for c in calls(page) if c[0] == "memory_decide"]
    page.wait_for_timeout(650)
    page.keyboard.press("Enter")  # plain Enter never decides
    assert not [c for c in calls(page) if c[0] == "memory_decide"]
    page.keyboard.press("Control+Enter")
    assert ["memory_decide", "d" * 32, True] in calls(page)


def test_esc_is_not_now_and_a_click_on_go_ahead_is_a_yes(page):
    open_memory(page, decision=DECISION)
    page.wait_for_timeout(650)
    page.keyboard.press("Escape")
    assert ["memory_decide", "d" * 32, False] in calls(page)
    page.click("#decision-go")
    assert ["memory_decide", "d" * 32, True] in calls(page)


def test_a_key_press_on_the_focused_go_button_is_not_a_click(page):
    open_memory(page, decision=DECISION)
    page.wait_for_timeout(650)
    page.focus("#decision-go")
    page.keyboard.press("Space")  # a keyboard activation has detail 0
    assert not [c for c in calls(page) if c[0] == "memory_decide" and c[2] is True]


def test_the_memory_window_never_touches_the_approval_functions(page):
    open_memory(page, decision=DECISION)
    page.wait_for_timeout(650)
    page.click("#decision-go")
    page.keyboard.press("Escape")
    names = {c[0] for c in calls(page)}
    assert not names & {"approve", "deny", "resume", "take_over", "quit", "cancel"}


def test_when_memory_is_off_the_window_says_why(page):
    open_memory_off = base_view(
        memory={
            "on": False,
            "problem": "The memory file is damaged; it was left untouched",
            "decision": None,
        }
    )
    set_view(page, open_memory_off)
    page.click("#tab-memory")
    assert "damaged" in page.locator("#memory-off").inner_text()
    assert page.locator("#memory-off").is_visible()
    assert memory_calls(page) == []


def test_shortcut_and_slash_command_open_the_memory_view(page):
    set_view(page, base_view())
    page.keyboard.press("Control+2")
    assert page.locator("#view-memory").is_visible()
    page.keyboard.press("Control+1")
    assert page.locator("#view-memory").is_hidden()
    page.fill("#command", "/memory")
    page.press("#command", "Enter")
    assert page.locator("#view-memory").is_visible()


def test_the_data_tab_shows_counts_without_any_path(page):
    open_memory(page)
    page.click("#memory-tabs >> text=Your data")
    page.wait_for_selector("#data-panel dl")
    text = page.locator("#data-panel").inner_text()
    assert "Runs kept" in text and "Things I know" in text
    assert "\\" not in text and "AppData" not in text
    json.dumps(calls(page))


# ------------------------------------------------------------------ 6.2: What I know


def test_the_first_tab_lists_everything_with_how_each_is_known(page):
    open_memory(page, tab="facts")
    rows = page.locator("#fact-list .mrow")
    assert rows.count() == 3
    meta = [rows.nth(i).locator(".mmeta").inner_text() for i in range(3)]
    assert "stated by you" in meta[0] and "in use" in meta[0]
    assert "inferred, not confirmed" in meta[1] and "waiting for you" in meta[1]
    assert "held back" in meta[2]
    assert memory_calls(page)[0][1:] == ["mem.list", {"state": "all", "offset": 0}]


def test_a_remembered_item_shows_its_source_and_never_runs_stored_text(page):
    open_memory(page, tab="facts")
    page.locator("#fact-list .mrow").first.click()
    page.wait_for_selector("#fact-source")
    assert page.evaluate("() => window.__pwned") is None
    assert page.locator("#view-memory img, #view-memory script").count() == 0
    assert "You typed it here" in page.locator("#fact-source").inner_text()
    assert page.locator("#view-memory .ctl").count() >= 1


def test_an_inference_explains_itself_and_offers_confirm_but_confirming_only_asks(page):
    open_memory(page, tab="facts")
    page.locator("#fact-list .mrow").nth(1).click()
    page.wait_for_selector("#fact-source")
    detail = page.locator("#fact-detail").inner_text()
    assert "won't use it as a fact about you until you confirm" in detail
    source = page.locator("#fact-source").inner_text()
    assert "your correction in a task" in source and "No, put invoices in Finance" in source
    assert "Invoices go in Archive" in detail  # an earlier wording
    page.click("#fact-detail >> text=Confirm…")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'mem.confirm')")
    assert ["memory", "mem.confirm", {"id": WAITING_ID}] in calls(page)
    assert not [c for c in calls(page) if c[0] == "memory_decide"]


def test_a_stated_item_has_no_confirm_button_and_a_held_back_one_says_why(page):
    open_memory(page, tab="facts")
    page.locator("#fact-list .mrow").first.click()
    page.wait_for_selector("#fact-source")
    assert page.locator("#fact-detail >> text=Confirm…").count() == 0
    page.locator("#fact-list .mrow").nth(2).click()
    page.wait_for_function("() => document.querySelector('#fact-detail .restart')")
    assert "reads like an instruction" in page.locator("#fact-detail .restart").inner_text()


def test_adding_sends_exactly_what_was_typed_and_the_chosen_kind(page):
    open_memory(page, tab="facts")
    page.fill("#fact-new", "I like blue")
    page.click("text=A preference")
    page.click("text=Remember it")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'mem.add')")
    assert ["memory", "mem.add", {"content": "I like blue", "kind": "preference"}] in calls(page)


def test_saving_an_edit_sends_the_new_text(page):
    open_memory(page, tab="facts")
    page.locator("#fact-list .mrow").first.click()
    page.wait_for_selector("#fact-text")
    page.fill("#fact-text", "changed wording")
    page.click("text=Save change")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'mem.edit')")
    assert ["memory", "mem.edit", {"id": MEMORY_ID, "content": "changed wording"}] in calls(page)


def test_open_that_task_goes_to_the_history_record(page):
    open_memory(page, tab="facts")
    page.locator("#fact-list .mrow").nth(1).click()
    page.wait_for_selector("#fact-open-run")
    page.click("#fact-open-run")
    page.wait_for_selector("#history-detail table")
    assert ["memory", "runs.get", {"id": RUN_ID}] in calls(page)


def test_the_filter_asks_for_that_state_only(page):
    open_memory(page, tab="facts")
    page.click("#memory-body >> text=Waiting for you")
    page.wait_for_function(
        "() => window.__zoro.calls.some(c => c[1] === 'mem.list' && c[2].state === 'waiting')"
    )


def test_the_data_tab_exports_and_wipes_only_through_requests_and_a_card(page):
    open_memory(page, tab="facts")
    page.click("#memory-tabs >> text=Your data")
    page.wait_for_selector("#data-export")
    page.click("#data-export")
    page.click("#data-wipe")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'data.wipe')")
    assert ["memory", "data.export", {}] in calls(page)
    assert ["memory", "data.wipe", {}] in calls(page)
    assert not [c for c in calls(page) if c[0] == "memory_decide"]


def test_earlier_wordings_load_one_page_at_a_time_and_none_are_hidden(page):
    def wording(n):
        return {
            "revision": n,
            "changed_at": "2026-10-15T09:05:00+00:00",
            "content": f"wording {n}",
            "confidence": "stated",
            "source_ref": "x",
            "reason": "edited by you",
        }

    paged = {
        **STATED,
        "revisions": [wording(n) for n in range(1, 11)],
        "revisions_total": 15,
        "revisions_offset": 0,
        "revisions_more": True,
    }
    rest = {
        **STATED,
        "revisions": [wording(n) for n in range(11, 16)],
        "revisions_total": 15,
        "revisions_offset": 10,
        "revisions_more": False,
    }
    page.evaluate(
        """([a, b]) => window.__zoro.setAnswer((action, params) => {
            const ok = (data) => ({ok: true, data});
            if (action === 'mem.list' || action === 'mem.search') {
              return ok({memories: [a], has_more: false, offset: 0});
            }
            if (action === 'mem.get') return ok(params.rev_offset ? b : a);
            return ok({});
        })""",
        [paged, rest],
    )
    open_memory(page, tab=None)
    page.click("#fact-list .mrow")
    page.wait_for_selector("#fact-earlier li")
    assert page.locator("#fact-earlier li").count() == 10
    assert "5 more" in page.locator("#fact-earlier-more").inner_text()
    page.click("#fact-earlier-more")
    page.wait_for_function("document.querySelectorAll('#fact-earlier li').length === 15")
    assert page.locator("#fact-earlier-more").count() == 0
    assert "wording 15" in page.locator("#fact-earlier").inner_text()
    assert ["memory", "mem.get", {"id": MEMORY_ID, "rev_offset": 10}] in calls(page)


def test_the_home_screen_lists_only_what_the_view_says_and_links_to_the_source(page):
    page.set_viewport_size({"width": 1120, "height": 740})
    remembered = [
        {
            "id": MEMORY_ID,
            "text": "I like <b>blue</b>",
            "by": "stated by you",
            "date": "2026-10-15",
            "scope": "personal",
        }
    ]
    quiet = {"on": True, "problem": None, "decision": None, "remembered": remembered}
    set_view(page, base_view(memory=quiet))
    page.click("#side-toggle")  # The start screen keeps it out of the way.
    assert page.locator("#remembered-panel").is_visible()
    assert "I like <b>blue</b>" in page.locator("#remembered-list").inner_text()
    assert page.locator("#remembered-list b").count() == 0
    assert "stated by you" in page.locator("#remembered-list").inner_text()
    page.click("#remembered-list >> text=Where from?")
    page.wait_for_selector("#fact-source")
    assert ["memory", "mem.get", {"id": MEMORY_ID}] in calls(page)


def test_with_nothing_remembered_the_home_screen_says_nothing_about_memory(page):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": []}
    set_view(page, base_view(memory=quiet))
    assert page.locator("#remembered-panel").is_hidden()


# ------------------------------------------------------------------ 6.3: Skills


def open_skills(page, offer=None):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": offer}
    set_view(page, base_view(memory=quiet))
    page.click("#tab-memory")
    page.wait_for_selector("#fact-list .mrow")
    page.click("#memory-tabs >> text=Skills")
    page.wait_for_selector("#skill-list .mrow")


def test_the_skills_tab_lists_each_skill_with_its_version_and_scope(page):
    open_skills(page)
    meta = page.locator("#skill-list .mrow .mmeta").first.inner_text()
    assert "v2" in meta and "everywhere" in meta and "on" in meta
    assert page.locator("#skill-list img, #skill-list script").count() == 0
    assert ["memory", "skill.list", {"offset": 0}] in calls(page)


def test_a_skill_shows_its_steps_as_text_its_needs_and_that_it_grants_nothing(page):
    open_skills(page)
    page.locator("#skill-list .mrow").first.click()
    page.wait_for_selector("#skill-steps")
    steps = page.locator("#skill-steps").inner_text()
    assert "click button “<b>Send</b> order”" in steps and "{text_1}" in steps
    assert page.locator("#skill-steps b").count() == 0
    detail = page.locator("#skill-detail").inner_text()
    assert "Needs: browser.click, browser.navigate, browser.type" in detail
    assert "no permissions of its own" in detail and "asks before every write" in detail
    assert page.evaluate("() => window.__pwned") is None


def test_running_a_skill_sends_the_values_typed_this_time(page):
    open_skills(page)
    page.locator("#skill-list .mrow").first.click()
    page.wait_for_selector("#param-text_1")
    assert page.input_value("#param-text_1") == "Happy birthday"  # the saved default
    page.fill("#param-text_1", "for Meera")
    page.click("#skill-run")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.run')")
    assert ["memory", "skill.run", {"id": SKILL_ID, "params": {"text_1": "for Meera"}}] in calls(
        page
    )
    assert not [c for c in calls(page) if c[0] in ("approve", "deny")]
    assert page.locator("#view-chat").is_visible()  # the run shows up in the chat like any task


def test_saving_changes_makes_a_new_version_with_the_edited_defaults(page):
    open_skills(page)
    page.locator("#skill-list .mrow").first.click()
    page.wait_for_selector("#skill-name")
    page.fill("#skill-name", "The usual gift")
    page.fill("#param-text_1", "")
    page.click("#skill-save")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.edit')")
    sent = next(c for c in calls(page) if c[1] == "skill.edit")[2]
    assert sent["id"] == SKILL_ID and sent["name"] == "The usual gift"
    assert sent["defaults"] == {"text_1": None}  # a cleared default is sent as nothing


def test_switching_off_and_deleting_only_send_requests(page):
    open_skills(page)
    page.locator("#skill-list .mrow").first.click()
    page.wait_for_selector("#skill-toggle")
    page.click("#skill-toggle")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.enable')")
    assert ["memory", "skill.enable", {"id": SKILL_ID, "on": False}] in calls(page)
    page.click("#skill-delete")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.delete')")
    assert not [c for c in calls(page) if c[0] == "memory_decide"]


def test_an_earlier_version_is_read_only_and_cannot_be_run(page):
    open_skills(page)
    page.locator("#skill-list .mrow").first.click()
    page.wait_for_selector("#skill-steps")
    page.click("#skill-detail >> text=Version 1")
    page.wait_for_function(
        "() => document.querySelector('#skill-detail h2').textContent.includes('earlier')"
    )
    assert page.locator("#skill-run").count() == 0 and page.locator("#skill-save").count() == 0
    assert page.locator("#skill-name").is_disabled()
    assert ["memory", "skill.get", {"id": SKILL_ID, "version": 1}] in calls(page)


def test_the_skills_tab_offers_to_save_the_last_task_but_only_asks(page):
    open_skills(page, offer=OFFER)
    assert "order a gift" in page.locator("#skill-offer").inner_text()
    page.click("#skill-offer-review")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.propose')")
    assert not [c for c in calls(page) if c[0] == "memory_decide"]


def test_after_a_successful_task_the_chat_offers_a_skill_and_the_buttons_only_ask_or_dismiss(page):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": OFFER}
    set_view(page, base_view(memory=quiet))
    page.click("#tab-chat")
    page.fill("#command", "order a gift")
    page.press("#command", "Enter")
    done = base_view(
        memory=quiet,
        result={
            "status": "completed",
            "verification": "evidence_bound",
            "text": "ordered",
            "line": "Done — and I can point to where it came from.",
            "answer": "Ordered.",
            "files": [],
        },
    )
    set_view(page, done)
    card = page.locator("#offer-card")
    assert card.is_visible() and "a plan, not a permission" in card.inner_text()
    card.locator("text=Review and save…").click()
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.propose')")
    card.locator("text=Not now").click()
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'skill.dismiss')")
    assert not [c for c in calls(page) if c[0] in ("approve", "deny", "memory_decide")]


def test_the_chat_offers_by_itself_only_after_three_successes(page):
    done = {"status": "completed", "verification": "evidence_bound", "text": "ordered"}
    done.update(line="Done.", answer="Ordered.", files=[])
    page.click("#tab-chat")
    for times, shown in ((1, 0), (2, 0), (3, 1)):
        quiet = {"on": True, "problem": None, "decision": None, "remembered": []}
        quiet["offer"] = {**OFFER, "times": times, "phrases": ["Order {text_1}"]}
        set_view(page, base_view(memory=quiet))
        page.fill("#command", "order a gift")
        page.press("#command", "Enter")
        set_view(page, base_view(memory=quiet, result=done))
        assert page.locator("#offer-card").count() == shown, times
    assert "done this 3 times" in page.locator("#offer-card").inner_text()


def test_a_general_answer_says_it_is_unchecked_and_check_it_asks_again_with_tools(page):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": None}
    set_view(page, base_view(memory=quiet))
    page.click("#tab-chat")
    page.fill("#command", "why is the sky blue")
    page.press("#command", "Enter")
    result = {"status": "completed", "verification": "unverified", "text": "x", "files": []}
    result.update(line="From general knowledge, not checked", answer="Scattering.", unchecked=True)
    set_view(page, base_view(memory=quiet, result=result))
    assert "not checked" in page.locator("#chat-panel, main").first.inner_text()
    page.click("#check-it")
    page.wait_for_function(
        "() => window.__zoro.calls.some(c => c[0] === 'submit' && c[1].startsWith('Check this'))"
    )


def test_notes_about_apps_are_text_and_can_be_changed(page):
    open_skills(page)
    page.wait_for_selector("#app-notes li input")
    assert page.locator("#app-notes b").count() == 0
    assert page.input_value("#app-notes li input") == "<b>x</b>"
    page.fill("#app-notes li input", "Save is Ctrl+S here")
    page.locator("#app-notes li >> text=Save").first.click()
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'note.edit')")
    page.fill("#note-app", "Files")
    page.fill("#note-text", "F2 renames here")
    page.click("#note-add")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'note.add')")
    page.locator("#app-notes li >> text=Delete").first.click()
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'note.delete')")


def test_no_offer_card_when_the_view_has_no_offer(page):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": None}
    set_view(page, base_view(memory=quiet))
    page.click("#tab-chat")
    page.fill("#command", "hi")
    page.press("#command", "Enter")
    set_view(
        page,
        base_view(
            memory=quiet,
            result={
                "status": "completed",
                "verification": "unverified",
                "text": "x",
                "line": "Finished.",
                "answer": "x",
                "files": [],
            },
        ),
    )
    assert page.locator("#offer-card").count() == 0


# ------------------------------------------------------------------ 6.4: corrections


def finish_a_task(page, memory):
    set_view(page, base_view(memory=memory))
    page.click("#tab-chat")
    page.fill("#command", "sort my invoices")
    page.press("#command", "Enter")
    set_view(
        page,
        base_view(
            memory=memory,
            result={
                "status": "completed",
                "verification": "unverified",
                "text": "ok",
                "line": "Finished, but I couldn't check this against a source.",
                "answer": "Sorted.",
                "files": [],
            },
        ),
    )


def test_a_finished_task_offers_a_way_to_correct_it_and_the_text_goes_only_to_the_request(page):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": None}
    finish_a_task(page, quiet)
    page.click("#correction >> text=That's not right…")
    page.fill("#correction-text", "No, put invoices in Finance.")
    page.press("#correction-text", "Enter")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'correct')")
    assert ["memory", "correct", {"text": "No, put invoices in Finance."}] in calls(page)
    assert [c for c in calls(page) if c[0] == "submit"] == [
        ["submit", "sort my invoices"]
    ]  # only the task
    assert not [c for c in calls(page) if c[0] in ("approve", "deny", "memory_decide")]


def test_the_correction_box_sends_nothing_when_empty(page):
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": None}
    finish_a_task(page, quiet)
    page.click("#correction >> text=That's not right…")
    page.click("#correction-send")
    page.wait_for_timeout(200)
    assert not [c for c in calls(page) if c[1:2] == ["correct"]]


def test_no_correction_link_when_memory_is_off(page):
    off = {"on": False, "problem": "Memory is off", "decision": None, "remembered": []}
    finish_a_task(page, off)
    assert page.locator("#correction").count() == 0


# ------------------------------------------------------------------ 6.5: Projects

PROJECT_ID = "9e" * 16
PROJECT = {
    "id": PROJECT_ID,
    "name": "Pramaan",
    "description": "the audit project",
    "created_at": "2026-10-15T09:00:00+00:00",
    "updated_at": "2026-10-15T09:00:00+00:00",
    "active": False,
    "counts": {"memories": 2, "skills": 1, "runs": 3, "folders": 1},
    "folders": [
        {
            "id": "f1" * 16,
            "label": "Docs",
            "path": "C:\\Work\\<b>Docs</b>",
            "added_at": "2026-10-15T09:00:00+00:00",
            "access": "reference only",
        }
    ],
}


def open_projects(page, project=None):
    quiet = {
        "on": True,
        "problem": None,
        "decision": None,
        "remembered": [],
        "offer": None,
        "project": project,
    }
    set_view(page, base_view(memory=quiet))
    page.evaluate(
        """(p) => {
          const previous = window.__zoro.answer;
          window.__zoro.setAnswer((action, params) => {
            const ok = (data) => ({ok: true, data});
            if (action === 'mem.list') return ok({memories: [], has_more: false, offset: 0});
            if (action === 'project.list') return ok({projects: [p], active: null});
            if (action === 'project.get') return ok(p);
            if (action === 'project.status') {
              return ok({id: p.id, name: p.name, description: '', counts: p.counts,
                         folders: p.folders,
                         memories: [{text: 'The Pramaan deadline is Friday', by: 'stated by you',
                                     date: '2026-10-15'}],
                         skills: [], runs: []});
            }
            if (action === 'project.switch') return ok({project: null});
            return ok({});
          });
        }""",
        PROJECT,
    )
    page.click("#tab-memory")
    page.wait_for_selector("#memory-tabs button")
    page.click("#memory-tabs >> text=Projects")
    page.wait_for_selector("#project-list .mrow")


def test_the_projects_tab_lists_projects_and_says_a_project_is_not_access(page):
    open_projects(page)
    assert "2 remembered" in page.locator("#project-list .mrow").first.inner_text()
    page.locator("#project-list .mrow").first.click()
    page.wait_for_selector("#project-folders")
    folders = page.locator("#project-folders").inner_text()
    assert "<b>Docs</b>" in folders and "reference only — no access" in folders
    assert page.locator("#project-folders b").count() == 0
    assert "notes, not access" in page.locator("#project-detail").inner_text()
    assert not [c for c in calls(page) if c[0] in ("pick_folder", "approve", "memory_decide")]


def test_using_a_project_and_creating_one_send_only_their_requests(page):
    open_projects(page)
    page.fill("#project-new-name", "Atlas")
    page.fill("#project-new-description", "the migration")
    page.click("#project-create")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'project.create')")
    assert ["memory", "project.create", {"name": "Atlas", "description": "the migration"}] in calls(
        page
    )
    page.locator("#project-list .mrow").first.click()
    page.wait_for_selector("#project-switch")
    page.click("#project-switch")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'project.switch')")
    assert ["memory", "project.switch", {"id": PROJECT_ID}] in calls(page)


def test_the_status_button_shows_what_the_projects_scope_returned(page):
    open_projects(page)
    page.locator("#project-list .mrow").first.click()
    page.wait_for_selector("#project-report")
    page.click("#project-report")
    page.wait_for_selector("#project-report-box")
    assert "The Pramaan deadline is Friday" in page.locator("#project-report-box").inner_text()


def test_noting_a_folder_and_granting_a_folder_are_separate_buttons(page):
    open_projects(page)
    page.locator("#project-list .mrow").first.click()
    page.wait_for_selector("#project-folder-add")
    page.click("#project-folder-add")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'project.folder.add')")
    assert ["memory", "project.folder.add", {"id": PROJECT_ID}] in calls(page)
    assert not [c for c in calls(page) if c[0] == "pick_folder"]  # noting is not granting
    page.click("#project-grant")
    assert ["pick_folder"] in calls(page)


def test_the_header_says_which_project_is_in_use(page):
    open_projects(page, project={"id": PROJECT_ID, "name": "Pramaan"})
    scope = page.locator("#memory-scope").inner_text()
    assert "“Pramaan”" in scope and "only its memory, skills and history" in scope
    open_projects_none = page
    set_view(
        open_projects_none,
        base_view(
            memory={
                "on": True,
                "problem": None,
                "decision": None,
                "remembered": [],
                "project": None,
            }
        ),
    )
    assert "No project" in page.locator("#memory-scope").inner_text()


def test_deleting_a_project_only_asks(page):
    open_projects(page)
    page.locator("#project-list .mrow").first.click()
    page.wait_for_selector("#project-delete")
    page.click("#project-delete")
    page.wait_for_function("() => window.__zoro.calls.some(c => c[1] === 'project.delete')")
    assert not [c for c in calls(page) if c[0] == "memory_decide"]


def test_a_list_never_keeps_more_than_five_hundred_rows_in_the_page(page):
    page.evaluate(
        """() => window.__zoro.setAnswer((action, params) => {
            if (action === 'mem.list') {
              return {ok: true, data: {memories: [], has_more: false, offset: 0}};
            }
            if (action === 'runs.list') {
              const base = params.before || 10000;
              const runs = Array.from({length: 300}, (_, i) => ({
                id: String(base - i).padStart(32, '0'),
                goal: 'job ' + (base - i), status: 'completed', verification: null,
                started_at: '2026-10-15T09:00:00+00:00', finished_at: '2026-10-15T09:00:02+00:00',
                tool_count: 0, model_calls: 1, has_note: false}));
              return {ok: true, data: {runs, next_before: base - 300}};
            }
            return {ok: true, data: {}};
        })"""
    )
    quiet = {"on": True, "problem": None, "decision": None, "remembered": [], "offer": None}
    set_view(page, base_view(memory=quiet))
    page.click("#tab-memory")
    page.wait_for_selector("#memory-tabs button")
    page.click("#memory-tabs >> text=History")
    page.wait_for_selector("#history-list .mrow")
    assert page.locator("#history-list .mrow").count() == 300
    page.click("#history-more")
    page.wait_for_function("() => document.querySelectorAll('#history-list .mrow').length > 300")
    assert page.locator("#history-list .mrow").count() == 500
    assert page.locator("#history-more").is_hidden()
    assert "first 500" in page.locator("#history-status").inner_text()


def test_teach_review_renames_and_trims_before_the_card(page):
    open_skills(page)
    page.evaluate("""() => window.__zoro.setAnswer(action => ({
        ok: true, data: action === 'skill.finish' ?
        {name: 'My steps',steps:['1. Filter','2. Next']} : {}
    }))""")
    page.click("#teach")
    assert ["memory", "skill.teach", {}] in calls(page)
    set_view(page, base_view(teaching=True, memory={"on": True, "offer": None}))
    page.click("#teach")
    page.fill("#lesson-name", "My filter")
    page.click("#lesson-trim")
    page.click("#lesson-save")
    assert ["memory", "skill.review", {"name": "My filter", "count": 1}] in calls(page)
    assert not [c for c in calls(page) if c[0] == "memory_decide"]
