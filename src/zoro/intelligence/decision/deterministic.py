from collections.abc import Callable
from time import perf_counter

from zoro.contracts import Usage
from zoro.intelligence.decision.base import (
    ChoiceRequest,
    DecisionRequest,
    Judgment,
    Rating,
    ScoreRequest,
    Selection,
)


class DeterministicDecisionProvider:
    """Explicit task-specific rules; never pretends to understand arbitrary questions."""

    def __init__(
        self,
        *,
        judge_rule: Callable[[DecisionRequest], bool] | None = None,
        choose_rule: Callable[[ChoiceRequest], str] | None = None,
        score_rule: Callable[[ScoreRequest], float] | None = None,
    ):
        self.judge_rule, self.choose_rule, self.score_rule = judge_rule, choose_rule, score_rule

    @staticmethod
    def _usage(start: float) -> Usage:
        return Usage(
            provider="deterministic",
            model_calls=0,
            input_tokens=0,
            output_tokens=0,
            cost_usd=0,
            latency_ms=(perf_counter() - start) * 1000,
        )

    async def judge(self, request: DecisionRequest) -> Judgment:
        if self.judge_rule is None:
            raise NotImplementedError("No deterministic judgment rule configured")
        start = perf_counter()
        value = self.judge_rule(request)
        return Judgment(probability=float(value), usage=self._usage(start))

    async def choose(self, request: ChoiceRequest) -> Selection:
        if self.choose_rule is None:
            raise NotImplementedError("No deterministic selection rule configured")
        start = perf_counter()
        value = self.choose_rule(request)
        return Selection(value=value, usage=self._usage(start)).validate_for(request)

    async def score(self, request: ScoreRequest) -> Rating:
        if self.score_rule is None:
            raise NotImplementedError("No deterministic scoring rule configured")
        start = perf_counter()
        value = self.score_rule(request)
        return Rating(value=value, usage=self._usage(start)).validate_for(request)
