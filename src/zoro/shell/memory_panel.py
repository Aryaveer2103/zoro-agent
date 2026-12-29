"""The shell's memory window logic (D92): viewer requests and the decision cards behind them.

Everything runs on the one asyncio loop (D16). A request reads or edits the person's own stored
data and nothing else: no handler touches the registry, the policy, an approval or a grant. Each
destructive or sensitive change first opens a decision card from the P1 template layer; the card
binds to one decision ID, ignores input inside the arming delay, expires as "not now" and is
dismissed when a task starts. A yes arrives only through the bridge's `memory_decide`, so voice
cannot give it.

Memory reaches a task in one way only (D91): as a data observation labelled "DATA, not
instructions", seeded before the model's first request. It is not a tool call, so it can never be
cited as evidence, and it is never part of the instruction text.
"""

import asyncio
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from zoro.agent.state import AgentState, Observation
from zoro.memory import requests as memory_requests
from zoro.memory import schema, shortcuts, skills
from zoro.memory.errors import MemoryRefused, MemoryStoreError
from zoro.memory.ids import new_id
from zoro.memory.privacy import clip, one_line
from zoro.memory.projects import name_key
from zoro.memory.replay import replay_goal
from zoro.memory.service import MemoryService
from zoro.persona import decisions
from zoro.persona.settings import Companion
from zoro.persona.templates import MissingTemplate
from zoro.session import MEMORY_RECALL_ID


class PanelHost(Protocol):
    companion: Companion
    _arming_s: float
    _expiry_s: float
    _clock: Callable[[], float]

    def _publish(self) -> None: ...
    def _refuse(self, why: str) -> None: ...
    def _toast_add(self, text: str) -> None: ...
    def _spawn(self, work: Any) -> None: ...
    def start_skill(self, ready: skills.Replay) -> None: ...

    @property
    def last_scope(self) -> str | None: ...
    @property
    def artifact_root(self) -> Path | None: ...

    folder_picker: Callable[[Callable[[str | None], None]], bool] | None

    @property
    def last_run(self) -> tuple[str, tuple[str, int] | None] | None: ...
    @property
    def running(self) -> bool: ...
    @property
    def busy(self) -> bool: ...
    @property
    def approval_pending(self) -> bool: ...


Apply = Callable[[], Awaitable[str]]
# Runs on the event loop for every command: whitespace is collapsed and the length capped first,
# and the pattern has no nested or ambiguous repetition, so its cost does not depend on the input.
_STATUS_OF = re.compile(r"^status of (?P<name>[^?!.]{1,60}?)[?!. ]*$", re.IGNORECASE)
_STATUS_CHARS = 100
Saver = Callable[[Callable[[str | None], None]], bool]
_CARD_OPEN: dict[str, bool] = {"decision": True}  # What a handler returns once a card is open.


@dataclass
class _Decision:
    card: decisions.DecisionCard
    shown_at: float
    apply: Apply
    expiry: asyncio.TimerHandle


