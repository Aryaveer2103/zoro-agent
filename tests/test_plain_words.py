"""What an answer sounds like and how the desktop pet shows it: without its Markdown."""

import pytest

from zoro.shell.events import plain


@pytest.mark.parametrize(
    ("written", "said"),
    [
        ("Here: - **`Birthday.md`:** we are *12* guests", "Here: Birthday.md: we are 12 guests"),
        ("# Done\n\n- one\n- two", "Done one two"),
        ("Read. ## Next step", "Read. Next step"),
        ("See [the page](https://a.example/b).", "See the page."),
        ("> quoted\n1. first", "quoted 1. first"),
        ("Half a **mark", "Half a mark"),
        # These are words, not marks.
        ("5 * 3 is 15, 7 - 2 is 5", "5 * 3 is 15, 7 - 2 is 5"),
        ("my_long_name.py and __init__.py", "my_long_name.py and __init__.py"),
        ("C# and #42 stay", "C# and #42 stay"),
        ("a > b", "a > b"),
    ],
)
def test_marks_go_and_words_stay(written, said):
    assert plain(written) == said
