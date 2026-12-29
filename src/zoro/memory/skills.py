"""Learned skills (6.3): a versioned, inspectable, parameterised PLAN the person approved (D93).

A skill is data. It is not code, not a permission, not an approval, and it holds no element ID,
call ID, grant or snapshot: a step names the tool, the literal arguments or `{parameter}`
placeholders, and *what the target looked like* (role and visible name) plus the page it was on.
Nothing about risk or approval can be written in a plan: the model is strict and refuses unknown
fields, argument keys that name authority and tools that skills do not cover. At replay the
target is found again on the live page (replay.py); the tool's risk comes from the registry and
every write asks under the current policy.

Typed text is never stored: a `browser.type` step must be exactly one `{parameter}`, so the
person supplies the text each time. Only prose fields (name, description, notes) are scanned for
instruction-like text; a flagged skill is kept for inspection but will not run until edited.
"""

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import Field, StringConstraints, ValidationError, field_validator, model_validator

from zoro.agent.state import AgentState, Observation, Status
from zoro.contracts import Model
from zoro.memory import app_steps, privacy, scan, sorting
from zoro.memory.errors import MemoryRefused
from zoro.memory.ids import check_id, new_id
from zoro.memory.search import check_page, check_query, compact_index, fts_query
from zoro.memory.trace import TraceStep, trace
from zoro.tools.workspace.contracts import create_path

MAX_STEPS = 30
MAX_PARAMS = 8
MAX_NAME_CHARS = 60
MAX_DESCRIPTION_CHARS = 300
MAX_VERSIONS = 20
MAX_PHRASES = 5
MAX_PARAM_CHARS = 1000
MAX_ARG_CHARS = 500  # A step argument as saved (a template with placeholders).
MAX_CARD_STEPS_CHARS = 6000  # The most step text a save card shows; longer is refused.
MAX_RENDERED_ARG_CHARS = 2000  # The same argument once its parameters are filled in.

# Tools a procedure may use. Other writes to files are not learnable: their payload is file content
# (D93). Of moving files, only the rule "each type into its folder" is kept, never the moves (D187).
# Of steps in an app, the role and name of the control are kept, never its ID or the text (D208).
SORT = "workspace.organise"
ELEMENT_TOOLS = frozenset({"browser.click", "browser.type", "browser.select"})
LEARNABLE = ELEMENT_TOOLS | frozenset(
    {
        "browser.navigate",
        "browser.get_page_state",
        "browser.wait_for",
        "browser.extract_text",
        "workspace.read",
        "workspace.list",
        SORT,
    }
    | app_steps.TOOLS
)
# Argument names that would carry authority or a stale handle. A plan may not even name them.
_AUTHORITY_KEYS = frozenset(
    {
        "element_id", "call_id", "approval", "approved", "approve", "risk", "grant", "grants",
        "token", "permission", "permissions", "policy", "allow", "always_allow", "snapshot",
        "preparation_id", "operation_id", "handle",
    }
)  # fmt: skip
_IDENT = r"[a-z][a-z0-9_]{0,31}"
_PLACEHOLDER = re.compile(r"\{(" + _IDENT + r")\}")
Ident = Annotated[str, StringConstraints(pattern=r"^" + _IDENT + r"$")]
ArgValue = Annotated[str, StringConstraints(max_length=MAX_ARG_CHARS)] | int | float | bool


def _placeholders(value: object) -> list[str]:
    return _PLACEHOLDER.findall(value) if isinstance(value, str) else []


def rendered_size(template: str, params: dict[str, str]) -> int:
    """How long `render` would make `template`, counted without building it."""
    size = len(template)
    for match in _PLACEHOLDER.finditer(template):
        value = params.get(match[1])
        if value is not None:
            size += len(value) - len(match[0])
    return size


def render(value: object, params: dict[str, str]) -> object:
    """Fill `{name}` placeholders in ONE pass: a filled-in value is text, never a new placeholder,
    so parameters cannot expand each other. Refuses, before building anything, an argument that
    would come out larger than MAX_RENDERED_ARG_CHARS."""
    if not isinstance(value, str):
        return value
    if rendered_size(value, params) > MAX_RENDERED_ARG_CHARS:
        raise MemoryRefused(
            f"A value in this skill would be too large (over {MAX_RENDERED_ARG_CHARS} characters)"
        )
    return _PLACEHOLDER.sub(lambda match: params.get(match[1], match[0]), value)


def _braces_ok(value: str) -> bool:
    return "{" not in _PLACEHOLDER.sub("", value) and "}" not in _PLACEHOLDER.sub("", value)


