"""Phase 9 (D119.4): the work view shows the route and the task budget only when routing is
configured, as text, in real Chromium with a stand-in bridge (marker: browser)."""

import pytest
from ui_harness import base_view, open_page, set_view

pytestmark = pytest.mark.browser

HOSTILE = '<img src=x onerror="window.__pwned=1"> fake:model'


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        chromium = p.chromium.launch()
        yield chromium
        chromium.close()


@pytest.fixture
def work(browser):
    page = browser.new_page(viewport={"width": 1120, "height": 680})
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    open_page(page)
    page.keyboard.press("Control+1")
    page.wait_for_selector("#view-chat:not([hidden])")
    yield page
    assert errors == []
    page.close()


def routing(line):
    return {
        "route": "fast_model",
        "tier": "fast",
        "label": "Fast model x",
        "reason": "rule:summarise_page",
        "model": "x",
        "budget": {},
        "line": line,
        "escalations": 0,
    }


def test_no_routing_key_shows_no_route_line(work):
    set_view(work, base_view(running=True, goal="list files"))
    assert work.is_hidden("#work-route")


def test_the_route_and_budget_line_is_shown_as_text(work):
    line = "Fast path: workspace.list (no model) · 0 of 24 model calls · 0 s of 300 s"
    set_view(work, base_view(running=True, goal="list files", routing=routing(line)))
    assert work.is_visible("#work-route")
    assert work.text_content("#work-route") == line
    set_view(work, base_view(running=True, goal="list files", routing=None))
    assert work.is_hidden("#work-route")


def test_model_text_in_the_line_is_never_markup(work):
    set_view(work, base_view(running=True, goal="g", routing=routing(HOSTILE)))
    assert work.text_content("#work-route") == HOSTILE
    assert work.evaluate("window.__pwned") is None
    assert work.query_selector("#work-route img") is None
