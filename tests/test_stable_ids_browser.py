"""D131: an element ID stays with its exact node across actions, and never moves to another."""

import pytest

from zoro.tools.base import ToolError
from zoro.tools.browser.playwright_backend import PlaywrightBackend

pytestmark = pytest.mark.browser

PAGE = """<main><h1>Form</h1><label>Name <input id=n></label><label>Email <input id=e></label>
<button id=b onclick="document.querySelector('#out').textContent='sent'">Send</button>
<p id=out></p></main>"""


@pytest.fixture
async def browser(tmp_path):
    async with PlaywrightBackend(artifact_dir=tmp_path) as backend:
        await backend._current_page().set_content(PAGE)
        yield backend


def ids(view):
    return {e.name: e.id for e in view.elements}


async def test_ids_survive_actions_on_an_unchanged_page(browser):
    first = ids(await browser.get_page_state())
    second = ids(await browser.type(first["Name"], "Ada"))
    assert second == first
    await browser.type(first["Email"], "ada@example.com")
    view = await browser.click(first["Send"])
    assert "sent" in view.text and ids(view) == first


async def test_a_replaced_node_gets_a_new_id_and_the_old_one_is_stale(browser):
    first = ids(await browser.get_page_state())
    page = browser._current_page()
    await page.evaluate(
        "() => { const b = document.querySelector('#b'); b.outerHTML = b.outerHTML }"
    )
    with pytest.raises(ToolError) as caught:
        await browser.click(first["Send"])
    assert caught.value.code == "stale_element"
    second = ids(await browser.get_page_state())
    assert second["Send"] != first["Send"] and second["Name"] == first["Name"]


async def test_a_node_whose_meaning_changed_is_refused(browser):
    first = ids(await browser.get_page_state())
    page = browser._current_page()
    await page.evaluate("() => { document.querySelector('#b').textContent = 'Delete account' }")
    with pytest.raises(ToolError) as caught:
        await browser.click(first["Send"])
    assert caught.value.code == "target_changed"
    assert await page.evaluate("() => document.querySelector('#out').textContent") == ""


async def test_ids_are_not_visible_to_the_page_and_end_with_the_document(browser):
    first = ids(await browser.get_page_state())
    page = browser._current_page()
    assert first["Send"] not in await page.content()
    await page.set_content(PAGE)
    with pytest.raises(ToolError):
        await browser.click(first["Send"])
    assert not set(ids(await browser.get_page_state()).values()) & set(first.values())


async def test_take_over_forgets_every_id(browser):
    first = ids(await browser.get_page_state())
    await browser.invalidate_snapshot()
    with pytest.raises(ToolError):
        await browser.click(first["Send"])
    assert not set(ids(await browser.get_page_state()).values()) & set(first.values())
