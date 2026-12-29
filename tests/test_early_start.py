"""Voice starts early (D197): half a sentence may get things ready, never do something."""

import asyncio
from types import SimpleNamespace

import pytest

from zoro.shell.early import EarlyStart, stable, wanted
from zoro.tools.browser.on_demand import OnDemandBrowser


class Made:
    """The browser program behind OnDemandBrowser."""

    open = 0
    usable, snapshot = True, 0

    def __init__(self, **_):
        self.calls = []

    async def __aenter__(self):
        Made.open += 1
        return self

    async def __aexit__(self, *_):
        Made.open -= 1

    async def navigate(self, url):
        self.calls.append(url)


class Desktop:
    def __init__(self):
        self.used = []

    def __getattr__(self, name):
        async def call(*_, **__):
            self.used.append(name)

        return call


@pytest.fixture
def parts(tmp_path):
    Made.open = 0
    tasks, notes = [], []
    session = SimpleNamespace(
        browser=OnDemandBrowser(artifact_dir=tmp_path, backend=Made), desktop=Desktop()
    )
    idle = [True]
    early = EarlyStart(
        lambda: session,
        lambda: idle[0],
        lambda *row: notes.append(row),
        lambda job: tasks.append(asyncio.ensure_future(job)),
        unused_s=0.05,
    )
    return SimpleNamespace(early=early, session=session, idle=idle, tasks=tasks, notes=notes)


def test_only_words_that_two_readings_agree_on_count():
    assert stable("open the web side", "open the website of") == "open the"
    assert stable("Open the website", "open the website, please") == "open the website,"
    assert stable("", "open the website") == ""


@pytest.mark.parametrize(
    "words, expected",
    [
        ("go to example.com and", {"browser"}),
        ("open example dot org and tell me", {"browser"}),
        ("open the website of the town", {"browser"}),
        ("in the Files app press", {"desktop"}),
        ("delete everything in my downloads", set()),
        ("pay the bill and send", set()),
        ("what is a window", set()),
        ("open firefox", set()),
    ],
)
def test_only_clear_words_get_something_ready(words, expected):
    assert wanted(words) == expected


async def test_the_browser_starts_empty_while_the_person_speaks_and_the_task_finds_it(parts):
    for text in ("go to", "go to example.com", "go to example.com and delete my account"):
        parts.early.heard(text)
    await asyncio.sleep(0.01)
    assert Made.open == 1 and parts.session.browser._now.calls == []  # No address was opened.
    assert len(parts.tasks) == 1  # Once per sentence.
    await parts.session.browser.navigate("https://example.com")
    await asyncio.sleep(0.15)
    assert Made.open == 1  # It is used now, so it stays.


async def test_a_browser_that_nobody_needed_closes_again(parts):
    parts.early.heard("open the website")
    parts.early.heard("open the website no forget it")
    await asyncio.sleep(0.01)
    assert Made.open == 1
    parts.early.heard("")
    await asyncio.sleep(0.15)
    assert Made.open == 0


async def test_one_reading_a_running_task_or_a_repeated_view_start_nothing(parts):
    parts.early.heard("open the website")
    parts.early.heard("open the website")  # Only the view was published again.
    parts.idle[0] = False
    parts.early.heard("open the website of")
    await asyncio.sleep(0.01)
    assert parts.tasks == []


async def test_the_desktop_is_only_connected_to_and_no_tool_runs(parts):
    parts.early.heard("in the Files app press Delete")
    parts.early.heard("in the Files app press Delete all")
    await asyncio.sleep(0.01)
    assert parts.session.desktop.used == ["connect"]


async def test_a_failure_waits_for_the_task_and_stops_nothing(parts):
    async def broken():
        raise RuntimeError("no display")

    parts.session.browser.warm = broken
    parts.early.heard("open the website")
    parts.early.heard("open the website now")
    await asyncio.gather(*parts.tasks)
    assert parts.notes == [("early start", "browser was not ready (RuntimeError)")]
