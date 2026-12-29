"""D185: the list of jobs beside the window's task, in real Chromium (marker: browser)."""

import pytest
from test_shell_ui_browser import CARD, browser, page  # noqa: F401
from ui_harness import base_view, calls, set_view

pytestmark = pytest.mark.browser


def job(n, status, **more):
    row = {"id": str(n) * 32, "goal": f"job <b>{n}</b>", "status": status, "line": "Working"}
    row |= {"folder": None, "fuel": {"used": 12345}, "answer": "", "checked": False}
    return row | {"receipt": None} | more


def jobs(*rows, folder=None):
    return {"list": list(rows), "folder": folder, "most": 3}


def test_a_second_command_becomes_a_job_beside_the_first(page):  # noqa: F811
    set_view(page, base_view(running=True, jobs=jobs()))
    assert "beside this one" in page.get_attribute("#command", "placeholder")
    page.fill("#command", "sort my notes")
    page.press("#command", "Enter")
    assert ["job", "start", "sort my notes"] in calls(page)
    assert not [c for c in calls(page) if c[0] == "submit"]
    assert page.input_value("#command") == ""


def test_a_full_house_keeps_the_text_and_says_why(page):  # noqa: F811
    set_view(page, base_view(running=True, jobs=jobs(job(1, "running"), job(2, "waiting"))))
    assert page.is_hidden("#send") and page.is_visible("#cancel")
    page.fill("#command", "one more")
    page.press("#command", "Enter")
    assert page.input_value("#command") == "one more"
    assert not [c for c in calls(page) if c[0] == "job"]


def test_each_job_can_be_stopped_and_put_away_and_text_stays_text(page):  # noqa: F811
    receipt = {"task_id": "2" * 32, "can_rewind": ["a.txt"]}
    done = job(2, "completed", answer="**Yes**", receipt=receipt)
    set_view(page, base_view(running=True, jobs=jobs(job(1, "running", folder="notes"), done)))
    assert (
        "job <b>1</b>" in page.inner_text("#jobs")
        and page.locator("#jobs .job-goal b").count() == 0
    )
    assert "folder notes" in page.inner_text("#jobs") and "12,345 tokens" in page.inner_text(
        "#jobs"
    )
    page.click("text=Show answer")
    assert page.inner_text(".job-answer strong") == "Yes"
    page.get_by_label("Stop Job 1").click()
    page.get_by_label("Take back the changes of Job 2").click()
    page.get_by_label("Put away Job 2").click()
    page.get_by_label("Choose a folder for the next job").click()
    page.get_by_label("Stop all jobs").click()
    assert [c for c in calls(page) if c[0] in ("job", "rewind")] == [
        ["job", "stop", "1" * 32],
        ["rewind", "2" * 32],
        ["job", "dismiss", "2" * 32],
        ["job", "folder", True],
        ["job", "stop_all"],
    ]


def test_the_card_names_the_job_and_who_waits_after_it(page):  # noqa: F811
    card = {**CARD, "job": "sort <i>my</i> notes", "waiting": ["other"]}
    view = base_view(running=True, approval=card, jobs=jobs(job(1, "waiting")))
    set_view(page, view)
    assert (
        page.inner_text("#card-job")
        == "For the job: sort <i>my</i> notes · 1 more question after this"
    )
    set_view(page, {**view, "approval": {**card, "waiting": []}})
    assert page.inner_text("#card-job") == "For the job: sort <i>my</i> notes"
    set_view(page, {**view, "approval": CARD | {"call_id": "b" * 32}})
    assert page.is_hidden("#card-job")


def test_without_jobs_nothing_is_shown(page):  # noqa: F811
    set_view(page, base_view(jobs=jobs()))
    assert page.is_hidden("#jobs")
