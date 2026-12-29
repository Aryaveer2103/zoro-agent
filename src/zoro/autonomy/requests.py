"""Every request the autonomy window may send, as a strict typed model (D98, D101).

Like the memory window's requests (memory/requests.py): an unknown action, an extra key, a wrong
type, an oversized string or a malformed ID is refused with one fixed message that never echoes the
input. No request can name a permission, a risk, a destination or an approval; the ones that change
what Zoro may do on its own only ever open a decision card.
"""

import json
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, ValidationError

from zoro.autonomy.away import Scope
from zoro.autonomy.config import GateRules
from zoro.autonomy.observe import ObserveScope
from zoro.autonomy.schedules import Schedule, Trigger
from zoro.contracts import Model

REQUEST_BYTES = 64 * 1024
Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
StepId = Annotated[str, StringConstraints(min_length=1, max_length=64)]


class NoParams(Model):
    pass


class RecordId(Model):
    id: Id


class GateSet(Model):
    mode: Literal["off", "advisory", "enforcing"]


class GateRulesSet(Model):
    rules: GateRules


class Resolve(Model):
    id: Id
    step: StepId
    choice: Literal["done", "not_done"]


class QueueResolve(Model):
    id: Id
    choice: Literal["done", "not_done"]


class OnOff(Model):
    on: bool


class RoutineModel(Model):
    model: Annotated[str, StringConstraints(max_length=200)] = ""
    daily_tokens: int = Field(ge=1_000, le=10_000_000)


class ScheduleCreate(Model):
    name: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    goal: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    scope: Scope
    kind: Literal["interval", "daily", "once", "trigger"]
    every_s: int | None = None
    at: str | None = None
    days: list[int] = Field(default_factory=lambda: list(range(7)))
    when: str | None = None
    trigger: Trigger | None = None
    missed: Literal["skip", "run_once"] = "skip"
    late_s: int = 3600
    max_runs_per_day: int = 6
    max_iterations: int = 8
    timeout_s: int = 120
    project_id: Annotated[str, StringConstraints(max_length=64)] | None = None
    folder: Annotated[str, StringConstraints(min_length=1, max_length=400)] | None = None
    page: Annotated[str, StringConstraints(min_length=8, max_length=400)] | None = None


class ScheduleEnable(Model):
    id: Id
    on: bool


class ObserveStart(Model):
    folders: list[str] = Field(default_factory=list)
    apps: list[str] = Field(default_factory=list)


ACTIONS: dict[str, type[Model]] = {
    "state": NoParams,
    "gate.set": GateSet,
    "gate.rules": GateRulesSet,
    "unfinished.resume": RecordId,
    "unfinished.resolve": Resolve,
    "unfinished.discard": RecordId,
    "queue.open": RecordId,
    "queue.resolve": QueueResolve,
    "queue.dismiss": RecordId,
    "unattended.set": OnOff,
    "background.set": OnOff,
    "unattended.model": RoutineModel,
    "schedule.create": ScheduleCreate,
    "schedule.remove": RecordId,
    "schedule.enable": ScheduleEnable,
    "suggestions.set": OnOff,
    "suggestion.accept": RecordId,
    "suggestion.dismiss": RecordId,
    "suggestions.clear": NoParams,
    "observe.start": ObserveStart,
    "observe.pause": NoParams,
    "observe.resume": NoParams,
    "observe.stop": NoParams,
    "observe.clear": NoParams,
    "notices.clear": NoParams,
    "data.wipe": NoParams,
}


def parse(action: object, params: object) -> tuple[str, dict[str, Any]]:
    """The validated (action, parameters), or ValueError with a fixed message."""
    model = ACTIONS.get(action) if isinstance(action, str) else None
    if model is None or not isinstance(params, dict):
        raise ValueError("That request was not valid")
    try:
        if len(json.dumps(params, ensure_ascii=False)) > REQUEST_BYTES:
            raise ValueError("too large")
        parsed = model.model_validate(params)
        if isinstance(parsed, ScheduleCreate):  # Its coherence is the schedule's own.
            fields = parsed.model_dump(exclude={"scope"})
            Schedule.model_validate(
                {
                    **fields,
                    "id": "0" * 32,
                    "scope": parsed.scope.name,
                    "created": "2026-01-01T00:00:00",
                }
            )
        if isinstance(parsed, ObserveStart):
            ObserveScope.model_validate(parsed.model_dump())
    except (ValidationError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("That request was not valid") from exc
    return str(action), parsed.model_dump()