class MemoryPanel:
    def __init__(self, host: PanelHost, log: Any):
        self._host = host
        self._log = log
        self.service: MemoryService | None = None
        self.problem: str | None = "Memory is off"
        self.saver: Saver | None = None  # The window's save dialog, set by the shell app.
        self.remembered: list[dict[str, Any]] = []
        self.project: dict[str, str] | None = None  # The active project: its id and name.
        self.project_ids: dict[str, str] = {}  # name key -> id, for "status of <project>".
        self._offer: skills.SkillDraft | None = None  # A proposal only; nothing is saved.
        self._times = 1  # How often a task of this kind has worked (D179).
        self._spoken: list[shortcuts.Spoken] = []  # The sentences that start a shortcut.
        self._decision: _Decision | None = None
        self.scope: str | None = None  # The active project (6.5); None until one is chosen.
        self._switching = False  # True from the start of a project switch until it is settled.
        self._handlers: dict[str, Callable[[dict[str, Any]], Awaitable[Any]]] = {
            "data.info": self._data_info,
            "data.export": self._data_export,
            "data.wipe": self._data_wipe,
            "runs.list": self._runs_list,
            "runs.search": self._runs_search,
            "runs.get": self._runs_get,
            "runs.note": self._runs_note,
            "runs.delete": self._runs_delete,
            "mem.list": self._mem_list,
            "mem.search": self._mem_search,
            "mem.get": self._mem_get,
            "mem.add": self._mem_add,
            "mem.edit": self._mem_edit,
            "mem.confirm": self._mem_confirm,
            "mem.delete": self._mem_delete,
            "skill.list": self._skill_list,
            "skill.search": self._skill_search,
            "skill.get": self._skill_get,
            "skill.edit": self._skill_edit,
            "skill.enable": self._skill_enable,
            "skill.delete": self._skill_delete,
            "skill.run": self._skill_run,
            "skill.review": self._review_lesson,
            "skill.propose": self._skill_propose,
            "skill.dismiss": self._skill_dismiss,
            "note.list": self._note_list,
            "note.add": self._note_add,
            "note.edit": self._note_edit,
            "note.delete": self._note_delete,
            "correct": self._correct,
            "project.list": self._project_list,
            "project.get": self._project_get,
            "project.create": self._project_create,
            "project.edit": self._project_edit,
            "project.switch": self._project_switch,
            "project.status": self._project_status,
            "project.folder.add": self._folder_add,
            "project.folder.remove": self._folder_remove,
            "project.delete": self._project_delete,
        }

    # ------------------------------------------------------------------ lifecycle

    @property
    def switching(self) -> bool:
        """A project switch is in progress: no task may be admitted until it is settled."""
        return self._switching

    def attach(self, service: MemoryService | None, problem: str | None) -> None:
        self.service = service
        self.problem = None if service is not None else (problem or "Memory is off")

    async def load(self) -> None:
        """Restore the active project (if it still exists), then read what Zoro may say it
        remembers there. Awaited by the shell before it reports ready."""
        service = self.service
        if service is not None:
            try:
                self.scope = await service.active_project()
                self.project = await self._project_summary(self.scope)
                if self.project is None:
                    self.scope = None
            except (MemoryStoreError, MemoryRefused):
                self.scope, self.project = None, None
        await self.refresh()

    async def _project_summary(self, project_id: str | None) -> dict[str, str] | None:
        service = self.service
        if service is None or project_id is None:
            return None
        found = await service.get_project(project_id)
        return {"id": found["id"], "name": found["name"]} if found else None

    async def refresh(self) -> None:
        """Re-read what Zoro may say it remembers (usable, clean, in scope) for the home screen,
        and the project names the shell recognises in "status of <project>"."""
        service = self.service
        if service is None:
            self.remembered, self.project_ids, self._spoken = [], {}, []
        else:
            try:
                self._spoken = await service.phrases(self.scope)
                self.remembered = await service.remembered(self.scope)
                self.project_ids = await service.project_names()
                if self.scope is not None:
                    self.project = await self._project_summary(self.scope)
                    if self.project is None:
                        self.scope = None
            except (MemoryStoreError, MemoryRefused):
                self.remembered, self.project_ids = [], {}
        self._host._publish()

    def view(self) -> dict[str, Any]:
        card = None
        if self._decision is not None:
            card = {**self._decision.card.view(), "arming_ms": round(self._host._arming_s * 1000)}
        return {
            "on": self.service is not None,
            "problem": self.problem,
            "decision": card,
            "remembered": self.remembered,
            "project": self.project,
            "offer": (
                {
                    "name": self._offer.name,
                    "steps": list(self._offer.summary),
                    "tools": list(self._offer.tools),
                    "times": self._times,
                    "phrases": list(self._offer.plan.phrases),
                }
                if self._offer is not None
                else None
            ),
        }

    # ------------------------------------------------------------------ after a task

    def offer_skill(self, state: AgentState) -> None:
        """After a successful multi-step task: offer (never save) to remember the procedure."""
        self._offer, self._times = None, 1
        if self.service is None:
            return
        kind = self.service.kind
        if kind is not None and kind.draft.source_run_id == state.task_id:
            self._offer, self._times = kind.draft, kind.times

    def offer_lesson(self, draft: skills.SkillDraft) -> None:
        self._offer = draft
        self._host._publish()

    def shortcut(self, command: str) -> tuple[shortcuts.Spoken, dict[str, str]] | None:
        """The saved shortcut that this whole sentence names. Reads only what is in memory."""
        return shortcuts.match(command, self._spoken) if self.service is not None else None

    async def ready_shortcut(
        self, found: tuple[shortcuts.Spoken, dict[str, str]], scope: str | None
    ) -> skills.Replay | None:
        """Its steps, if they are still the ones that the sentence stood for."""
        try:
            ready = await self._svc().skill_for_replay(found[0].skill_id, found[1], scope)
        except (MemoryStoreError, MemoryRefused):
            return None
        return ready if ready.version == found[0].version else None

    def clear_offer(self) -> None:
        self._offer = None

    # ------------------------------------------------------------------ into a task

    async def seed(self, state: AgentState, scope: str | None) -> None:
        """Put usable memory in the task's data channel, or nothing. `scope` is the project the
        task was admitted under; it is never re-read. Never raises: a task that cannot read memory
        simply runs without it."""
        service = self.service
        if service is None:
            return
        try:
            recall = await service.recall(state.goal, scope)
        except (MemoryStoreError, MemoryRefused):
            self._log.add("memory", "Memory could not be read; this task runs without it")
            return
        if recall.items or recall.notes:
            state.observations.append(
                Observation(call_id=MEMORY_RECALL_ID, tool="memory.recall", data=recall.as_data())
            )

    # ------------------------------------------------------------------ "status of <project>"

    def status_target(self, command: str) -> tuple[str, str] | None:
        """(project ID, name) if the command is "status of <a project that exists>"; otherwise
        None and the command goes to the model as usual. Uses only the in-memory name list."""
        if self.service is None:
            return None
        if len(command) > 4 * _STATUS_CHARS:
            return None
        text = " ".join(command.split())
        if len(text) > _STATUS_CHARS:
            return None
        match = _STATUS_OF.match(text)
        if match is None:
            return None
        found = self.project_ids.get(name_key(match["name"]))
        return (found, match["name"].strip()) if found else None

    async def status_answer(self, project_id: str) -> tuple[str, str]:
        """(project name, Markdown) from that project's own records. Never another project's,
        and never the notes that belong to no project."""
        status = await self._svc().project_status(project_id)
        lines = [f"**{status['name']}**"]
        if status["description"]:
            lines.append(status["description"])
        counts = status["counts"]
        lines.append(
            f"{counts['memories']} remembered, {counts['skills']} skills, {counts['runs']} tasks "
            f"in its history, {counts['folders']} folders noted."
        )
        if status["memories"]:
            lines += ["", "**What I remember**"]
            lines += [f"- {m['text']} ({m['by']}, {m['date']})" for m in status["memories"]]
        if status["skills"]:
            lines += ["", "**Skills**"]
            lines += [
                f"- {s['name']} (v{s['version']}{'' if s['enabled'] else ', switched off'})"
                for s in status["skills"]
            ]
        if status["runs"]:
            lines += ["", "**Recent tasks**"]
            lines += [f"- {r['goal']} — {r['status']}, {r['when'][:10]}" for r in status["runs"]]
        if status["folders"]:
            lines += ["", "**Folders** (notes only; I can't open one unless you let me read it)"]
            lines += [f"- {f['path']}" for f in status["folders"]]
        return status["name"], "\n".join(lines)

    # ------------------------------------------------------------------ requests

    async def request(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        """One validated request from the window: {"ok": True, "data": ...}, {"ok": True,
        "decision": True} when a card was opened, or {"ok": False, "error": text}."""
        # The bridge already parsed this; parsing again fills the defaults and means the core
        # never trusts a caller (a test, another front end) to have validated.
        try:
            action, params = memory_requests.parse(action, params)
        except ValueError:
            return {"ok": False, "error": "That request was not valid"}
        handler = self._handlers.get(action)
        if handler is None:
            return {"ok": False, "error": "That request was not valid"}
        if self.service is None:
            return {"ok": False, "error": self.problem or "Memory is off"}
        try:
            data = await handler(params)
        except (MemoryRefused, MemoryStoreError) as exc:
            return {"ok": False, "error": str(exc)}
        if data is _CARD_OPEN:
            return {"ok": True, "decision": True}
        return {"ok": True, "data": data}

    # ------------------------------------------------------------------ decisions

    def _open(
        self, kind: str, facts: list[tuple[str, str]], slots: dict[str, Any], apply: Apply
    ) -> dict[str, bool]:
        host = self._host
        if host.busy or host.approval_pending:
            raise MemoryRefused("Do that between tasks")
        try:
            card = decisions.build(kind, host.companion, new_id(), facts, **slots)
        except MissingTemplate:
            self._log.add("refused", f"No card is registered for {kind}; nothing changed")
            raise MemoryRefused("I don't have a card for that, so I won't do it") from None
        self.dismiss("replaced by a newer question")
        loop = asyncio.get_running_loop()
        expiry = loop.call_later(host._expiry_s, self._expired, card.decision_id)
        self._decision = _Decision(card, host._clock(), apply, expiry)
        self._log.add("question shown", kind)
        host._publish()
        return _CARD_OPEN

    def ask(
        self, kind: str, facts: list[tuple[str, str]], slots: dict[str, Any], apply: Apply
    ) -> dict[str, bool]:
        """Open a decision card for a change another panel wants to make (Phase 7). The card, its
        arming delay, its expiry and the click-only answer are this panel's, unchanged."""
        return self._open(kind, facts, slots, apply)

    def _expired(self, decision_id: str) -> None:
        current = self._decision
        if current is not None and current.card.decision_id == decision_id:
            self._close(current)
            self._log.add("question closed", "expired after 10 minutes; nothing changed")
            self._host._publish()

    def _close(self, current: _Decision) -> None:
        current.expiry.cancel()
        if self._decision is current:
            self._decision = None

    def dismiss(self, why: str) -> None:
        current = self._decision
        if current is None:
            return
        self._close(current)
        self._log.add("question closed", f"{why}; nothing changed")
        self._host._publish()

    def decide(self, decision_id: str, yes: bool) -> None:
        current = self._decision
        if current is None or decision_id != current.card.decision_id:
            self._log.add("rejected", "answer: no open question with that ID; nothing changed")
            return
        if self._host._clock() - current.shown_at < self._host._arming_s:
            self._log.add("ignored", "answer within 600 ms of the card appearing")
            return
        self._close(current)
        self._log.add("question answered", f"{'yes' if yes else 'not now'}: {current.card.kind}")
        if yes:
            self._host._spawn(self._apply(current))
        self._host._publish()

    async def _apply(self, current: _Decision) -> None:
        host = self._host
        try:
            done = await current.apply()
        except (MemoryRefused, MemoryStoreError) as exc:
            host._refuse(str(exc))
        else:
            host._toast_add(done)
        await self.refresh()

    # ------------------------------------------------------------------ handlers: history (6.1)

    def _svc(self) -> MemoryService:
        assert self.service is not None
        return self.service

    async def _data_info(self, params: dict[str, Any]) -> dict[str, Any]:
        service = self._svc()
        return {
            "schema_version": service.schema_version,
            "counts": await service.counts(),
            "limits": {
                "runs": schema.MAX_RUNS,
                "memories": schema.MAX_MEMORIES,
                "memory_chars": schema.MAX_MEMORY_CHARS,
            },
        }

    async def _runs_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().list_runs(self.scope, before=params["before"])

    async def _runs_search(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().search_runs(params["query"], self.scope, offset=params["offset"])

    async def _runs_get(self, params: dict[str, Any]) -> dict[str, Any]:
        run = await self._svc().get_run(params["id"], self.scope)
        if run is None:
            raise MemoryRefused("That run is not in the history")
        return run

    async def _runs_note(self, params: dict[str, Any]) -> dict[str, Any]:
        if not await self._svc().set_run_note(params["id"], params["note"], self.scope):
            raise MemoryRefused("That run is not in the history")
        return {}

    async def _runs_delete(self, params: dict[str, Any]) -> dict[str, bool]:
        service, run_id, scope = self._svc(), params["id"], self.scope
        run = await service.get_run(run_id, scope)
        if run is None:
            raise MemoryRefused("That run is not in the history")
        facts = [
            ("Run", clip(run["goal"], 200)),
            ("When", run["finished_at"]),
            ("What happens", "Removes this run, its steps and its search text from this computer."),
        ]

        async def apply() -> str:
            if not await service.delete_run(run_id, scope):
                raise MemoryRefused("That run is already gone")
            return "Deleted that run from your history"

        return self._open("run.delete", facts, {}, apply)

    # ------------------------------------------------------------------ handlers: memory (6.2)

    async def _mem_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().list_memories(
            self.scope, state=params["state"], offset=params["offset"]
        )

    async def _mem_search(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().search_memories(
            params["query"], self.scope, state=params["state"], offset=params["offset"]
        )

    async def _mem_get(self, params: dict[str, Any]) -> dict[str, Any]:
        item = await self._svc().get_memory(
            params["id"], self.scope, revisions_offset=params["rev_offset"]
        )
        if item is None:
            raise MemoryRefused("That item is not in memory")
        return item

    async def _mem_add(self, params: dict[str, Any]) -> dict[str, Any]:
        made = await self._svc().add_memory(params["content"], params["kind"], self.scope)
        await self.refresh()
        return made

    async def _mem_edit(self, params: dict[str, Any]) -> dict[str, Any]:
        edited = await self._svc().edit_memory(params["id"], params["content"], self.scope)
        await self.refresh()
        return edited

    async def _mem_confirm(self, params: dict[str, Any]) -> dict[str, bool]:
        service, memory_id, scope = self._svc(), params["id"], self.scope
        item = await service.get_memory(memory_id, scope)
        if item is None:
            raise MemoryRefused("That item is not in memory")
        if item["confidence"] != "inferred":
            raise MemoryRefused("That one is already yours; there is nothing to confirm")
        if item["status"] == "held_back":
            raise MemoryRefused("I'm holding that back because it reads like an instruction")
        if item["confirmed"]:
            raise MemoryRefused("That is already confirmed")
        facts = [
            ("Memory", item["content"]),
            ("Where from", item["source"]["ref"]),
            ("Date", item["created_at"][:10]),
            (
                "What happens",
                "It can be used as a fact about you in later tasks, labelled as data. "
                "It never grants a permission.",
            ),
        ]
        expected = item["hash"]

        async def apply() -> str:
            await service.confirm_memory(memory_id, expected, scope)
            return "Kept. I'll use that from now on"

        return self._open("memory.confirm", facts, {"kind": item["kind"]}, apply)

    async def _mem_delete(self, params: dict[str, Any]) -> dict[str, bool]:
        service, memory_id, scope = self._svc(), params["id"], self.scope
        item = await service.get_memory(memory_id, scope)
        if item is None:
            raise MemoryRefused("That item is not in memory")
        facts = [
            ("Memory", item["content"]),
            ("Where from", item["source"]["ref"]),
            (
                "What happens",
                "Removes this item, its earlier wordings and its search text from this computer.",
            ),
        ]

        async def apply() -> str:
            if not await service.delete_memory(memory_id, scope):
                raise MemoryRefused("That item is already gone")
            return "Deleted that from memory"

        return self._open("memory.delete", facts, {"kind": item["kind"]}, apply)

    # ------------------------------------------------------------------ handlers: skills (6.3)

    async def _skill_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().list_skills(self.scope, offset=params["offset"])

    async def _skill_search(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().search_skills(params["query"], self.scope, offset=params["offset"])

    async def _skill_get(self, params: dict[str, Any]) -> dict[str, Any]:
        found = await self._svc().get_skill(params["id"], self.scope, version=params["version"])
        if found is None:
            raise MemoryRefused("That skill is not in your skills")
        return found

    async def _note_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().app_notes()

    async def _note_add(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().add_app_note(params["app"], params["note"])

    async def _note_edit(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().edit_app_note(params["id"], params["note"])

    async def _note_delete(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"deleted": await self._svc().delete_app_note(params["id"])}

    async def _skill_edit(self, params: dict[str, Any]) -> dict[str, Any]:
        edited = await self._svc().edit_skill(
            params["id"],
            name=params["name"],
            description=params["description"],
            defaults=params["defaults"],
            phrases=params["phrases"],
            change_note=params["change_note"],
            project_id=self.scope,
        )
        self._spoken = await self._svc().phrases(self.scope)
        return edited

    async def _skill_enable(self, params: dict[str, Any]) -> dict[str, Any]:
        changed = await self._svc().set_skill_enabled(params["id"], params["on"], self.scope)
        self._spoken = await self._svc().phrases(self.scope)
        return changed

    async def _skill_delete(self, params: dict[str, Any]) -> dict[str, bool]:
        service, skill_id, scope = self._svc(), params["id"], self.scope
        found = await service.get_skill(skill_id, scope)
        if found is None:
            raise MemoryRefused("That skill is not in your skills")
        facts = [
            ("Skill", found["name"]),
            (
                "What happens",
                "Removes this skill, all its versions and its search text from this computer. "
                "Past runs stay in your history.",
            ),
        ]

        async def apply() -> str:
            if not await service.delete_skill(skill_id, scope):
                raise MemoryRefused("That skill is already gone")
            self._spoken = await service.phrases(self.scope)
            return "Deleted that skill"

        return self._open("skill.delete", facts, {"versions": len(found["versions"])}, apply)

    async def _skill_run(self, params: dict[str, Any]) -> dict[str, Any]:
        """Start a replay. The person pressed Run; the skill adds no permission: the runtime asks
        before every write, exactly as it does for any task."""
        if self._switching:
            raise MemoryRefused("Switching project; try again in a moment")
        scope = self.scope
        ready = await self._svc().skill_for_replay(params["id"], params["params"], scope)
        if self._switching or self.scope != scope:
            raise MemoryRefused("The project changed while I got that ready; run it again")
        self._host.start_skill(ready)
        return {"started": True, "goal": replay_goal(ready)}

    async def _skill_dismiss(self, params: dict[str, Any]) -> dict[str, Any]:
        self._offer = None
        self._host._publish()
        return {}

    async def _review_lesson(self, params: dict[str, Any]) -> dict[str, bool]:
        from dataclasses import replace

        draft = self._offer
        if (
            draft is None
            or draft.source_run_id is not None
            or params["count"] > len(draft.plan.steps)
        ):
            raise MemoryRefused("Demonstrate those steps again first")
        steps = draft.plan.steps[: params["count"]]
        used = {step.args.get("text") for step in steps if step.tool == "browser.type"}
        plan = skills.SkillPlan(
            steps=steps, params=[p for p in draft.plan.params if "{" + p.name + "}" in used]
        )
        self._offer = replace(
            draft,
            name=skills.exact_name(params["name"]),
            plan=plan,
            tools=tuple(skills.tools_of(plan)),
            summary=draft.summary[: len(steps)],
        )
        return await self._skill_propose({})

    async def _skill_propose(self, params: dict[str, Any]) -> dict[str, bool]:
        """The person asked to review the offer: show exactly what would be saved."""
        service, draft, scope = self._svc(), self._offer, self.scope
        if draft is None:
            raise MemoryRefused("There is nothing to save right now")
        name = skills.exact_name(draft.name)
        steps = "\n".join(draft.summary)
        if len(steps) > skills.MAX_CARD_STEPS_CHARS:
            raise MemoryRefused(
                "These steps are too long for me to show you in full, so I won't offer to save them"
            )
        if await service.skill_name_taken(name, scope):
            raise MemoryRefused(
                f"You already have a skill called “{one_line(name)[:40]}”; rename or delete it "
                "first, then I can offer this one again"
            )
        said = "\n".join(draft.plan.phrases)
        facts = [
            ("Skill", name),
            ("Steps", steps),
            ("Starts when you say", said or "nothing yet: run it under Skills"),
            ("Needs", ", ".join(draft.tools)),
            (
                "Replay",
                "Each replay looks at the page again, finds every target again, checks each "
                "result and asks before every write. If anything changed it stops there and your "
                "chosen model goes on. A skill grants no permission.",
            ),
            (
                "What happens",
                "Saves these steps on this computer as a skill you can read, edit, switch off "
                "or delete. Nothing runs now.",
            ),
        ]

        async def apply() -> str:
            # Exactly the name and steps on the card, once. A name taken since is a refusal;
            # nothing is renamed and nothing else is saved.
            await service.save_skill(draft, name, "", scope)
            self._offer = None
            self._spoken = await service.phrases(self.scope)
            return f"Saved the skill “{one_line(name)[:40]}”. It is under Skills"

        return self._open("skill.save", facts, {"steps": len(draft.summary)}, apply)

    # ------------------------------------------------------------------ handlers: corrections (6.4)

    async def _correct(self, params: dict[str, Any]) -> dict[str, bool]:
        """ "No, put invoices in Finance." Read into one exact change, shown on a card. Nothing is
        stored, edited or re-run until the person answers Go ahead."""
        last = self._host.last_run
        if last is None:
            raise MemoryRefused(
                "Correct me right after a task finishes, while it is still the last one"
            )
        run_id, skill = last
        service, scope = self._svc(), self.scope
        if self._host.last_scope != scope:
            raise MemoryRefused("That task ran in another project; switch back to correct it")
        proposal = await service.propose_correction(
            params["text"], run_id=run_id, skill=skill, project_id=scope
        )

        async def apply() -> str:
            done = await service.apply_correction(proposal, scope)
            if proposal.kind == "skill":
                return f"Saved the skill as version {done.get('current_version', '')}"
            return "Kept that correction"

        if proposal.kind == "skill":
            return self._open(
                "correction.skill", proposal.facts(), {"param": proposal.param or ""}, apply
            )
        return self._open("correction.memory", proposal.facts(), {"kind": proposal.mem_kind}, apply)

    # ------------------------------------------------------------------ handlers: projects (6.5)

    async def _project_list(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"projects": await self._svc().list_projects(), "active": self.scope}

    async def _project_get(self, params: dict[str, Any]) -> dict[str, Any]:
        found = await self._svc().get_project(params["id"])
        if found is None:
            raise MemoryRefused("That project is not in your projects")
        return found

    async def _project_create(self, params: dict[str, Any]) -> dict[str, Any]:
        made = await self._svc().create_project(params["name"], params["description"])
        await self.refresh()
        return made

    async def _project_edit(self, params: dict[str, Any]) -> dict[str, Any]:
        edited = await self._svc().edit_project(
            params["id"], name=params["name"], description=params["description"]
        )
        await self.refresh()
        return edited

    async def _project_switch(self, params: dict[str, Any]) -> dict[str, Any]:
        """Choose the scope for what follows. Not a permission: it only picks which stored data
        is read, shown and written. It changes nothing while a task is running."""
        host = self._host
        if host.busy or host.approval_pending or self._switching:
            raise MemoryRefused("Switch projects between tasks")
        target = params["id"]
        # From here until the new scope is in place no task is admitted (the shell checks
        # `switching`), so no task can start under one project and be filed under the other.
        self._switching = True
        try:
            await self._svc().set_active_project(target)  # Refuses an unknown project first.
            project = await self._project_summary(target)
        except BaseException:
            # A running job finishes even when cancelled: re-read what is actually stored.
            self._host._spawn(self._resync())
            raise
        self.scope, self.project = target, project
        self._switching = False
        self.dismiss("the project changed")
        self._offer = None
        await self.refresh()
        return {"project": self.project}

    async def _resync(self) -> None:
        try:
            await self.load()
        finally:
            self._switching = False

    async def _project_status(self, params: dict[str, Any]) -> dict[str, Any]:
        return await self._svc().project_status(params["id"])

    async def _folder_add(self, params: dict[str, Any]) -> dict[str, Any]:
        """The system folder dialog opens; the folder chosen there is noted with the project as
        text. It is never opened here and never becomes a read or write grant."""
        project_id = params["id"]
        if await self._svc().get_project(project_id) is None:
            raise MemoryRefused("That project is not in your projects")
        picker = self._host.folder_picker
        if picker is None:
            raise MemoryRefused("The folder dialog is unavailable")
        loop = asyncio.get_running_loop()

        def chosen(path: str | None) -> None:
            if path is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self._folder_chosen, project_id, path)

        if not picker(chosen):
            raise MemoryRefused("The folder dialog is unavailable")
        return {"waiting": True}

    def _folder_chosen(self, project_id: str, path: str) -> None:
        self._host._spawn(self._note_folder(project_id, path))

    async def _note_folder(self, project_id: str, path: str) -> None:
        try:
            await self._svc().add_project_folder(project_id, path)
        except (MemoryRefused, MemoryStoreError) as exc:
            self._host._refuse(str(exc))
        else:
            self._host._toast_add(
                "Noted with the project. That is a note, not access: to let me read a folder, "
                "use Let Zoro read a folder"
            )
        await self.refresh()

    async def _folder_remove(self, params: dict[str, Any]) -> dict[str, Any]:
        if not await self._svc().remove_project_folder(params["id"], params["folder_id"]):
            raise MemoryRefused("That folder is not noted with this project")
        return {}

    async def _project_delete(self, params: dict[str, Any]) -> dict[str, bool]:
        service, project_id = self._svc(), params["id"]
        found = await service.get_project(project_id)
        if found is None:
            raise MemoryRefused("That project is not in your projects")
        counts = found["counts"]
        facts = [
            ("Project", found["name"]),
            (
                "What happens",
                "Deletes the project, its folder notes and everything scoped to it: its memories, "
                "skills, runs and their search text. Items that belong to no project are "
                "untouched. Folders on disk are not touched.",
            ),
        ]
        slots = {"memories": counts["memories"], "skills": counts["skills"], "runs": counts["runs"]}

        async def apply() -> str:
            await service.delete_project(project_id)
            if self.scope == project_id:
                self.scope, self.project = None, None
            return "Deleted that project and what it held"

        return self._open("project.delete", facts, slots, apply)

    # ------------------------------------------------------------------ handlers: your data

    async def _data_wipe(self, params: dict[str, Any]) -> dict[str, bool]:
        service = self._svc()
        counts = await service.counts()
        facts = [
            (
                "What happens",
                "Deletes all history, memory, skills and projects, their search text, the "
                "file's free space and the saved copy of each past task (its goal and page "
                "text). It can't be undone. Export first to keep a copy.",
            )
        ]
        slots = {
            "memories": counts["memories"],
            "skills": counts.get("skills", 0),
            "runs": counts["runs"],
            "projects": counts.get("projects", 0),
        }

        async def apply() -> str:
            try:
                done = await service.wipe(self._host.artifact_root)
            finally:
                self.scope, self.project, self.project_ids = None, None, {}
            left = done["artifact_items_left"]
            if left:
                raise MemoryRefused(
                    f"My memory is wiped, but {left} saved task file{'s' if left != 1 else ''} "
                    "could not be deleted; delete the folders in Zoro's artifacts folder yourself"
                )
            return "Everything I kept has been deleted"

        return self._open("data.wipe", facts, slots, apply)

    async def _data_export(self, params: dict[str, Any]) -> dict[str, Any]:
        """The system save dialog opens; the person's choice there is the confirmation."""
        if self.saver is None:
            raise MemoryRefused("Saving a file isn't available here")
        loop = asyncio.get_running_loop()

        def chosen(path: str | None) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._exported, path)

        if not self.saver(chosen):
            raise MemoryRefused("The save dialog is unavailable")
        return {"waiting": True}

    def _exported(self, path: str | None) -> None:
        if path is not None:
            self._host._spawn(self._write_export(path))

    async def _write_export(self, path: str) -> None:
        service = self.service
        if service is None:
            return
        try:
            await service.export_to(Path(path))
        except (MemoryRefused, MemoryStoreError) as exc:
            self._host._refuse(str(exc))
        except OSError:
            self._host._refuse("The file could not be written")
        else:
            self._host._toast_add("Exported everything I keep to the file you chose")