class Target(Model):
    """What the element looked like when the skill was learned; found again at every replay."""

    role: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z -]{0,39}$")]
    name: Annotated[str, StringConstraints(min_length=1, max_length=160)]


class Param(Model):
    name: Ident
    description: str = Field(default="", max_length=120)
    default: str | None = Field(default=None, max_length=MAX_PARAM_CHARS)


class After(Model):
    """What a step led to when it worked. Checked after it; a difference stops the saved steps."""

    url: str | None = Field(default=None, max_length=300)  # Origin and path.
    filled: bool = False  # The field it typed into was not empty any more.
    opens: str | None = Field(default=None, max_length=160)  # The title of an app's new window.


class Step(Model):
    tool: str = Field(min_length=1, max_length=100)
    args: dict[Annotated[str, StringConstraints(max_length=40)], ArgValue] = Field(
        default_factory=dict, max_length=8
    )
    target: Target | None = None
    expect_url: str | None = Field(default=None, max_length=300)
    note: str = Field(default="", max_length=160)
    after: After | None = None

    @model_validator(mode="after")
    def only_data(self) -> "Step":
        if self.tool not in LEARNABLE:
            raise ValueError(f"{self.tool} is not a tool skills cover")
        if _AUTHORITY_KEYS & {key.lower() for key in self.args}:
            raise ValueError("a step may not name authority or a handle")
        if self.tool == app_steps.STEPS:
            self._in_app()
        elif (self.tool in ELEMENT_TOOLS) != (self.target is not None):
            raise ValueError("element tools need a target; other tools may not have one")
        for value in self.args.values():
            if isinstance(value, str) and not _braces_ok(value):
                raise ValueError("braces are only for {parameter} placeholders")
        if self.tool == SORT:
            if set(self.args) != {"folder", "rule"}:
                raise ValueError("moving files is kept only as a rule by file type")
            if self.args["folder"] != ".":
                create_path(str(self.args["folder"]))
            sorting.read(self.args["rule"])
        if self.tool == "browser.type":
            text = self.args.get("text")
            if (
                set(self.args) != {"text"}
                or len(_placeholders(text)) != 1
                or text != "{" + _placeholders(text)[0] + "}"
            ):
                raise ValueError("typed text must be exactly one {parameter}; it is never stored")
        return self

    def _in_app(self) -> None:
        args = self.args
        known = {
            "app",
            "action",
            "group",
            "element",
            "place",
            "to",
            "text",
            "keys",
            "direction",
            "amount",
        }
        if not {"app", "action", "group"} <= set(args) <= known:
            raise ValueError("a step in an app has an app, an action and a group")
        if (args.get("element") == "window") == (self.target is not None):
            raise ValueError("a step in an app names one control or the window")
        if (args["action"] == "toggle") != (args.get("to") in ("on", "off")) or (
            "to" in args and args["action"] != "toggle"
        ):
            raise ValueError("a switch says which way it goes")
        text = args.get("text")
        if (args["action"] == "set_text") != (text is not None) or (
            text is not None and text != "{" + "".join(_placeholders(text)[:1]) + "}"
        ):
            raise ValueError("typed text must be exactly one {parameter}; it is never stored")
        keys = args.get("keys")
        if (args["action"] == "send_keys") != (keys is not None):
            raise ValueError("only typing has keys")
        if keys is not None and re.sub(r"<[A-Z0-9+]+>", "", _PLACEHOLDER.sub("", str(keys))):
            raise ValueError("typed text must be a {parameter}; it is never stored")


class SkillPlan(Model):
    params: list[Param] = Field(default_factory=list, max_length=MAX_PARAMS)
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)
    # The person's own sentences that start it, with a {parameter} for what changes (D179).
    phrases: list[Annotated[str, StringConstraints(min_length=3, max_length=160)]] = Field(
        default_factory=list, max_length=MAX_PHRASES
    )

    @field_validator("params")
    @classmethod
    def unique(cls, value: list[Param]) -> list[Param]:
        names = [p.name for p in value]
        if len(names) != len(set(names)):
            raise ValueError("parameter names must be unique")
        return value

    @model_validator(mode="after")
    def placeholders_are_declared(self) -> "SkillPlan":
        declared = {p.name for p in self.params}
        for step in self.steps:
            for value in step.args.values():
                if set(_placeholders(value)) - declared:
                    raise ValueError("a placeholder names an undeclared parameter")
        for phrase in self.phrases:
            gaps = _placeholders(phrase)
            if set(gaps) - declared or len(gaps) != len(set(gaps)) or not _braces_ok(phrase):
                raise ValueError("a sentence may name each {parameter} once")
            if re.search(r"\}\s*\{", phrase):
                raise ValueError("two gaps in a sentence need a word between them")
        return self


