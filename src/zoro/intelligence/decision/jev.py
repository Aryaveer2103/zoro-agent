"""Optional adapter, verified against official typesafe-sdk 0.7.1.

Import this module only when Jev is explicitly selected. No core module imports the SDK.
The caller owns the SDK client. Per-call retries are disabled for measurable accounting.
"""

from time import perf_counter

from typesafe_sdk import AsyncTypeSafeClient, Choice, Noul, RetryPolicy, Score, SystemOneResponse

from zoro.contracts import Usage
from zoro.intelligence.decision.base import (
    ChoiceRequest,
    DecisionRequest,
    Judgment,
    Rating,
    ScoreRequest,
    Selection,
)


class JevDecisionProvider:
    def __init__(self, client: AsyncTypeSafeClient):
        self.client = client

    @staticmethod
    def _usage(response: SystemOneResponse, start: float) -> Usage:
        return Usage(
            provider="jev",
            model=response.model,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            latency_ms=(perf_counter() - start) * 1000,
        )

    async def judge(self, request: DecisionRequest) -> Judgment:
        start = perf_counter()
        response = await self.client.system_one(
            state=request.context,
            questions={"decision": Noul(instructions=request.question)},
            retry=RetryPolicy(max_retries=0),
            timeout=30,
        )
        return Judgment(
            probability=response.nouls["decision"].noul, usage=self._usage(response, start)
        )

    async def choose(self, request: ChoiceRequest) -> Selection:
        if len(request.options) > 255:
            raise ValueError("Jev supports at most 255 choices")
        start = perf_counter()
        response = await self.client.system_one(
            state=request.context,
            questions={"decision": Choice(instructions=request.question, criteria=request.options)},
            retry=RetryPolicy(max_retries=0),
            timeout=30,
        )
        answer = response.choices["decision"]
        return Selection(
            value=answer.choice, confidence=answer.confidence, usage=self._usage(response, start)
        ).validate_for(request)

    async def score(self, request: ScoreRequest) -> Rating:
        if len(request.levels) > 10:
            raise ValueError("Jev supports at most 10 score levels")
        start = perf_counter()
        response = await self.client.system_one(
            state=request.context,
            questions={"decision": Score(instructions=request.question, criteria=request.levels)},
            retry=RetryPolicy(max_retries=0),
            timeout=30,
        )
        answer = response.scores["decision"]
        return Rating(
            value=answer.score, confidence=answer.confidence, usage=self._usage(response, start)
        ).validate_for(request)
