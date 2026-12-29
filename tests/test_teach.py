import pytest

from zoro.memory.errors import MemoryRefused
from zoro.memory.teach import Demonstration


@pytest.mark.browser
async def test_demonstrate_and_review_before_saving():
    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        browser = await pw.chromium.launch()
        page = await browser.new_page()
        await page.route(
            "https://example.test/**",
            lambda route: route.fulfill(
                content_type="text/html",
                body="""<input aria-label="Search"><button type="button">Filter</button>
            <button type="button">Buy</button>
            <button type="button">Help</button>""",
            ),
        )
        await page.goto("https://example.test/?omit=private")
        demo = await Demonstration.start(page)
        await page.evaluate("document.querySelector('button').click()")
        await page.locator("input").first.press_sequentially("private words")
        await page.get_by_text("Filter").click()
        assert demo.actions and not demo.blocked, (demo.actions, demo.blocked)
        draft = await demo.finish()
        assert [s.tool for s in draft.plan.steps] == ["browser.type", "browser.click"]
        assert draft.plan.steps[0].args == {"text": "{text_1}"}
        assert "private" not in repr(draft)
        assert draft.plan.params[0].default is None
        await page.evaluate("document.body.insertAdjacentHTML('beforeend','<input type=password>')")
        for selector in ["input[type=password]", "text=Buy"]:
            demo = await Demonstration.start(page)
            await page.get_by_text("Help").click()
            await page.locator(selector).click()
            with pytest.raises(MemoryRefused):
                await demo.finish()
        await browser.close()


def test_edit_cannot_add_steps_or_authority():
    from zoro.memory.requests import parse

    assert parse("skill.teach", {})[1] == {}
    assert parse("skill.review", {"name": "Look up", "count": 1})[1]["count"] == 1
    for bad in [{"count": 0}, {"count": True}, {"approved": True}, {"steps": []}]:
        with pytest.raises(ValueError):
            parse("skill.review", {"name": "Look up", "count": 1, **bad})


async def test_shell_reviews_only_the_edited_steps_and_saves_on_yes(tmp_path):
    from test_memory_shell import Rig

    from zoro.memory.teach import Demonstration

    rig = await Rig(tmp_path).start()

    class Demo:
        async def finish(self):
            d = Demonstration(self, 1, "https://example.test/")
            d.actions = ["b1", "b2"]
            return await d.finish()

        async def send(self, *args):
            return {"result": {"value": "https://example.test/"}}

        async def detach(self):
            pass

        async def begin_lesson(self):
            return self

    try:
        rig.h.session.browser = Demo()
        assert (await rig.ask("skill.teach"))["ok"]
        assert not rig.h.core.idle()
        assert (await rig.ask("skill.finish"))["ok"]
        assert rig.h.core.idle()
        assert (await rig.ask("skill.review", name="My steps", count=1))["decision"]
        assert "Sort" not in str(rig.decision())
        assert "Search" in str(rig.decision())
        await rig.decided()
        assert len((await rig.ask("skill.list"))["data"]["skills"]) == 1
    finally:
        await rig.stop()
