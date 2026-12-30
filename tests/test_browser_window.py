"""D224: Zoro's browser opens without taking the keyboard away from the person."""

import asyncio
import os
from dataclasses import replace

import pytest

from zoro.desktop.compositor import Window
from zoro.tools.browser import window as browser_window
from zoro.tools.browser.window import keep_the_keyboard

LETTER = Window(1, "Letter", 1, (0, 0, 800, 600), True, False, True)
CHAT = Window(2, "Chat", 1, (0, 0, 800, 600), False, False, True)
BROWSER = Window(9, "Chromium", os.getpid(), (0, 0, 800, 600), False, False, True)


class Screen:
    def __init__(self, *windows):
        self.all, self.given = list(windows), []

    def windows(self):
        return list(self.all)

    def front(self, number):
        self.all = [replace(w, focused=w.id == number) for w in self.all]

    def focus(self, number):
        self.given.append(number)
        self.front(number)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(browser_window, "_WAIT_S", 0.5)
    monkeypatch.setattr(browser_window, "_STAY_S", 0.1)


async def opened(screen):
    task = keep_the_keyboard(screen)
    await asyncio.sleep(0.05)
    screen.all.append(BROWSER)
    screen.front(BROWSER.id)
    return task


async def test_the_window_that_the_person_types_in_gets_the_keyboard_back():
    screen = Screen(LETTER, CHAT)
    await (await opened(screen))
    assert screen.given == [LETTER.id]


async def test_it_does_not_pull_the_person_back_when_they_went_elsewhere():
    screen = Screen(LETTER, CHAT)
    task = keep_the_keyboard(screen)
    await asyncio.sleep(0.05)
    screen.all.append(BROWSER)
    screen.front(CHAT.id)
    await task
    assert screen.given == []


async def test_from_zoros_own_window_the_browser_opens_in_front():
    screen = Screen(replace(LETTER, pid=os.getpid()), CHAT)
    await (await opened(screen))
    assert screen.given == []


async def test_another_programs_new_window_is_none_of_its_business():
    screen = Screen(LETTER)
    task = keep_the_keyboard(screen)
    await asyncio.sleep(0.05)
    screen.all.append(replace(CHAT, id=5))
    screen.front(5)
    await task
    assert screen.given == []


async def test_a_compositor_that_fails_never_stops_the_browser():
    class Broken(Screen):
        def windows(self):
            raise OSError("gone")

    await keep_the_keyboard(Broken())
