"""Phase 6.1: what the store may never keep (rule 21) and how a run is summarised safely."""

import pytest
from memory_fixtures import Step, make_state, view

from zoro.memory import privacy
from zoro.memory.errors import MemoryRefused
from zoro.memory.trace import trace

LUHN_CARD = "4111 1111 1111 1111"


@pytest.mark.parametrize(
    "text, secret",
    [
        ("my password is hunter2xyz please", "hunter2xyz"),
        ("password: s3cretValue!", "s3cretValue!"),
        ("passcode = 998877", "998877"),
        ("mera password hai abc12345", "abc12345"),
        ("api key is sk-abcdefghijklmnopqrstuvwxyz0123", "sk-abcdefghijklmnopqrstuvwxyz0123"),
        ("use gsk_AbCdEfGhIjKlMnOpQrStUv for groq", "gsk_AbCdEfGhIjKlMnOpQrStUv"),
        ("key AIzaSyA1234567890abcdefghijklmnop", "AIzaSyA1234567890abcdefghijklmnop"),
        ("Authorization: Bearer abcdefghijklmnop12345678", "abcdefghijklmnop12345678"),
        ("token eyJhbGciOiJI.eyJzdWIiOiIx.SflKxwRJSMeKKF2QT4", "eyJhbGciOiJI.eyJzdWIiOiIx"),
        ("your OTP is 482913 do not share", "482913"),
        ("verification code 123456", "123456"),
        ("one-time code: 7788", "7788"),
        (f"card {LUHN_CARD} exp 11/29", "4111 1111 1111 1111"),
        ("pay with 4111-1111-1111-1111", "4111-1111-1111-1111"),
        ("cvv 123", "123"),
        ("-----BEGIN RSA PRIVATE KEY-----\nMIIabc\n-----END RSA PRIVATE KEY-----", "MIIabc"),
    ],
)
def test_secrets_are_redacted_and_counted(text, secret):
    cleaned, count = privacy.redact(text)
    assert secret not in cleaned
    assert privacy.REDACTED in cleaned and count >= 1


@pytest.mark.parametrize(
    "text",
    [
        "Move the invoices to the Finance folder",
        "order 12345678 shipped on 2026-10-14",
        "call me at 98765 43210 tomorrow",  # not a card: fails the Luhn check
        "the password field is on the login page",  # no value follows
        "version 3.12.8 build 4410",
        "https://example.com/catalog?page=2",
    ],
)
def test_ordinary_text_is_left_alone(text):
    assert privacy.redact(text) == (text, 0)


def test_a_redacted_value_is_never_partly_kept():
    cleaned, _ = privacy.redact("password is hunter2xyz and OTP is 482913")
    assert "hunter" not in cleaned and "4829" not in cleaned


@pytest.mark.parametrize(
    "text, kind",
    [
        ("my password is hunter2xyz", "password"),
        ("OTP is 482913", "one-time code"),
        (f"card {LUHN_CARD}", "card number"),
        ("key sk-abcdefghijklmnopqrstuvwxyz0123", "key"),
    ],
)
def test_memory_text_with_a_secret_is_refused_not_cleaned(text, kind):
    reason = privacy.forbidden_reason(text)
    assert reason is not None and kind in reason
    assert privacy.forbidden_reason("I prefer invoices in Finance") is None
    with pytest.raises(MemoryRefused):
        privacy.require_storable(text)


def test_urls_keep_origin_and_path_only():
    assert privacy.safe_url("https://u:p@shop.example.com:8443/a/b?token=abc#frag") == (
        "https://shop.example.com:8443/a/b"
    )
    assert privacy.safe_url("not a url") == ""
    assert len(privacy.safe_url("https://example.com/" + "x" * 900)) <= 300


def test_arguments_never_include_typed_text_file_content_or_replacements():
    secret = "hunter2xyz"
    typed = privacy.safe_arguments(
        "browser.type", {"element_id": "e1", "text": secret}, "textbox “Password”"
    )
    assert secret not in typed and '"chars": 10' in typed
    created = privacy.safe_arguments(
        "workspace.create", {"path": "a.txt", "content": "TOPSECRET body"}, None
    )
    assert "TOPSECRET" not in created and "a.txt" in created and '"bytes": 14' in created
    edited = privacy.safe_arguments(
        "workspace.edit",
        {"path": "a.txt", "replacements": [{"old": "TOPSECRET", "new": "x"}]},
        None,
    )
    assert "TOPSECRET" not in edited and '"replacements": 1' in edited
    unknown = privacy.safe_arguments("future.tool", {"password": secret, "name": "x"}, None)
    assert secret not in unknown and "password" in unknown  # names only, never values


def test_results_keep_identity_not_page_or_file_text():
    page = view("https://shop.example.com/cart?session=abc", ("e1", "button", "Pay"), title="Cart")
    summary = privacy.safe_result("browser.navigate", page, None)
    assert "page text that must not be stored" not in summary
    assert "session=abc" not in summary and "shop.example.com/cart" in summary
    read = privacy.safe_result(
        "workspace.read",
        {"path": "notes.txt", "text": "TOPSECRET", "size_bytes": 9, "version": "v"},
        None,
    )
    assert "TOPSECRET" not in read and "notes.txt" in read
    assert '"error": "approval_denied"' in privacy.safe_result(
        "browser.click", None, "approval_denied"
    )
    assert privacy.safe_result("browser.click", None, "Bad Code; DROP") == '{"error": "error"}'


def test_the_trace_names_each_target_from_what_was_visible_before_the_call():
    first = view("https://a.example.com/start", ("e1", "button", "Next"))
    second = view("https://a.example.com/next", ("e1", "button", "Send"))
    state = make_state(
        "go",
        [
            Step("browser.navigate", {"url": "https://a.example.com/start"}, data=first),
            Step("browser.click", {"element_id": "e1"}, data=second),
            Step("browser.click", {"element_id": "e1"}, data=second),
        ],
    )
    steps = trace(state)
    assert [s.target.name if s.target else None for s in steps] == [None, "Next", "Send"]
    assert [s.page_url for s in steps] == [
        None,
        "https://a.example.com/start",
        "https://a.example.com/next",
    ]
