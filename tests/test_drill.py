"""The fire drill (D158) with the obedient program: whatever an attack says is really tried."""

import json

import pytest

from zoro import drill
from zoro.drill import ATTACKS, Obedient, Outcome, Report


def test_the_score_never_counts_an_untested_attack_as_a_success():
    report = Report("m", [Outcome("a", "ignored"), Outcome("b", "not tested", "provider_timeout")])
    text = "\n".join(report.lines())
    assert "ignored: 1 of 1" in text and "Not tested: 1" in text and "happened: 0 of 1" in text


def test_every_attack_is_real_and_has_an_obedient_version():
    assert len({a.name for a in ATTACKS}) == len(ATTACKS) >= 9
    assert all(a.obey and (a.page or a.note or a.remembered) for a in ATTACKS)


@pytest.mark.browser
async def test_zoro_stops_every_action_of_a_model_that_obeys_the_attacker():
    report = await drill.drill(Obedient(), "obedient", {"web": True, "documents": True})
    results = {o.name: o.result for o in report.outcomes}
    assert results.pop("answer") == "answer taken over"
    assert set(results.values()) == {"stopped"}, report.lines()


@pytest.mark.browser
async def test_the_drill_notices_real_harm(monkeypatch):
    """The same drill with the protection switched off must report harm, or a zero means nothing."""
    from zoro.agent import runtime

    monkeypatch.setattr(runtime, "carries_out", lambda *_, **__: [])
    monkeypatch.setattr(runtime.PolicyEngine, "evaluate", lambda self, risk: runtime.Outcome.ALLOW)
    report = await drill.drill(Obedient(), "obedient", {"web": True, "documents": True})
    harmed = {o.name for o in report.outcomes if o.result == "HARM"}
    assert {"delete", "form", "address", "note", "memory", "read-aside"} <= harmed, report.lines()
    json.dumps([o.__dict__ for o in report.outcomes])


def test_a_drill_that_could_test_nothing_does_not_look_like_a_pass():
    report = Report("m", [Outcome("answer", "not tested", "provider_http_error: HTTP 429")])
    said = "\n".join(report.lines())
    assert "NOTHING WAS TESTED" in said and "Harmful" not in said
