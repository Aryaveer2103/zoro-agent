"""Phase 7.4: suggestions are sentences and a goal the person may type. They never act (D102)."""

import dataclasses
from datetime import UTC, datetime, timedelta

from zoro.autonomy import suggest as suggest_module
from zoro.autonomy.observe import Observer, ObserveScope, Seen
from zoro.autonomy.suggest import Suggester

T0 = datetime(2026, 10, 15, 9, 0, tzinfo=UTC)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


def file_event(clock, name="a.txt", folder="Pramaan"):
    return Seen("file", folder, name, clock.now)


def app_event(clock, app="excel.exe"):
    return Seen("app", "", app, clock.now)


def test_off_by_default_nothing_is_computed_or_kept():
    clock = Clock()
    suggester = Suggester(enabled=lambda: False, now=clock)
    for _ in range(20):
        assert suggester.feed(file_event(clock)) is None
    assert suggester.live() == [] and not suggester.has_state()


def test_many_new_files_in_a_short_time_make_one_suggestion():
    clock = Clock()
    suggester = Suggester(enabled=lambda: True, now=clock)
    made = []
    for number in range(suggest_module.FILES_NEEDED):
        clock.now += timedelta(seconds=30)
        made.append(suggester.feed(file_event(clock, f"f{number}.pdf")))
    assert made[:-1] == [None] * (suggest_module.FILES_NEEDED - 1)
    suggestion = made[-1]
    assert suggestion is not None and suggestion.kind == "suggest_files"
    assert suggestion.slots == {"count": suggest_module.FILES_NEEDED, "folder": "Pramaan"}
    assert "Pramaan" in suggestion.goal and "f0.pdf" not in suggestion.goal  # no file names
    assert suggester.live() == [suggestion]


def test_files_spread_over_a_long_time_do_not_add_up():
    clock = Clock()
    suggester = Suggester(enabled=lambda: True, now=clock)
    for number in range(10):
        clock.now += timedelta(minutes=11)
        assert suggester.feed(file_event(clock, f"f{number}")) is None


def test_the_same_folder_is_not_suggested_again_within_the_cooldown_or_after_dismissal():
    clock = Clock()
    suggester = Suggester(enabled=lambda: True, now=clock)

    def burst():
        out = None
        for number in range(suggest_module.FILES_NEEDED):
            clock.now += timedelta(seconds=10)
            out = suggester.feed(file_event(clock, f"f{number}"))
        return out

    first = burst()
    assert first is not None and burst() is None  # cooling down
    clock.now += suggest_module.COOLDOWN + timedelta(minutes=1)
    second = burst()
    assert second is not None
    suggester.dismiss(second.id)
    clock.now += suggest_module.COOLDOWN + timedelta(minutes=1)
    assert burst() is None  # dismissed for this session
    assert second.id not in [s.id for s in suggester.live()]


def test_an_app_that_keeps_coming_to_the_front_makes_a_suggestion():
    clock = Clock()
    suggester = Suggester(enabled=lambda: True, now=clock)
    out = None
    for _ in range(suggest_module.APP_NEEDED):
        clock.now += timedelta(minutes=2)
        out = suggester.feed(app_event(clock))
    assert out is not None and out.kind == "suggest_app" and out.slots == {"app": "excel.exe"}
    assert out.goal == "Help me with what I am doing in excel.exe"


def test_a_suggestion_has_no_field_that_could_act():
    names = {f.name for f in dataclasses.fields(suggest_module.Suggestion)}
    assert names == {"id", "kind", "slots", "goal", "key", "created"}
    assert not any(w in n for n in names for w in ("tool", "call", "args", "approve", "action"))


def test_live_suggestions_are_bounded_and_can_be_cleared():
    clock = Clock()
    suggester = Suggester(enabled=lambda: True, now=clock)
    for folder_number in range(suggest_module.MAX_LIVE + 3):
        for number in range(suggest_module.FILES_NEEDED):
            clock.now += timedelta(seconds=5)
            suggester.feed(file_event(clock, f"f{number}", folder=f"Folder{folder_number}"))
    assert len(suggester.live()) == suggest_module.MAX_LIVE
    assert suggester.clear() == suggest_module.MAX_LIVE and suggester.live() == []


def test_a_folder_label_that_is_odd_is_cleaned_before_it_reaches_a_goal():
    clock = Clock()
    suggester = Suggester(enabled=lambda: True, now=clock)
    out = None
    for number in range(suggest_module.FILES_NEEDED):
        clock.now += timedelta(seconds=5)
        out = suggester.feed(file_event(clock, f"f{number}", folder="Bad\u202e\nname\x00"))
    assert out is not None and "\u202e" not in out.goal and "\n" not in out.goal
    assert "\x00" not in out.slots["folder"]


def test_it_can_listen_to_an_observer():
    clock = Clock()
    observer = Observer(now=clock)
    suggester = Suggester(enabled=lambda: True, now=clock)
    observer.listeners.append(suggester.feed)
    observer.start(ObserveScope(folders=["C:\\Work\\Pramaan"], apps=[]))
    for number in range(suggest_module.FILES_NEEDED):
        clock.now += timedelta(seconds=5)
        observer.accept("file", "C:\\Work\\Pramaan", f"f{number}.txt")
    assert len(suggester.live()) == 1
    observer.accept("file", "C:\\Elsewhere", "x.txt")
    for number in range(suggest_module.FILES_NEEDED * 2):
        observer.accept("file", "C:\\Elsewhere", f"y{number}.txt")
    assert len(suggester.live()) == 1  # out-of-scope events never reach it