def canonical(plan: SkillPlan) -> str:
    kept = plan.model_dump(mode="json")
    for step in kept["steps"]:  # Newer than the plans that are saved already: their hash stays.
        if step["after"] is not None and step["after"]["opens"] is None:
            del step["after"]["opens"]
    return json.dumps(kept, sort_keys=True, separators=(",", ":"))


def plan_hash(plan: SkillPlan) -> str:
    return hashlib.sha256(canonical(plan).encode("utf-8")).hexdigest()


def tools_of(plan: SkillPlan) -> list[str]:
    return sorted({step.tool for step in plan.steps})


def step_line(number: int, step: Step, *, limit: int | None = 200) -> str:
    """One readable line for the viewer (clipped) or, with `limit=None`, the whole line for the
    save card, which must show everything that will be saved. Display only."""
    where = ""
    if step.target is not None:
        where = f"{step.target.role} “{step.target.name}”"
    if step.tool == app_steps.STEPS:
        text = app_steps.words(step.args, step.target)
    elif step.tool == app_steps.LAUNCH:
        text = f"start {step.args.get('app', '')}"
        text += " out of sight" if step.args.get("background") else ""
    elif step.tool == app_steps.FOCUS:
        text = f"bring {step.args.get('app', '')} to the front"
    elif step.tool == "browser.navigate":
        text = "open " + str(step.args.get("url", "")).removeprefix("https://").removeprefix(
            "http://"
        )
    elif step.tool == "browser.click":
        text = f"click {where}"
    elif step.tool == "browser.type":
        text = f"type into {where}: {step.args.get('text', '')}"
    elif step.tool == "browser.select":
        text = f"choose “{step.args.get('label', '')}” in {where}"
    elif step.tool == "browser.get_page_state":
        text = "look at the page again"
    elif step.tool == "browser.wait_for":
        text = f"wait until the page shows “{step.args.get('text', '')}”"
    elif step.tool == "browser.extract_text":
        text = "read the page text"
    elif step.tool == "workspace.read":
        text = f"read {step.args.get('path', '')}"
    elif step.tool == SORT:
        text = "look into " + (
            "the folder" if step.args["folder"] == "." else str(step.args["folder"])
        )
        text += f" and move files by type: {sorting.words(str(step.args['rule']))}"
    else:
        text = f"list {step.args.get('path', '.')}"
    if limit is None:
        if step.expect_url:
            text += f" (page: {step.expect_url.removeprefix('https://').removeprefix('http://')})"
        if step.note:
            text += f" [{step.note}]"
        if step.after is not None and step.after.url:
            page = step.after.url.removeprefix("https://").removeprefix("http://")
            text += f"; then check that the page is {page}"
        elif step.after is not None and step.after.opens:
            text += f"; then check that “{step.after.opens}” opens"
        elif step.after is not None and step.after.filled:
            text += "; then check that the field is filled"
        return f"{number}. {text}"
    return privacy.clip(f"{number}. {text}", limit)


# ---------------------------------------------------------------- a draft from a finished run


@dataclass(frozen=True)
class SkillDraft:
    name: str
    description: str
    plan: SkillPlan
    source_run_id: str | None
    tools: tuple[str, ...]
    summary: tuple[str, ...]


