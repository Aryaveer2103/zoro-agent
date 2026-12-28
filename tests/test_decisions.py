import pytest
from pydantic import ValidationError
from test_runtime import ScriptedModel

from zoro.intelligence.decision.base import (
    ChoiceRequest,
    DecisionProvider,
    DecisionRequest,
    ScoreRequest,
)
from zoro.intelligence.decision.deterministic import DeterministicDecisionProvider
from zoro.intelligence.decision.evaluate import evaluate
from zoro.intelligence.decision.llm import LLMDecisionProvider


def test_choice_requires_distinct_meaningful_options():
    with pytest.raises(ValidationError):
        ChoiceRequest(question="choose", context={}, options={})
    with pytest.raises(ValidationError):
        ScoreRequest(question="score", context={}, levels=["same", "same"])


async def test_decision_protocol_with_deterministic_rules():
    provider: DecisionProvider = DeterministicDecisionProvider(
        judge_rule=lambda request: True,
        choose_rule=lambda request: "a",
        score_rule=lambda request: 1.0,
    )
    judged = await provider.judge(DecisionRequest(question="test", context={}))
    assert judged.probability == 1
    assert judged.usage.model_calls == 0
    assert judged.usage.cost_usd == 0
    assert (
        await provider.choose(
            ChoiceRequest(
                question="test",
                context={},
                options={"a": "A", "b": "B"},
            )
        )
    ).value == "a"
    assert (
        await provider.score(
            ScoreRequest(
                question="test",
                context={},
                levels=["low", "high"],
            )
        )
    ).value == 1


async def test_llm_choice_cannot_invent_option():
    provider = LLMDecisionProvider(ScriptedModel({"value": "invented"}))
    with pytest.raises(ValueError):
        await provider.choose(ChoiceRequest(question="pick", context={}, options={"a": "A"}))


async def test_llm_judge_and_score():
    provider = LLMDecisionProvider(ScriptedModel({"probability": 0.7}, {"value": 0.5}))
    result = await provider.judge(DecisionRequest(question="true?", context={}))
    assert result.probability == 0.7
    assert result.confidence is None
    assert (
        await provider.score(
            ScoreRequest(
                question="rate",
                context={},
                levels=["low", "high"],
            )
        )
    ).value == 0.5


async def test_harness_reports_accuracy_and_brier_score():
    provider = DeterministicDecisionProvider(judge_rule=lambda req: bool(req.context["expected"]))
    rows = await evaluate(
        provider,
        [
            (DecisionRequest(question="yes?", context={"expected": True}), True),
            (DecisionRequest(question="yes?", context={"expected": False}), False),
        ],
    )
    assert all(row.correct for row in rows)
    assert all(row.brier_score == 0 for row in rows)
    assert all(row.usage.model_calls == 0 for row in rows)
