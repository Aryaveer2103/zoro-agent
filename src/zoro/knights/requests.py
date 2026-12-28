"""The knights window's requests (D113.1): validated against a strict model per action.

Nothing here can approve, answer a ticket, grant a lease or change a limit. `start` only opens a
decision card; `cancel` only narrows (stops work) and applies at once.
"""

from typing import Any

from pydantic import ConfigDict, Field, ValidationError, field_validator

from zoro.contracts import Model


class _Strict(Model):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class NoParams(_Strict):
    pass


class StartParams(_Strict):
    goal: str = Field(min_length=1, max_length=2000)
    subgoals: tuple[str, ...] = Field(min_length=2, max_length=6)
    # D118: the person says whether the parts need a browser; each knight then gets its own
    # isolated one, only if the pinned runtime is ready. Least authority when False.
    browser: bool = False

    @field_validator("subgoals")
    @classmethod
    def _each(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned = tuple(" ".join(v.split()) for v in values)
        if any(not 1 <= len(v) <= 300 for v in cleaned) or "\x00" in "".join(cleaned):
            raise ValueError("Each part is 1 to 300 characters")
        return cleaned


ACTIONS: dict[str, type[_Strict]] = {"state": NoParams, "start": StartParams, "cancel": NoParams}


def parse(action: Any, params: Any) -> tuple[str, Any]:
    if not isinstance(action, str) or action not in ACTIONS or not isinstance(params, dict):
        raise ValueError("Unknown knights request")
    data = dict(params)
    if "subgoals" in data and isinstance(data["subgoals"], list):
        data["subgoals"] = tuple(data["subgoals"])
    try:
        return action, ACTIONS[action].model_validate(data)
    except ValidationError:
        raise ValueError("Invalid knights request") from None