def draft_from_run(state: AgentState) -> SkillDraft:
    """The procedure a successful multi-step run followed, or MemoryRefused saying why not.

    Pure: nothing is stored. Saving is a separate act the person approves."""
    if state.status != Status.COMPLETED:
        raise MemoryRefused("Only a finished, successful task can become a skill")
    steps = [t for t in trace(state) if t.record.status == "succeeded"]
    if any(t.record.call.name == SORT for t in steps):
        return _sorted(state, steps)
    used = {t.record.call.name for t in steps} - app_steps.LOOKS
    if used and all(name.startswith("desktop.") for name in used):
        return _in_apps(state)
    if len(steps) < 2:
        raise MemoryRefused(f"A skill needs more than one step; this task used {len(steps)}")
    for item in steps:
        if item.record.call.name not in LEARNABLE:
            raise MemoryRefused(
                f"This task used {item.record.call.name}, which skills don't cover yet"
            )
    if len(steps) > MAX_STEPS:
        raise MemoryRefused(f"This task has {len(steps)} steps, which is too long for a skill")
    built: list[Step] = []
    params: list[Param] = []
    for number, item in enumerate(steps, start=1):
        call = item.record.call
        args: dict[str, Any] = {}
        target = None
        target_of: tuple[str, str] | None = None
        expect = None
        if call.name == "browser.navigate":
            raw = str(call.arguments.get("url", ""))
            url = privacy.safe_url(raw)
            if privacy.has_secret_address(raw):
                raise MemoryRefused(f"Step {number}'s address holds a key, so I won't save it")
            if not url:
                raise MemoryRefused(f"Step {number} has no usable address")
            args = {"url": url}
        elif call.name == "browser.extract_text":
            offset = call.arguments.get("offset")
            args = {"offset": offset} if isinstance(offset, int) and offset > 0 else {}
        elif call.name == "browser.wait_for":
            args = {
                key: call.arguments[key]
                for key in ("text", "until", "timeout_s")
                if isinstance(call.arguments.get(key), str | int | float)
            }
        elif call.name in {"workspace.read", "workspace.list"}:
            args = {"path": str(call.arguments.get("path", "."))}
        elif call.name in ELEMENT_TOOLS:
            if item.target is None:
                raise MemoryRefused(
                    f"Couldn't identify the target of step {number} ({call.name}), "
                    "so I can't save it as a skill"
                )
            target_of = (item.target.role, item.target.name)
            if privacy.has_secret_address(item.page_url or ""):
                raise MemoryRefused(f"Step {number}'s page address holds a key; not saved")
            expect = privacy.safe_url(item.page_url or "") or None
            if call.name == "browser.type":
                name = f"text_{sum(1 for p in params if p.name.startswith('text_')) + 1}"
                params.append(Param(name=name, description=f"Text to type (step {number})"))
                args = {"text": "{" + name + "}"}
            elif call.name == "browser.select":
                args = {"label": str(call.arguments.get("label", ""))}
        try:
            if target_of is not None:
                target = Target(role=target_of[0], name=target_of[1])
            built.append(
                Step(
                    tool=call.name,
                    args=args,
                    target=target,
                    expect_url=expect,
                    after=_after(call.name, item.observation),
                )
            )
        except ValidationError as exc:
            raise MemoryRefused(f"Step {number} can't be saved as a skill ({_why(exc)})") from None
    try:
        plan = SkillPlan(params=params, steps=built)
    except ValidationError as exc:
        raise MemoryRefused(f"This task can't be saved as a skill ({_why(exc)})") from None
    reason = privacy.forbidden_reason(canonical(plan))
    if reason is not None:
        raise MemoryRefused(f"This task can't be saved as a skill. {reason}")
    name = (
        privacy.clip(privacy.redact(privacy.one_line(state.goal))[0], MAX_NAME_CHARS)
        or "A saved procedure"
    )
    return SkillDraft(
        name=name,
        description="",
        plan=plan,
        source_run_id=state.task_id,
        tools=tuple(tools_of(plan)),
        summary=tuple(step_line(i, s, limit=None) for i, s in enumerate(plan.steps, start=1)),
    )


def _in_apps(state: AgentState) -> SkillDraft:
    learned = app_steps.learn(state)
    params = [
        Param(name=f"text_{n}", description=f"Text to type ({n})")
        for n in range(1, len(learned.typed) + 1)
    ]
    try:
        plan = SkillPlan(params=params, steps=[Step.model_validate(s) for s in learned.steps])
    except ValidationError as exc:
        raise MemoryRefused(f"This task can't be saved as a skill ({_why(exc)})") from None
    reason = privacy.forbidden_reason(canonical(plan))
    if reason is not None:
        raise MemoryRefused(f"This task can't be saved as a skill. {reason}")
    name = privacy.clip(privacy.redact(privacy.one_line(state.goal))[0], MAX_NAME_CHARS)
    return SkillDraft(
        name=name or "Steps in an app",
        description="",
        plan=plan,
        source_run_id=state.task_id,
        tools=tuple(tools_of(plan)),
        summary=tuple(step_line(i, s, limit=None) for i, s in enumerate(plan.steps, start=1)),
    )


