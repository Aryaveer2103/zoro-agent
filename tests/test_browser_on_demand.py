"""The window's browser starts at the first use, not with Zoro, and again after it was closed."""

import asyncio

import pytest
from playwright.async_api import Error

from zoro.tools.base import ToolError
from zoro.tools.browser.on_demand import OnDemandBrowser


class Fake:
    """Stands in for PlaywrightBackend."""

    made: list["Fake"] = []
    problem: Exception | None = None

    def __init__(self, **options):
        self.options, self.closed, self.gone, self.snapshot = options, False, False, 0
        self.artifact_dir = options["artifact_dir"]
        Fake.made.append(self)

    async def __aenter__(self):
        await asyncio.sleep(0)
        if Fake.problem is not None:
            raise Fake.problem
        return self

    async def __aexit__(self, *_):
        self.closed = True

    @property
    def usable(self):
        return not self.gone

    async def navigate(self, url):
        self.snapshot += 1
        return url, self.artifact_dir

    async def invalidate_snapshot(self):
        self.snapshot += 1


@pytest.fixture(autouse=True)
def clean():
    Fake.made, Fake.problem = [], None


async def test_nothing_starts_before_the_first_use_and_then_once(tmp_path):
    async with OnDemandBrowser(artifact_dir=tmp_path, headless=True, backend=Fake) as browser:
        await browser.invalidate_snapshot()  # A take over without a browser changes nothing.
        browser.artifact_dir = tmp_path / "task"
        assert Fake.made == []
        first, second = await asyncio.gather(browser.navigate("a"), browser.navigate("b"))
        assert (first, second) == (("a", tmp_path / "task"), ("b", tmp_path / "task"))
        assert len(Fake.made) == 1 and Fake.made[0].options["headless"] is True
        browser.artifact_dir = tmp_path / "next"
        assert await browser.navigate("c") == ("c", tmp_path / "next")
    assert Fake.made[0].closed


async def test_never_used_means_never_started_or_closed(tmp_path):
    async with OnDemandBrowser(artifact_dir=tmp_path, backend=Fake):
        pass
    assert Fake.made == []


async def test_a_window_the_person_closed_opens_again_and_old_element_ids_stay_dead(tmp_path):
    async with OnDemandBrowser(artifact_dir=tmp_path, backend=Fake) as browser:
        await browser.navigate("a")
        Fake.made[0].snapshot = 7
        Fake.made[0].gone = True
        await browser.navigate("b")
        assert len(Fake.made) == 2 and Fake.made[0].closed
        assert Fake.made[1].options["first_snapshot"] == 8


async def test_a_missing_browser_is_said_plainly_and_can_be_repaired(tmp_path):
    Fake.problem = Error("Executable doesn't exist at /somewhere/chrome")
    async with OnDemandBrowser(artifact_dir=tmp_path, backend=Fake) as browser:
        with pytest.raises(ToolError) as refused:
            await browser.navigate("a")
        assert refused.value.code == "browser_missing" and "/somewhere" not in str(refused.value)
        Fake.problem = None
        assert (await browser.navigate("a"))[0] == "a"


@pytest.mark.browser
async def test_the_real_browser_starts_late_and_comes_back(tmp_path):
    async with OnDemandBrowser(artifact_dir=tmp_path, headless=True) as browser:
        assert browser.started is False
        before = await browser.get_page_state()
        assert before.url == "about:blank" and browser.started
        for page in list(browser._now._context.pages):
            await page.close()
        again = await browser.get_page_state()
        assert again.url == "about:blank" and browser._now.snapshot > 1
