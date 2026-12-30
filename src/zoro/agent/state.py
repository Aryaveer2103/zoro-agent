from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import Field, field_validator

from zoro.contracts import Failure, JsonObject, Model, Usage
from zoro.policy.approvals import PendingApproval
from zoro.telemetry import event
from zoro.tools.base import ToolCall

# The data observation Phase 6 seeds before the first request (D91). Defined here so the runtime
# can recognise it as a recorded memory read without importing the session (D129.2).
MEMORY_RECALL_ID = "memory-recall"
MEMORY_RECALL_TOOL = "memory.recall"


class Status(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    CANCELLED = "cancelled"


class Completion(Model):
    # Evidence binding proves call provenance, not the semantic correctness of a goal.
    # refusal_bound (D129.2): every citation is a recorded refusal, so the finish rests on the fact
    # that an action did not run; it is never presented as an observed, verified result.
    # memory_bound (D129.2): the citations are the memory read (and at most refusals). Recalled
    # memory is untrusted, so this is never evidence_bound and never shown as verified.
    verification: Literal["evidence_bound", "refusal_bound", "memory_bound", "unverified"]
    evidence_call_ids: list[str] = Field(default_factory=list)


class Observation(Model):
    call_id: str
    tool: str
    data: JsonObject | None = None
    error: Failure | None = None


class ToolRecord(Model):
    call: ToolCall
    status: Literal[
        "requested",
        "running",
        "succeeded",
        "failed",
        "cancelled",
        "awaiting_approval",
        "approval_failed",
        "denied",
        "blocked",
    ] = "requested"
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    elapsed_ms: float = 0


class AgentState(Model):
    task_id: str = Field(default_factory=lambda: uuid4().hex)
    goal: str = Field(min_length=1)
    window: str | None = None  # D231: the window the person pointed at when they gave the task.
    away: bool = False  # They said that they leave the computer to Zoro for a while.
    status: Status = Status.CREATED
    iteration: int = 0
    observations: list[Observation] = Field(default_factory=list)
    tool_calls: list[ToolRecord] = Field(default_factory=list)
    pending_approval: PendingApproval | None = None
    final_result: str | None = None
    completion: Completion | None = None
    finish_attempts: int = 0
    failures: list[Failure] = Field(default_factory=list)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    elapsed_ms: float = 0
    human_wait_ms: float = 0  # A person deciding or taking over (D21).
    pacing_ms: float = 0  # Harness pacing between model calls (D130); never human time.
    model_calls: int = 0
    usage: list[Usage] = Field(default_factory=list)
    approximate_cost_usd: float | None = None

    @field_validator("goal")
    @classmethod
    def goal_size(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 8000:
            raise ValueError("Goal exceeds 8000 UTF-8 bytes")
        return value

    def transition(self, target: Status) -> None:
        if self.status == Status.CREATED:
            allowed = {Status.RUNNING}
        elif self.status == Status.RUNNING:
            allowed = set(Status) - {Status.CREATED, Status.RUNNING}
        elif self.status == Status.WAITING_APPROVAL:
            allowed = {Status.RUNNING, Status.FAILED, Status.TIMED_OUT, Status.CANCELLED}
        else:
            allowed = set()
        if target not in allowed:
            raise ValueError(f"Illegal transition: {self.status} -> {target}")
        previous = self.status
        self.status = target
        event("state_transition", task_id=self.task_id, previous=previous, status=target)