def _sorted(state: AgentState, steps: list[TraceStep]) -> SkillDraft:
    """A folder that was sorted by type (D187): the rule, when the listing before it proves it."""
    listing = None
    found: tuple[str, str] | None = None
    for item in steps:
        call, data = item.record.call, item.observation.data if item.observation else None
        if call.name == "workspace.list":
            if found is None:
                listing = data
        elif call.name != SORT or found is not None or (data or {}).get("status") != "applied":
            raise MemoryRefused("Only sorting one folder by file type can be repeated")
        else:
            found = sorting.learn(state.goal, listing, call.arguments.get("moves"))
            if found is None:
                raise MemoryRefused("These files were not moved by their type alone")
    assert found is not None
    try:
        plan = SkillPlan(steps=[Step(tool=SORT, args={"folder": found[0], "rule": found[1]})])
    except ValidationError as exc:
        raise MemoryRefused(f"This task can't be saved as a skill ({_why(exc)})") from None
    reason = privacy.forbidden_reason(canonical(plan))
    if reason is not None:
        raise MemoryRefused(f"This task can't be saved as a skill. {reason}")
    name = privacy.clip(privacy.redact(privacy.one_line(state.goal))[0], MAX_NAME_CHARS)
    return SkillDraft(
        name=name or "Sort a folder",
        description="",
        plan=plan,
        source_run_id=state.task_id,
        tools=(SORT,),
        summary=(step_line(1, plan.steps[0], limit=None),),
    )


def _after(tool: str, observation: Observation | None) -> After | None:
    data = observation.data if observation is not None else None
    if data is None or not tool.startswith("browser."):
        return None
    if tool == "browser.type":
        return After(filled=True)
    raw = data.get("url")
    if tool not in {"browser.navigate", "browser.click", "browser.select"}:
        return None
    if not isinstance(raw, str) or privacy.has_secret_address(raw):
        return None
    url = privacy.safe_url(raw)
    return After(url=url) if url else None


def _why(exc: ValidationError) -> str:
    first = exc.errors()[0]
    return privacy.clip(str(first.get("msg", "invalid")).removeprefix("Value error, "), 80)


# ---------------------------------------------------------------- storing, versions, scope


def _name(value: object) -> str:
    if not isinstance(value, str):
        raise MemoryRefused("A skill name is text")
    if "\x00" in value:
        raise MemoryRefused("A skill name is plain text")
    text = " ".join(value.split())
    if not text:
        raise MemoryRefused("A skill needs a name")
    if len(text) > MAX_NAME_CHARS or len(value) > MAX_NAME_CHARS * 2:
        raise MemoryRefused(f"A skill name is at most {MAX_NAME_CHARS} characters")
    privacy.require_storable(text)
    return text


def exact_name(value: object) -> str:
    """The name exactly as it would be stored, or MemoryRefused if storing would change it."""
    text = _name(value)
    if text != value:
        raise MemoryRefused("That skill name would be changed when saved, so I won't save it")
    return text


def name_taken(conn: sqlite3.Connection, scope: str | None, name: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM skills WHERE coalesce(project_id, '') = coalesce(?, '')"
            " AND name_key = ?",
            (scope, _name(name).casefold()),
        ).fetchone()
        is not None
    )


def _description(value: object) -> str:
    if not isinstance(value, str):
        raise MemoryRefused("A description is text")
    text = " ".join(value.replace("\x00", " ").split())
    if len(text) > MAX_DESCRIPTION_CHARS:
        raise MemoryRefused(f"A description is at most {MAX_DESCRIPTION_CHARS} characters")
    privacy.require_storable(text)
    return text


def _prose(name: str, description: str, change_note: str, plan: SkillPlan) -> str | None:
    """Instruction-like words in the fields a person or model wrote (not page-derived targets)."""
    texts = [name, description, change_note]
    texts += [p.description for p in plan.params] + [s.note for s in plan.steps] + plan.phrases
    for text in texts:
        reason = scan.injection_reason(text)
        if reason is not None:
            return reason
    return None


def _steps_text(plan: SkillPlan) -> str:
    return privacy.clip(" ".join(step_line(i, s) for i, s in enumerate(plan.steps, 1)), 3000)


def _visible(scope: str | None) -> tuple[str, tuple[Any, ...]]:
    """A skill is available in its own project and everywhere if it belongs to none."""
    if scope is None:
        return "project_id IS NULL", ()
    return "(project_id = ? OR project_id IS NULL)", (scope,)


def _index(
    conn: sqlite3.Connection, seq: int, name: str, description: str, plan: SkillPlan
) -> None:
    conn.execute("DELETE FROM skills_fts WHERE rowid = ?", (seq,))
    conn.execute(
        "INSERT INTO skills_fts(rowid, name, description, steps) VALUES (?, ?, ?, ?)",
        (seq, name, description, _steps_text(plan)),
    )


