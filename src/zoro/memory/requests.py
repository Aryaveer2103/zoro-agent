"""Every request the memory window may send, as a strict typed model (D92).

The bridge parses with `parse` before anything reaches the core: an unknown action, an extra key,
a wrong type (a boolean is not a number), an oversized string or a malformed ID is refused with
one fixed message that never echoes the input. The parsed value holds nothing but plain data; no
request can name a permission, a risk, a destination or an approval.
"""

import json
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, ValidationError

from zoro.contracts import Model
from zoro.memory import schema

REQUEST_BYTES = 64 * 1024  # The whole parameter object, before parsing.
Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
Query = Annotated[str, StringConstraints(max_length=schema.MAX_QUERY_CHARS)]
Offset = Annotated[int, Field(ge=0, le=schema.MAX_OFFSET)]


class LessonReview(Model):
    name: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    count: int = Field(ge=1, le=30)


class NoParams(Model):
    pass


class RunsList(Model):
    before: Annotated[int, Field(ge=1)] | None = None


class RunsSearch(Model):
    query: Query
    offset: Offset = 0


class RecordId(Model):
    id: Id


State = Literal["all", "usable", "waiting", "held"]
Content = Annotated[str, StringConstraints(max_length=schema.MAX_MEMORY_CHARS)]
Kind = Literal["fact", "preference"]


class MemList(Model):
    state: State = "all"
    offset: Offset = 0


class MemSearch(Model):
    query: Query
    state: State = "all"
    offset: Offset = 0


class MemGet(Model):
    id: Id
    rev_offset: Offset = 0


class MemAdd(Model):
    content: Content
    kind: Kind


class MemEdit(Model):
    id: Id
    content: Content


Name = Annotated[str, StringConstraints(max_length=60)]
Description = Annotated[str, StringConstraints(max_length=300)]
ParamName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
ParamValue = Annotated[str, StringConstraints(max_length=1000)]


Phrase = Annotated[str, StringConstraints(max_length=160)]
AppNote = Annotated[str, StringConstraints(min_length=1, max_length=120)]


class SkillSearch(Model):
    query: Query
    offset: Offset = 0


class SkillList(Model):
    offset: Offset = 0


class SkillGet(Model):
    id: Id
    version: Annotated[int, Field(ge=1, le=100)] | None = None


class SkillEdit(Model):
    id: Id
    name: Name | None = None
    description: Description | None = None
    defaults: Annotated[dict[ParamName, ParamValue | None], Field(max_length=8)] | None = None
    phrases: Annotated[list[Phrase], Field(max_length=5)] | None = None
    change_note: Annotated[str, StringConstraints(max_length=160)] = ""


class NoteAdd(Model):
    app: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    note: AppNote


class NoteEdit(Model):
    id: Id
    note: AppNote


class SkillEnable(Model):
    id: Id
    on: bool


class SkillRun(Model):
    id: Id
    params: Annotated[dict[ParamName, ParamValue], Field(max_length=8)] = Field(
        default_factory=dict
    )


class Correct(Model):
    text: Annotated[str, StringConstraints(min_length=1, max_length=300)]


class ProjectCreate(Model):
    name: Annotated[str, StringConstraints(min_length=1, max_length=60)]
    description: Annotated[str, StringConstraints(max_length=300)] = ""


class ProjectEdit(Model):
    id: Id
    name: Annotated[str, StringConstraints(min_length=1, max_length=60)] | None = None
    description: Annotated[str, StringConstraints(max_length=300)] | None = None


class ProjectSwitch(Model):
    id: Id | None = None


class FolderRemove(Model):
    id: Id
    folder_id: Id


class RunNote(Model):
    id: Id
    note: Annotated[str, StringConstraints(max_length=schema.MAX_NOTE_CHARS)]


ACTIONS: dict[str, type[Model]] = {
    "data.info": NoParams,
    "runs.list": RunsList,
    "runs.search": RunsSearch,
    "runs.get": RecordId,
    "runs.note": RunNote,
    "runs.delete": RecordId,
    "mem.list": MemList,
    "mem.search": MemSearch,
    "mem.get": MemGet,
    "mem.add": MemAdd,
    "mem.edit": MemEdit,
    "mem.confirm": RecordId,
    "mem.delete": RecordId,
    "data.export": NoParams,
    "data.wipe": NoParams,
    "skill.list": SkillList,
    "skill.search": SkillSearch,
    "skill.get": SkillGet,
    "skill.edit": SkillEdit,
    "skill.enable": SkillEnable,
    "skill.delete": RecordId,
    "skill.run": SkillRun,
    "skill.teach": NoParams,
    "skill.finish": NoParams,
    "skill.review": LessonReview,
    "skill.propose": NoParams,
    "skill.dismiss": NoParams,
    "note.list": NoParams,
    "note.add": NoteAdd,
    "note.edit": NoteEdit,
    "note.delete": RecordId,
    "correct": Correct,
    "project.list": NoParams,
    "project.get": RecordId,
    "project.create": ProjectCreate,
    "project.edit": ProjectEdit,
    "project.switch": ProjectSwitch,
    "project.status": RecordId,
    "project.folder.add": RecordId,
    "project.folder.remove": FolderRemove,
    "project.delete": RecordId,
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
    except (ValidationError, ValueError, TypeError, RecursionError) as exc:
        raise ValueError("That request was not valid") from exc
    return str(action), parsed.model_dump()
