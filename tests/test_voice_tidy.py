"""D229: what a person meant, from what the speech model wrote. In doubt the words stay."""

import pytest

from zoro.voice.tidy import goes_on, nothing_said, only_noise, tidy


@pytest.mark.parametrize(
    "heard, meant",
    [
        # Thinking aloud.
        ("Um, open the, uh, the API settings.", "Open the API settings."),
        ("Um, open the uh, the API settings.", "Open the API settings."),
        ("Uh, can you, can you name it, um, invoice May?", "Can you name it invoice May?"),
        ("So, um, search for, uh, flights to Delhi.", "Search for flights to Delhi."),
        ("So um search for a flight to Delhi", "Search for a flight to Delhi"),
        ("Make it bigger, and, um, use bold text.", "Make it bigger, and use bold text."),
        ("Close the second window, um.", "Close the second window."),
        ("Hmm. Close it.", "Close it."),
        ("I I want the the second one.", "I want the second one."),
        ("Um...", ""),
        # Letters and short forms.
        ("Explain the A T P cycle.", "Explain the ATP cycle."),
        ("Set the time zone to E.D.T.", "Set the time zone to EDT."),
        ("Is that D-N-S or dHCP?", "Is that DNS or DHCP?"),
        ("Ask the A I about my I D card.", "Ask the AI about my ID card."),
        ("The file is called a tp.pdf.", "The file is called ATP.pdf."),
        ("Save it as A T P dot pdf.", "Save it as ATP.pdf."),
        ("Go to github.com/open eye.", "Go to github.com/openai."),
        (
            "Schedule the call for 3 p.m. EDT on Friday.",
            "Schedule the call for 3 PM EDT on Friday.",
        ),
        ("Is it at 9am or 10:30 pm?", "Is it at 9 AM or 10:30 PM?"),
        ("The scan is at 10 a.m.", "The scan is at 10 AM."),
        ("Go to github dot com slash openai.", "Go to github.com/openai."),
        ("Go to github.com slash zoro slash docs", "Go to github.com/zoro/docs"),
    ],
)
def test_what_was_meant(heard, meant):
    assert tidy(heard) == meant


@pytest.mark.parametrize(
    "text",
    [
        "That is very, very good.",
        "No, no, take the other one.",
        "New York, New York is a song.",
        "I had had enough.",
        "Take him to the ER.",
        "Buy an iPhone and an eBay voucher with iOS 26.",
        "Which vitamin C I need depends on my age.",
        "Plan B is better.",
        "Open a PR for the TV app.",
        "Put a dot on the map and a slash in the text.",
        "I am at home.",
        "npm install",
        "github.com/openai is open.",
        "Umbrella and erase stay whole words.",
        "Give me 5 amp fuses.",
        "",
    ],
)
def test_everything_else_stays_as_it_is(text):
    assert tidy(text) == text


@pytest.mark.parametrize(
    "text", ["", "you", "Oh.", "Oh, oh, oh.", "Yeah.", "Thank you.", "...", "Ha ha", "Haha.", "P"]
)
def test_a_sound_is_not_a_request(text):
    assert nothing_said(text)


@pytest.mark.parametrize(
    "text", ["Stop.", "Yes, send it.", "Open it.", "Oh no, undo that.", "B", "Hat."]
)
def test_a_short_request_is_one(text):
    assert not nothing_said(text)


def test_a_sentence_that_goes_on():
    assert goes_on("Open the budget file and") and goes_on("Send a mail to Anna saying that")
    assert goes_on("") and goes_on("Find a hotel for the")
    assert not goes_on("Open the budget file.") and not goes_on("Mute the TV")


def test_a_missed_sentence_is_never_thrown_away():
    said = "You would have seen that we just increased our dividends."
    assert not only_noise(said, lambda: 0.0) and not only_noise("Open notes.", lambda: 0.4)
    assert (
        only_noise("Oh, oh.", lambda: 0.0)
        and only_noise("Thank you.", lambda: 1.0)
        and only_noise("", lambda: 0.0)
    )


@pytest.mark.parametrize(
    ("said", "meant"),
    [
        ("Can you can you rename this file?", "Can you rename this file?"),
        ("Close the hum, the second window please.", "Close the second window please."),
        ("Ah can you rename this file?", "Can you rename this file?"),
        ("Play the hum of the engine.", "Play the hum of the engine."),
    ],
)
def test_a_second_start_is_one_start(said, meant):
    assert tidy(said) == meant
