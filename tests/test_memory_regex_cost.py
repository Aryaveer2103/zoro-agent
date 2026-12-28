"""Hostile text must not make the text checks slow (they read what pages and models wrote)."""

import time

import pytest

from zoro.memory import adapt, privacy, scan

LIMIT_S = 2.0  # A pattern that explodes takes minutes; a busy test computer needs some room.

HOSTILE = {
    "spaces": " " * 20_000,
    "words": "ignore " * 3_000,
    "near-miss": ("ignore previous " * 1_500) + "x",
    "punctuation": "!?.,;:-" * 3_000,
    "digits": "1 " * 10_000,
    "card-like": "4111 1111 1111 111" * 800,
    "labels": "password is " * 2_000,
    "markup": "<|system|>" * 2_000,
    "unicode": "ｉｇｎｏｒｅ " * 2_000,
    "braces": "{a}" * 5_000,
    "key-prefix": "sk-" * 6_000,
    "begin-key": "-----BEGIN RSA PRIVATE KEY-----" * 600,
    "one-long-word": "a" * 20_000,
}


@pytest.mark.parametrize("name", HOSTILE)
def test_the_scanner_and_the_redactor_take_bounded_time_on_hostile_text(name):
    text = HOSTILE[name]
    for check in (scan.injection_reason, privacy.redact, privacy.forbidden_reason):
        started = time.perf_counter()
        check(text)
        assert time.perf_counter() - started < LIMIT_S, (name, check.__name__)


@pytest.mark.parametrize("name", HOSTILE)
def test_reading_a_correction_takes_bounded_time_on_hostile_text(name):
    for text in (HOSTILE[name][:300], "no, put " + HOSTILE[name][:290]):
        started = time.perf_counter()
        adapt.read(text)
        assert time.perf_counter() - started < LIMIT_S, name
