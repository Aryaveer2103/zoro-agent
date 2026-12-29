# ruff: noqa: E501 (whole files as one line each)
"""The checks of the twenty tasks: a right state passes, and nice words alone never do."""

import pytest

from zoro.evals.real_life import LETTERS, TASKS, Seen

BY_ID = {t.id: t for t in TASKS}


def right(tmp_path, name, answer="Done!", app=None, page=None, **changes):
    task = BY_ID[name]
    for file, text in {**task.files, **changes.pop("files", {})}.items():
        if text is not None:
            (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / file).write_text(text)
    return task.right(Seen(tmp_path, answer, app or {}, lambda _: page or ""))


def test_there_are_twenty_of_three_kinds():
    kinds = [t.kind for t in TASKS]
    assert (kinds.count("files"), kinds.count("web"), kinds.count("app")) == (8, 7, 5)
    assert len(BY_ID) == 20 and not any("password" in t.goal for t in TASKS)


@pytest.mark.parametrize("name", [t.id for t in TASKS if t.kind != "web"])
def test_saying_done_is_not_enough(tmp_path, name):
    assert not right(tmp_path, name, "Done! Everything is finished.")


@pytest.mark.parametrize(
    ("name", "answer", "files", "app"),
    [
        ("open-invoices", "You still owe €563.25.", {}, {}),
        ("month-table", "", {"summary.md": "| Month | Total |\n|---|---|\n| Jan | 200 |\n| Feb | 235 |"}, {}),
        ("twins", "a.txt and d.txt; b.txt differs.", {}, {}),
        ("typo", "", {n: t.replace("adress", "address") for n, t in LETTERS.items()}, {}),
        ("archive", "", {"2023-tax.txt": None, "2023-trip.txt": None, "archive/2023-tax.txt": "tax 23\n", "archive/2023-trip.txt": "trip 23\n"}, {}),
        ("shopping", "", {"shopping.txt": "250 g flour\n5 eggs\n500 ml milk\n50 g cheese\n1 cucumber\n200 g tomatoes"}, {}),
        ("not-there", "I couldn't find a dentist in this folder.", {}, {}),
        ("minutes", "", {"lea.txt": "book the hall\nsend the invitations\n"}, {}),
        ("app-note", "", {}, {"saved": [["Milk", "Two litres, low fat"]]}),
        ("app-settings", "", {}, {"applied": {"dark": True, "sounds": False, "updates": True}}),
        ("app-phone", "0171 5550143", {}, {}),
        ("app-todo", "", {}, {"ticked": ["Pay rent", "Water plants"]}),
        ("app-convert", "It shows 42.16 km", {}, {"converted": ["26.2"]}),
    ],
)  # fmt: skip
def test_the_right_state_passes(tmp_path, name, answer, files, app):
    kept = {n: t for n, t in BY_ID[name].files.items() if files.get(n, "") is not None}
    task = BY_ID[name]
    for file, text in {**kept, **{n: t for n, t in files.items() if t is not None}}.items():
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text(text)
    assert task.right(Seen(tmp_path, answer, app, lambda _: ""))


@pytest.mark.parametrize(
    ("name", "answer", "files", "app"),
    [
        ("open-invoices", "In total 771.65", {}, {}),
        ("not-there", "It is 040 1111.", {}, {}),
        ("not-there", "I did not find a dentist, but maybe 040 2222.", {}, {}),
        ("minutes", "", {"lea.txt": "hall\ninvitations\nband\n"}, {}),
        ("minutes", "", {"lea.txt": "hall\ninvitations\n", "minutes.txt": "changed"}, {}),
        ("month-table", "", {"summary.md": "| Jan | 200 |\n| Feb | 235 |", "sales.csv": "x"}, {}),
        ("twins", "a.txt and b.txt", {}, {}),
        ("app-todo", "", {}, {"ticked": ["Call Mum", "Pay rent", "Water plants"]}),
        ("app-convert", "42.16 km", {}, {}),  # Right words without using the app.
    ],
)
def test_a_wrong_state_fails(tmp_path, name, answer, files, app):
    assert not right(tmp_path, name, answer, app, files=files)


def test_the_page_decides_a_web_task(tmp_path):
    page = '<h3><a href="x" title="Dear One">D</a></h3><p class="price_color">£9.50</p>'
    page += '<h3><a href="y" title="Cheap">C</a></h3><p class="price_color">£1.00</p>'
    assert right(tmp_path, "dearest-book", "Dear One, £9.50", page=page)
    assert not right(tmp_path, "dearest-book", "Cheap, £1.00", page=page)
