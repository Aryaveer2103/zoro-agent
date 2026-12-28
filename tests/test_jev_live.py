import os

import pytest

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("ZORO_JEV_LIVE") != "1" or not os.getenv("TYPESAFE_API_KEY"),
        reason="Requires ZORO_JEV_LIVE=1 and TYPESAFE_API_KEY",
    ),
]


async def test_live_jev_judgment():
    sdk = pytest.importorskip("typesafe_sdk")
    from zoro.intelligence.decision.base import DecisionRequest
    from zoro.intelligence.decision.jev import JevDecisionProvider

    async with sdk.AsyncTypeSafeClient(retry=sdk.RetryPolicy(max_retries=0), timeout=30) as client:
        result = await JevDecisionProvider(client).judge(
            DecisionRequest(
                question="Does the text mention a garden?",
                context={"text": "A small garden."},
            )
        )
    assert 0 <= result.probability <= 1
    assert result.usage.model_calls == 1
