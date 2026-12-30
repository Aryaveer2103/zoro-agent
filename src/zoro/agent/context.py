"""Deterministic, bounded model view of canonical run state."""

import json

from pydantic import JsonValue

from zoro.agent.decisions import NextAction
from zoro.agent.state import AgentState, Observation
from zoro.intelligence.generative.base import JSON_FORMAT_SENTENCE, GenerationRequest

DEFAULT_MAX_INPUT_BYTES = 24000
_RECENT_OBSERVATIONS = 8


class ContextBudgetError(Exception):
    pass


# What one picture (at most 1,280 pixels a side) counts as in a budget that is kept in text bytes:
# about 1,500 tokens at 4 bytes each, the upper end of what the vendors document.
PICTURE_BYTES = 6_000


def input_bytes(request: GenerationRequest) -> int:
    """UTF-8 bytes in the JSON-mode adapter's two message strings, before HTTP JSON encoding.

    Includes the adapter's JSON format sentence. Tools mode sends fewer bytes, so it is bounded too.
    This is a deterministic provider-independent proxy, not a token count or wire-byte count.
    """
    content = (
        request.instructions
        + JSON_FORMAT_SENTENCE
        + "\noutput_schema: "
        + json.dumps(request.output_schema)
        + json.dumps(request.context)
    )
    return len(content.encode("utf-8")) + PICTURE_BYTES * len(request.pictures)


# D231, fixed words: what a task that began at a window means.
POINTED = "The person pointed at the window that was read first; 'this' and 'here' mean it."
AWAY = (
    " They have left the computer to you for a while: finish the whole job in that window, look at "
    "the result, and end with what you did and what is left. Steps that send, delete, pay, close "
    "or sign in wait for them, so do everything else first."
)


def build_request(
    state: AgentState,
    *,
    instructions: str,
    tools: list[JsonValue],
    iteration: int,
    max_iterations: int,
    available_evidence_call_ids: list[str],
    finish_feedback: dict[str, str] | None,
    max_input_bytes: int,
    final_turn: dict[str, str] | None = None,
    output_feedback: dict[str, str] | None = None,
    plan_feedback: dict[str, JsonValue] | None = None,
) -> GenerationRequest:
    recent = state.observations[-_RECENT_OBSERVATIONS:]
    evidence_ids: list[JsonValue] = list(available_evidence_call_ids)
    feedback: dict[str, JsonValue] | None = dict(finish_feedback) if finish_feedback else None
    context: dict[str, JsonValue] = {
        "goal": state.goal,
        "tools": tools,
        # What only grows comes before what changes each time: a service keeps the beginning of a
        # prompt that it has seen, and reads it for much less (D175).
        "observations": [],
        "omitted_observations": len(state.observations),
        "iteration": iteration,
        "remaining_iterations": max_iterations - iteration,
        "available_evidence_call_ids": evidence_ids,
        "finish_feedback": feedback,
    }
    if state.window is not None:
        context["setting"] = POINTED + (AWAY if state.away else "")
    if final_turn is not None:
        context["final_turn"] = dict(final_turn)
    if output_feedback is not None:
        context["output_feedback"] = dict(output_feedback)
    if plan_feedback is not None:
        context["plan_feedback"] = dict(plan_feedback)
    request = GenerationRequest(
        instructions=instructions, context=context, output_schema=NextAction.json_schema()
    )
    context = request.context
    if input_bytes(request) > max_input_bytes:
        raise ContextBudgetError(
            "Required goal, tool catalog, schema and evidence IDs exceed input budget"
        )

    projected: list[JsonValue] = []
    seen_urls: set[object] = set()
    for observation in reversed(recent):
        full = _current_view(observation, seen_urls)
        projected.insert(0, full)
        context["observations"] = projected
        context["omitted_observations"] = len(state.observations) - len(projected)
        if input_bytes(request) <= max_input_bytes:
            continue
        projected.pop(0)
        if projected:
            break
        compact = _compact_current(
            observation, request, projected, len(state.observations), max_input_bytes
        )
        projected.insert(0, compact)
        break

    context["observations"] = projected
    context["omitted_observations"] = len(state.observations) - len(projected)
    if input_bytes(request) > max_input_bytes:
        raise ContextBudgetError("Current observation cannot fit within input budget")
    return request


def _current_view(observation: Observation, seen_urls: set[object]) -> dict[str, JsonValue]:
    """D131: called newest first. Only the newest page view lists elements (older lists cannot be
    acted on), and an older view of a page seen again later drops its text too. The canonical
    observation is never changed; its call ID stays citable."""
    full: dict[str, JsonValue] = observation.model_dump(mode="json")
    data = full.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        return full
    url = data.get("url")
    if seen_urls:
        data = {k: v for k, v in data.items() if k not in {"elements", "elements_truncated"}}
        if url in seen_urls:
            data.pop("text", None)
            data.pop("text_truncated", None)
            data["superseded"] = True
        full["data"] = data
    seen_urls.add(url if isinstance(url, str) else None)
    return full


def _compact_current(
    observation: Observation,
    request: GenerationRequest,
    projected: list[JsonValue],
    total_observations: int,
    limit: int,
) -> dict[str, JsonValue]:
    data: dict[str, JsonValue] = {}
    error: dict[str, JsonValue] | None = (
        {"code": observation.error.code} if observation.error is not None else None
    )
    compact: dict[str, JsonValue] = {
        "call_id": observation.call_id,
        "tool": observation.tool,
        "data": data if observation.data is not None else None,
        "error": error,
        "context_truncated": True,
    }
    context = request.context
    context["observations"] = [compact, *projected]
    context["omitted_observations"] = total_observations - len(projected) - 1
    if input_bytes(request) > limit:
        raise ContextBudgetError("Current observation identity or error code exceeds input budget")

    if observation.error is not None and error is not None:
        _add_content(error, "message", observation.error.message, request, limit)
    elif observation.data is not None:
        # Keep stable page identity and current text before optional element lists. Other
        # result fields follow insertion order; whole structured values are included or omitted.
        keys: list[str] = [
            key
            for key in ("url", "title", "text", "snapshot", "elements")
            if key in observation.data
        ]
        keys += [
            key
            for key in observation.data
            if key not in keys and key not in {"text_truncated", "elements_truncated", "truncated"}
        ]
        for key in keys:
            value = observation.data[key]
            if isinstance(value, str) and key in {"text", "snapshot"}:
                reserve = min(4000, limit // 4) if observation.data.get("elements") else 0
                _add_content(data, key, value, request, limit - reserve)
            elif isinstance(value, list):
                selected: list[JsonValue] = []
                data[key] = selected
                if input_bytes(request) > limit:
                    del data[key]
                    continue
                for item in value:
                    selected.append(item)
                    if input_bytes(request) > limit:
                        selected.pop()
                        break
            else:
                data[key] = value
                if input_bytes(request) > limit:
                    del data[key]
    return compact


def _add_content(
    target: dict[str, JsonValue], key: str, value: str, request: GenerationRequest, limit: int
) -> None:
    target[key] = value
    if input_bytes(request) <= limit:
        return
    low, high = 0, len(value)
    while low < high:
        middle = (low + high + 1) // 2
        target[key] = value[:middle]
        if input_bytes(request) <= limit:
            low = middle
        else:
            high = middle - 1
    if low:
        target[key] = value[:low]
    else:
        del target[key]