def _insert_version(
    conn: sqlite3.Connection,
    skill_id: str,
    version: int,
    plan: SkillPlan,
    description: str,
    change_note: str,
    source_run_id: str | None,
    name: str,
    now: str,
) -> str | None:
    held = _prose(name, description, change_note, plan)
    conn.execute(
        "INSERT INTO skill_versions(skill_id, version, plan, plan_sha256, description,"
        " change_note, source_run_id, created_at, approved_at, flagged, flag_reason)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            skill_id,
            version,
            canonical(plan),
            plan_hash(plan),
            description,
            change_note,
            source_run_id,
            now,
            now,
            int(held is not None),
            held,
        ),
    )
    return held


def save_skill(
    conn: sqlite3.Connection,
    scope: str | None,
    draft: SkillDraft,
    name: str,
    description: str,
    now: str,
    limit: int,
) -> dict[str, Any]:
    """Store an approved draft as version 1. Called only after the person approved this exact
    draft on a decision card; it is never reached from a proposal alone."""
    title, text = _name(name), _description(description)
    if conn.execute("SELECT COUNT(*) FROM skills").fetchone()[0] >= limit:
        raise MemoryRefused(f"Skills are full ({limit}); delete one first")
    skill_id = new_id()
    try:
        cursor = conn.execute(
            "INSERT INTO skills(id, project_id, name, name_key, enabled, current_version,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, 1, 1, ?, ?)",
            (skill_id, scope, title, title.casefold(), now, now),
        )
    except sqlite3.IntegrityError:
        raise MemoryRefused("You already have a skill with that name") from None
    assert cursor.lastrowid is not None
    _insert_version(
        conn, skill_id, 1, draft.plan, text, "Saved from a task", draft.source_run_id, title, now
    )
    _index(conn, cursor.lastrowid, title, text, draft.plan)
    return get_skill(conn, scope, skill_id, None) or {}


def _row(conn: sqlite3.Connection, scope: str | None, skill_id: str) -> sqlite3.Row:
    check_id(skill_id, "skill")
    where, params = _visible(scope)
    row = conn.execute(
        f"SELECT * FROM skills WHERE id = ? AND {where}", (skill_id, *params)
    ).fetchone()
    if row is None:
        raise MemoryRefused("That skill is not in your skills")
    return row  # type: ignore[no-any-return]


def _load_plan(row: sqlite3.Row) -> SkillPlan:
    """The stored plan, only if it still matches its hash and still validates as data."""
    text = row["plan"]
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != row["plan_sha256"]:
        raise MemoryRefused("That skill's plan was changed outside Zoro, so I won't run it")
    try:
        return SkillPlan.model_validate_json(text)
    except ValidationError:
        raise MemoryRefused(
            "That skill's plan was changed outside Zoro, so I won't run it"
        ) from None


def _version_row(conn: sqlite3.Connection, skill_id: str, version: int) -> sqlite3.Row:
    row = conn.execute(
        "SELECT * FROM skill_versions WHERE skill_id = ? AND version = ?", (skill_id, version)
    ).fetchone()
    if row is None:
        raise MemoryRefused("That version is not in your skills")
    return row  # type: ignore[no-any-return]


DAMAGED = "This skill's saved version is damaged, so I won't run it; delete it and save it again"


def _damaged_summary(skill: sqlite3.Row) -> dict[str, Any]:
    """What a skill shows when its current version row is gone (the file was changed outside
    Zoro): listed, held back, deletable, never run."""
    return {
        "id": skill["id"],
        "name": skill["name"],
        "description": "",
        "scope": "everywhere" if skill["project_id"] is None else "project",
        "enabled": bool(skill["enabled"]),
        "current_version": skill["current_version"],
        "flagged": True,
        "flag_reason": DAMAGED,
        "created_at": skill["created_at"],
        "updated_at": skill["updated_at"],
    }


def _summary(skill: sqlite3.Row, version: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": skill["id"],
        "name": skill["name"],
        "description": version["description"],
        "scope": "everywhere" if skill["project_id"] is None else "project",
        "enabled": bool(skill["enabled"]),
        "current_version": skill["current_version"],
        "flagged": bool(version["flagged"]),
        "flag_reason": version["flag_reason"],
        "created_at": skill["created_at"],
        "updated_at": skill["updated_at"],
    }


