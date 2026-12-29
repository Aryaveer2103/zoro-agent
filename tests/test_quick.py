"""Exact commands without a model (D176). The phrases were fixed before the parser."""

import pytest
from quick_phrases import APPS, FOLLOW_UPS, MODEL, PHRASES

from zoro.quick import NOT_CLEAR, Quick, follow, understand


def told(command):
    found = understand(command, APPS)
    if found is None:
        return None
    return (found.kind, found.value, found.note) if found.note else (found.kind, found.value)


@pytest.mark.parametrize(("phrase", "right"), PHRASES)
def test_no_phrase_does_the_wrong_thing(phrase, right):
    assert told(phrase) in (right, MODEL)


def test_how_many_need_no_model():
    exact = [p for p, right in PHRASES if right is not MODEL]
    missed = [p for p in exact if told(p) is None]
    assert not missed, missed


@pytest.mark.parametrize(
    "command",
    [
        "",
        "open firefox\nand delete it",
        "open unknown-app",
        "open https://user:pass@example.com/",
        "undo undo",
        "volume 101",
        "set a timer for 0 minutes",
        "x" * 300,
    ],
)
def test_what_is_not_exact_goes_to_the_model(command):
    assert understand(command, APPS) is None


@pytest.mark.parametrize(("last", "phrase", "right"), FOLLOW_UPS)
def test_follow_ups_are_about_the_last_action_only(last, phrase, right):
    before = Quick(*last) if last else None
    found = follow(phrase, before) or understand(phrase, APPS)
    got = None if found is None or found == NOT_CLEAR else (found.kind, found.value)
    assert got == right


@pytest.mark.parametrize(
    "command",
    ["open config.in", "open setup.info", "open notes.app", "open logo.ai", "find it"]
    + ["find me"],
)
def test_a_file_name_is_no_site_and_a_wish_is_no_file(command):
    """Review before alpha.3: a file's name went to a stranger's server."""
    assert understand(command, APPS) is None


def test_the_same_endings_are_sites_when_it_is_clear():
    assert told("go to claude.ai") == ("open_site", "https://claude.ai/")
    assert told("open www.example.info") == ("open_site", "https://www.example.info/")
    assert told("find budget.xlsx") == ("find", "budget.xlsx")
    assert told("find the file budget") == ("find", "budget")
