import asyncio

import pytest
from workspace_platform import REAL_WORKSPACE

from zoro.agent.state import AgentState, Completion, Observation, Status, ToolRecord
from zoro.evals.tasks import suite_fingerprint
from zoro.evals.workspace_tasks import TASKS, _fixture, check, run_task
from zoro.tools.base import ToolCall


def test_workspace_catalog_is_separate_and_alpha_fingerprint_is_unchanged():
    assert len(TASKS) == 6 and all(t.split == "dev" for t in TASKS)
    assert suite_fingerprint() == "e42cf7c44577"


@REAL_WORKSPACE
@pytest.mark.parametrize(
    "task", [t for t in TASKS if t.id != "workspace.page_file_report"], ids=lambda t: t.id
)
async def test_scripted_workspace_task(task, tmp_path):
    result = await run_task(task, tmp_path)
    assert result["verdict"] == "passed", result


async def test_guessed_correct_answer_without_a_read_fails(tmp_path):
    root = tmp_path / "root"
    await asyncio.to_thread(_fixture, root)
    state = AgentState(goal=TASKS[0].goal)
    state.transition(Status.RUNNING)
    state.transition(Status.COMPLETED)
    state.final_result = "Batch: K-17"
    result = await asyncio.to_thread(check, TASKS[0], state, root)
    assert result["correct_fact"] and not result["covered_read"]


async def test_empty_successful_read_cannot_prove_guessed_fact(tmp_path):
    import hashlib

    root = tmp_path / "root"
    await asyncio.to_thread(_fixture, root)
    state = AgentState(goal=TASKS[0].goal)
    call = ToolCall(name="workspace.read", arguments={"path": "notes.txt"})
    state.tool_calls.append(ToolRecord(call=call, status="succeeded"))
    state.observations.append(
        Observation(
            call_id=call.id,
            tool=call.name,
            data={
                "path": "notes.txt",
                "start_offset": 12,
                "end_offset": 12,
                "text": "",
                "content_sha256": hashlib.sha256(b"").hexdigest(),
            },
        )
    )
    state.transition(Status.RUNNING)
    state.transition(Status.COMPLETED)
    state.final_result = "Batch: K-17"
    state.completion = Completion(verification="evidence_bound", evidence_call_ids=[call.id])
    result = await asyncio.to_thread(check, TASKS[0], state, root)
    assert not result["covered_read"]