def get_skill(
    conn: sqlite3.Connection, scope: str | None, skill_id: str, version: int | None
) -> dict[str, Any] | None:
    try:
        skill = _row(conn, scope, skill_id)
    except MemoryRefused:
        return None
    wanted = skill["current_version"] if version is None else version
    try:
        chosen = _version_row(conn, skill_id, wanted)
    except MemoryRefused:
        return None
    view = _summary(skill, chosen)
    view["version"] = wanted
    try:
        plan = _load_plan(chosen)
    except MemoryRefused as exc:
        view["plan"] = None
        view["needs"] = []
        view["problem"] = str(exc)
    else:
        view["plan"] = {
            "params": [p.model_dump() for p in plan.params],
            "phrases": plan.phrases,
            "steps": [
                {"n": i, "tool": s.tool, "line": step_line(i, s)}
                for i, s in enumerate(plan.steps, 1)
            ],
        }
        view["needs"] = tools_of(plan)
    view["versions"] = [
        {
            "version": v["version"],
            "created_at": v["created_at"],
            "change_note": v["change_note"],
            "source_run_id": v["source_run_id"],
            "flagged": bool(v["flagged"]),
        }
        for v in conn.execute(
            "SELECT * FROM skill_versions WHERE skill_id = ? ORDER BY version", (skill_id,)
        )
    ]
    return view


