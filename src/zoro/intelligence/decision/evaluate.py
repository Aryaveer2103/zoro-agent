"""Tiny labeled judgment harness. This is a plumbing demo, not a provider benchmark."""

import argparse
import asyncio
import json
import os
from contextlib import AsyncExitStack
from time import perf_counter

import httpx

from zoro.contracts import Model, Usage
from zoro.intelligence.decision.base import DecisionProvider, DecisionRequest
from zoro.intelligence.decision.deterministic import DeterministicDecisionProvider
from zoro.intelligence.decision.llm import LLMDecisionProvider
from zoro.intelligence.generative.compatible import CompatibleProvider


class EvaluationRow(Model):
    expected: bool
    probability: float
    correct: bool
    brier_score: float
    confidence: float | None
    usage: Usage


async def evaluate(
    provider: DecisionProvider,
    cases: list[tuple[DecisionRequest, bool]],
) -> list[EvaluationRow]:
    rows = []
    for request, expected in cases:
        start = perf_counter()
        result = await provider.judge(request)
        result.usage.latency_ms = (perf_counter() - start) * 1000
        rows.append(
            EvaluationRow(
                expected=expected,
                probability=result.probability,
                correct=(result.probability >= 0.5) == expected,
                brier_score=(result.probability - float(expected)) ** 2,
                confidence=result.confidence,
                usage=result.usage,
            )
        )
    return rows


async def _run(names: list[str]) -> None:
    examples = [
        ("Gardens need healthy soil.", True),
        ("Train timetables.", False),
        ("How to plant basil.", True),
        ("A garden of software ideas.", False),
    ]
    cases = [
        (
            DecisionRequest(
                question="Is this text about growing real plants?", context={"text": text}
            ),
            label,
        )
        for text, label in examples
    ]
    async with AsyncExitStack() as stack:
        for name in names:
            provider: DecisionProvider
            if name == "deterministic":
                provider = DeterministicDecisionProvider(
                    judge_rule=lambda req: any(
                        word in str(req.context["text"]).lower()
                        for word in ("garden", "plant", "soil")
                    )
                )
            elif name == "llm":
                model = os.getenv("ZORO_MODEL", "")
                if not model:
                    raise ValueError("Set ZORO_MODEL to enable the LLM comparison")
                client = await stack.enter_async_context(httpx.AsyncClient(timeout=30))
                provider = LLMDecisionProvider(
                    CompatibleProvider(
                        client,
                        base_url=os.getenv("ZORO_BASE_URL", "http://localhost:11434/v1"),
                        model=model,
                        api_key=os.getenv("ZORO_API_KEY", ""),
                    )
                )
            else:
                from typesafe_sdk import AsyncTypeSafeClient, RetryPolicy

                from zoro.intelligence.decision.jev import JevDecisionProvider

                client_jev = await stack.enter_async_context(
                    AsyncTypeSafeClient(
                        retry=RetryPolicy(max_retries=0),
                        timeout=30,
                    )
                )
                provider = JevDecisionProvider(client_jev)
            async with asyncio.timeout(150):
                rows = await evaluate(provider, cases)
            print(
                json.dumps(
                    {
                        "provider": name,
                        "cases": len(rows),
                        "accuracy": sum(row.correct for row in rows) / len(rows),
                        "mean_brier_score": sum(row.brier_score for row in rows) / len(rows),
                        "rows": [row.model_dump(mode="json") for row in rows],
                    }
                )
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--providers", nargs="+", default=["deterministic"], choices=["deterministic", "jev", "llm"]
    )
    args = parser.parse_args()
    try:
        asyncio.run(_run(args.providers))
    except KeyboardInterrupt:
        parser.exit(130, "Comparison cancelled\n")
    except Exception as exc:
        parser.exit(1, f"Comparison failed ({type(exc).__name__}); check provider configuration\n")
