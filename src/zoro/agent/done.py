"""The answer that comes with the last change (D178).

After a change that Zoro's own code has confirmed on disk, models used one to three more calls to
look at it again and to say so. A model may now send the answer together with such a change. It is
used only if every step of that message succeeded and the result is whole; otherwise it is dropped
and the model decides again. Only tools whose own code confirms the outcome have this: a click on
a page does not."""

from collections.abc import Collection

from pydantic import JsonValue

from zoro.agent.decisions import Finish
from zoro.contracts import JsonObject

DONE = "done"
CONFIRMED = frozenset(
    {"workspace.create", "workspace.edit", "workspace.organise", "documents.create"}
)
_ASKED: JsonObject = {
    "type": "string",
    "description": "Final answer, if this step ends the task",
}


def offered(name: str, arguments: JsonValue) -> JsonValue:
    """The argument schema as the model sees it."""
    if name not in CONFIRMED or not isinstance(arguments, dict):
        return arguments
    fields = arguments.get("properties")
    if not isinstance(fields, dict) or DONE in fields:
        return arguments
    return {**arguments, "properties": {**fields, DONE: _ASKED}}


def split(name: str, arguments: JsonObject) -> tuple[JsonObject, str | None]:
    """The arguments of the tool itself, and the answer if there is one."""
    if name not in CONFIRMED or DONE not in arguments:
        return arguments, None
    said = arguments[DONE]
    rest = {k: v for k, v in arguments.items() if k != DONE}
    return rest, said.strip()[:20000] if isinstance(said, str) and said.strip() else None


def finish(
    said: str | None,
    data: JsonObject | None,
    evidence: Collection[str],
    issued: Collection[str] = (),
) -> Finish | None:
    """`issued`: IDs that Zoro gave out in this task. One that the answer names is cited by it."""
    if said is None or data is None or data.get("status") == "partial":
        return None
    named = [i for i in issued if i in said and i not in evidence]
    return Finish(kind="finish", result=said, evidence_call_ids=[*named, *evidence][-8:])