def _page_rows(rows: list[sqlite3.Row], conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out = []
    for skill in rows:
        try:
            version = _version_row(conn, skill["id"], skill["current_version"])
        except MemoryRefused:
            out.append(_damaged_summary(skill))
        else:
            out.append(_summary(skill, version))
    return out


def list_skills(
    conn: sqlite3.Connection, scope: str | None, limit: int, offset: int
) -> dict[str, Any]:
    limit, offset = check_page(limit, offset)
    where, params = _visible(scope)
    rows = conn.execute(
        f"SELECT * FROM skills WHERE {where} ORDER BY seq DESC LIMIT ? OFFSET ?",
        (*params, limit + 1, offset),
    ).fetchall()
    return {
        "skills": _page_rows(rows[:limit], conn),
        "offset": offset,
        "has_more": len(rows) > limit,
    }


def search_skills(
    conn: sqlite3.Connection, scope: str | None, query: str, limit: int, offset: int
) -> dict[str, Any]:
    text = check_query(query)
    limit, offset = check_page(limit, offset)
    match = fts_query(text)
    if match is None:
        return {"skills": [], "offset": offset, "has_more": False}
    where, params = _visible(scope)
    rows = conn.execute(
        "SELECT s.* FROM skills_fts JOIN skills s ON s.seq = skills_fts.rowid"
        f" WHERE skills_fts MATCH ? AND {where}"
        " ORDER BY bm25(skills_fts), s.seq DESC LIMIT ? OFFSET ?",
        (match, *params, limit + 1, offset),
    ).fetchall()
    return {
        "skills": _page_rows(rows[:limit], conn),
        "offset": offset,
        "has_more": len(rows) > limit,
    }


def edit_skill(
    conn: sqlite3.Connection,
    scope: str | None,
    skill_id: str,
    *,
    name: str | None,
    description: str | None,
    defaults: dict[str, str | None] | None,
    phrases: list[str] | None = None,
    change_note: str,
    now: str,
    expect_version: int | None = None,
) -> dict[str, Any]:
    """A new version with different wording, sentences or defaults. Steps never change here.

    `expect_version` guards a confirmation card: if the skill moved on since the card was shown,
    nothing is changed."""
    skill = _row(conn, scope, skill_id)
    if expect_version is not None and skill["current_version"] != expect_version:
        raise MemoryRefused("That skill changed since I asked, so nothing was changed; ask again")
    current = _version_row(conn, skill_id, skill["current_version"])
    plan = _load_plan(current)
    new_name = _name(name) if name is not None else skill["name"]
    new_description = (
        _description(description) if description is not None else current["description"]
    )
    changed = plan.model_dump()
    declared = {p["name"]: p for p in changed["params"]}
    for key, value in (defaults or {}).items():
        if key not in declared:
            raise MemoryRefused(f"This skill has no parameter called {key}")
        if value is not None:
            if len(value) > MAX_PARAM_CHARS:
                raise MemoryRefused("That default is too long")
            privacy.require_storable(value)
        declared[key]["default"] = value
    if phrases is not None:
        changed["phrases"] = [" ".join(p.split()) for p in phrases if p.strip()]
        for phrase in changed["phrases"]:
            privacy.require_storable(phrase)
    try:
        new_plan = SkillPlan.model_validate(changed)
    except ValidationError as exc:
        raise MemoryRefused(f"That can't be saved ({_why(exc)})") from None
    note = privacy.clip(privacy.one_line(change_note), 160)
    if (
        new_name == skill["name"]
        and new_description == current["description"]
        and canonical(new_plan) == canonical(plan)
    ):
        return get_skill(conn, scope, skill_id, None) or {}
    if skill["current_version"] >= MAX_VERSIONS:
        raise MemoryRefused(f"This skill has {MAX_VERSIONS} versions; delete it and save it again")
    version = skill["current_version"] + 1
    try:
        conn.execute(
            "UPDATE skills SET name = ?, name_key = ?, current_version = ?, updated_at = ?"
            " WHERE id = ?",
            (new_name, new_name.casefold(), version, now, skill_id),
        )
    except sqlite3.IntegrityError:
        raise MemoryRefused("You already have a skill with that name") from None
    _insert_version(
        conn,
        skill_id,
        version,
        new_plan,
        new_description,
        note or "Edited by you",
        current["source_run_id"],
        new_name,
        now,
    )
    _index(conn, skill["seq"], new_name, new_description, new_plan)
    compact_index(conn, "skills_fts")
    return get_skill(conn, scope, skill_id, None) or {}


def set_enabled(
    conn: sqlite3.Connection, scope: str | None, skill_id: str, on: bool, now: str
) -> dict[str, Any]:
    _row(conn, scope, skill_id)
    conn.execute(
        "UPDATE skills SET enabled = ?, updated_at = ? WHERE id = ?", (int(on), now, skill_id)
    )
    return get_skill(conn, scope, skill_id, None) or {}


def delete_skill(conn: sqlite3.Connection, scope: str | None, skill_id: str) -> bool:
    check_id(skill_id, "skill")
    where, params = _visible(scope)
    cursor = conn.execute(f"DELETE FROM skills WHERE id = ? AND {where}", (skill_id, *params))
    if cursor.rowcount > 0:
        compact_index(conn, "skills_fts")
    return cursor.rowcount > 0


# ---------------------------------------------------------------- ready to replay


@dataclass(frozen=True)
class Replay:
    skill_id: str
    name: str
    version: int
    plan: SkillPlan
    params: dict[str, str]


def bind_params(plan: SkillPlan, given: dict[str, str]) -> dict[str, str]:
    known = {p.name: p for p in plan.params}
    extra = set(given) - set(known)
    if extra:
        raise MemoryRefused("This skill has an unknown parameter: " + ", ".join(sorted(extra)[:3]))
    bound: dict[str, str] = {}
    for name, param in known.items():
        value = given.get(name, param.default)
        if value is None:
            raise MemoryRefused(f"Give a value for {name} to run this skill")
        if not isinstance(value, str) or len(value) > MAX_PARAM_CHARS:
            raise MemoryRefused(f"The value for {name} is too long (at most {MAX_PARAM_CHARS})")
        privacy.require_storable(value)  # Zoro never types passwords, codes or card numbers.
        bound[name] = value
    return bound


def for_replay(
    conn: sqlite3.Connection, scope: str | None, skill_id: str, given: dict[str, str]
) -> Replay:
    """Everything a replay needs, or MemoryRefused: it exists here, is switched on, its plan is
    intact, its text reads like a skill and not like an order, and its parameters are bound."""
    skill = _row(conn, scope, skill_id)
    if not skill["enabled"]:
        raise MemoryRefused("That skill is switched off")
    try:
        version = _version_row(conn, skill_id, skill["current_version"])
    except MemoryRefused:
        raise MemoryRefused(DAMAGED) from None
    plan = _load_plan(version)
    if version["flagged"] or _prose(
        skill["name"], version["description"], version["change_note"], plan
    ):
        raise MemoryRefused(
            "That skill's text reads like an instruction to me, so I won't run it; edit it first"
        )
    bound = bind_params(plan, given)
    for step in plan.steps:  # Before anything runs: no step may come out too large.
        for value in step.args.values():
            render(value, bound)
    return Replay(skill_id, skill["name"], skill["current_version"], plan, bound)


# ---------------------------------------------------------------- export


def export_skills(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for skill in conn.execute("SELECT * FROM skills ORDER BY seq").fetchall():
        try:
            item = _summary(skill, _version_row(conn, skill["id"], skill["current_version"]))
        except MemoryRefused:
            item = _damaged_summary(skill)
        item["project_id"] = skill["project_id"]
        item["versions"] = []
        for v in conn.execute(
            "SELECT * FROM skill_versions WHERE skill_id = ? ORDER BY version", (skill["id"],)
        ):
            try:
                plan: Any = json.loads(v["plan"])
            except ValueError:
                plan = None
            item["versions"].append(
                {
                    "version": v["version"],
                    "created_at": v["created_at"],
                    "approved_at": v["approved_at"],
                    "change_note": v["change_note"],
                    "source_run_id": v["source_run_id"],
                    "description": v["description"],
                    "flagged": bool(v["flagged"]),
                    "plan": plan,
                }
            )
        out.append(item)
    return out
