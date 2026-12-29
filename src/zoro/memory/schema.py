"""The store's versioned schema (D88). One migration per Phase 6 step; each runs in one transaction
and is recorded in `schema_history`. There is no downgrade: a file written by a newer Zoro is
refused, untouched. Statements are fixed text, never built from stored or model-chosen values."""

from typing import NamedTuple

# "ZORO" as a big-endian integer: stamped on the file so another application's SQLite file is
# never opened, migrated or written by mistake.
APPLICATION_ID = 0x5A4F524F

# Caps shared by the store and the viewer (6.1). Sizes are characters of text.
MAX_QUERY_CHARS = 200
MAX_QUERY_TERMS = 12
PAGE_SIZE = 25  # The most rows any list or search returns at once.
MAX_OFFSET = 5000
MAX_RUNS = 2000  # Oldest runs are removed first; the viewer says so.
MAX_STEPS = 60
MAX_GOAL_CHARS = 2000
MAX_ANSWER_CHARS = 4000
MAX_SUMMARY_CHARS = 400
MAX_NOTE_CHARS = 500
MAX_STEPS_TEXT_CHARS = 6000  # What the full-text index keeps from a run's steps.
DEFAULT_QUEUE = 64
# 6.2: profile memory.
MAX_MEMORY_CHARS = 300
MAX_MEMORIES = 500
MAX_REVISIONS = 20  # Earlier wordings kept per memory; the edit past it is refused, never pruned.
REVISION_PAGE = 10  # The most earlier wordings any one response carries.
MAX_SOURCE_CHARS = 200
MAX_EXCERPT_CHARS = 300
RECALL_ITEMS = 6  # The most memories one task's context may carry,
RECALL_BYTES = 1200  # and the most bytes of them (whole items only).
REMEMBERED_ITEMS = 5  # The most the home screen lists.
# 6.3: learned skills.
MAX_SKILLS = 100
# 6.5: projects.
MAX_PROJECTS = 50


class Migration(NamedTuple):
    version: int
    description: str
    statements: tuple[str, ...]


_V1 = Migration(
    1,
    "store and history: meta, runs, steps and the run full-text index",
    (
        "CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
        "CREATE TABLE schema_history(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL,"
        " description TEXT NOT NULL)",
        # seq is the stable integer key the full-text rows hang from; VACUUM keeps it.
        "CREATE TABLE runs("
        " seq INTEGER PRIMARY KEY,"
        " id TEXT NOT NULL UNIQUE,"
        " project_id TEXT,"
        " goal TEXT NOT NULL,"
        " status TEXT NOT NULL,"
        " verification TEXT,"
        " failure_code TEXT,"
        " final_result TEXT,"
        " note TEXT NOT NULL DEFAULT '',"
        " started_at TEXT NOT NULL,"
        " finished_at TEXT NOT NULL,"
        " elapsed_ms REAL NOT NULL DEFAULT 0,"
        " human_wait_ms REAL NOT NULL DEFAULT 0,"
        " model_calls INTEGER NOT NULL DEFAULT 0,"
        " tool_count INTEGER NOT NULL DEFAULT 0)",
        "CREATE INDEX runs_scope ON runs(project_id, seq)",
        "CREATE TABLE steps("
        " run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,"
        " ordinal INTEGER NOT NULL,"
        " call_id TEXT NOT NULL,"
        " tool TEXT NOT NULL,"
        " status TEXT NOT NULL,"
        " args_summary TEXT NOT NULL DEFAULT '',"
        " result_summary TEXT NOT NULL DEFAULT '',"
        " elapsed_ms REAL NOT NULL DEFAULT 0,"
        " cited INTEGER NOT NULL DEFAULT 0,"
        " PRIMARY KEY(run_id, ordinal)) WITHOUT ROWID",
        "CREATE VIRTUAL TABLE runs_fts USING fts5("
        " goal, answer, steps, note, tokenize='unicode61 remove_diacritics 2')",
        # A deleted run takes its search row with it, whoever deletes it.
        "CREATE TRIGGER runs_fts_gone AFTER DELETE ON runs"
        " BEGIN DELETE FROM runs_fts WHERE rowid = old.seq; END",
    ),
)

_V2 = Migration(
    2,
    "profile memory: memories, their earlier values and the memory full-text index",
    (
        "CREATE TABLE memories("
        " seq INTEGER PRIMARY KEY,"
        " id TEXT NOT NULL UNIQUE,"
        " project_id TEXT,"
        " kind TEXT NOT NULL CHECK(kind IN ('fact', 'preference')),"
        " topic TEXT,"
        " content TEXT NOT NULL CHECK(length(content) BETWEEN 1 AND 300),"
        " confidence TEXT NOT NULL CHECK(confidence IN ('stated', 'inferred')),"
        # An inference is usable only once confirmed_at is set; a stated memory never has one.
        " confirmed_at TEXT,"
        " source_kind TEXT NOT NULL"
        " CHECK(source_kind IN ('viewer', 'run', 'message', 'correction')),"
        " source_run_id TEXT,"
        " source_ref TEXT NOT NULL,"
        " source_excerpt TEXT NOT NULL DEFAULT '',"
        " created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL,"
        " edits INTEGER NOT NULL DEFAULT 0,"
        " flagged INTEGER NOT NULL DEFAULT 0 CHECK(flagged IN (0, 1)),"
        " flag_reason TEXT,"
        " CHECK(confidence = 'inferred' OR confirmed_at IS NULL))",
        "CREATE INDEX memories_scope ON memories(project_id, seq)",
        "CREATE TABLE memory_revisions("
        " memory_id TEXT NOT NULL REFERENCES memories(id) ON DELETE CASCADE,"
        " revision INTEGER NOT NULL,"
        " changed_at TEXT NOT NULL,"
        " content TEXT NOT NULL,"
        " confidence TEXT NOT NULL,"
        " source_kind TEXT NOT NULL,"
        " source_ref TEXT NOT NULL,"
        " reason TEXT NOT NULL,"
        " PRIMARY KEY(memory_id, revision)) WITHOUT ROWID",
        "CREATE VIRTUAL TABLE memories_fts USING fts5("
        " content, source, tokenize='unicode61 remove_diacritics 2')",
        "CREATE TRIGGER memories_fts_gone AFTER DELETE ON memories"
        " BEGIN DELETE FROM memories_fts WHERE rowid = old.seq; END",
    ),
)

_V3 = Migration(
    3,
    "learned skills: skills, their versions, the skill full-text index and runs' skill identity",
    (
        "CREATE TABLE skills("
        " seq INTEGER PRIMARY KEY,"
        " id TEXT NOT NULL UNIQUE,"
        " project_id TEXT,"
        " name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 60),"
        " name_key TEXT NOT NULL,"
        " enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),"
        " current_version INTEGER NOT NULL,"
        " created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)",
        # One name per project; the empty string stands for "no project" (NULLs are all distinct).
        "CREATE UNIQUE INDEX skills_name ON skills(coalesce(project_id, ''), name_key)",
        "CREATE INDEX skills_scope ON skills(project_id, seq)",
        # A version is the plan as approved: steps, parameters, hash. Data, never authority.
        "CREATE TABLE skill_versions("
        " skill_id TEXT NOT NULL REFERENCES skills(id) ON DELETE CASCADE,"
        " version INTEGER NOT NULL,"
        " plan TEXT NOT NULL,"
        " plan_sha256 TEXT NOT NULL,"
        " description TEXT NOT NULL DEFAULT '',"
        " change_note TEXT NOT NULL DEFAULT '',"
        " source_run_id TEXT,"
        " created_at TEXT NOT NULL,"
        " approved_at TEXT NOT NULL,"
        " flagged INTEGER NOT NULL DEFAULT 0 CHECK(flagged IN (0, 1)),"
        " flag_reason TEXT,"
        " PRIMARY KEY(skill_id, version)) WITHOUT ROWID",
        "CREATE VIRTUAL TABLE skills_fts USING fts5("
        " name, description, steps, tokenize='unicode61 remove_diacritics 2')",
        "CREATE TRIGGER skills_fts_gone AFTER DELETE ON skills"
        " BEGIN DELETE FROM skills_fts WHERE rowid = old.seq; END",
        "ALTER TABLE runs ADD COLUMN skill_id TEXT",
        "ALTER TABLE runs ADD COLUMN skill_version INTEGER",
    ),
)

_V4 = Migration(
    4,
    "adaptation: bounded per-run measurements for the later repeated-task comparison",
    (
        # Numbers, enumerated codes and hashes only; a row goes with its run.
        "CREATE TABLE run_metrics("
        " run_id TEXT PRIMARY KEY REFERENCES runs(id) ON DELETE CASCADE,"
        " project_id TEXT,"
        " kind TEXT NOT NULL CHECK(kind IN ('task', 'skill')),"
        " skill_id TEXT,"
        " skill_version INTEGER,"
        " repeat_key TEXT NOT NULL CHECK(length(repeat_key) = 16),"
        " outcome TEXT NOT NULL CHECK(outcome IN ('success', 'failure', 'cancelled', 'timeout')),"
        " failure_code TEXT CHECK(failure_code IS NULL OR length(failure_code) <= 40),"
        " model_calls INTEGER NOT NULL,"
        " decision_turns INTEGER NOT NULL,"
        " tool_calls INTEGER NOT NULL,"
        " elapsed_ms REAL NOT NULL,"
        " human_wait_ms REAL NOT NULL,"
        " machine_ms REAL NOT NULL,"
        " input_tokens INTEGER,"
        " output_tokens INTEGER,"
        " cost_usd REAL,"
        " memory_items INTEGER NOT NULL DEFAULT 0,"
        " memory_bytes INTEGER NOT NULL DEFAULT 0,"
        " created_at TEXT NOT NULL)",
        "CREATE INDEX run_metrics_repeat ON run_metrics(repeat_key, created_at)",
    ),
)

_V5 = Migration(
    5,
    "projects: named scopes and their folder notes (a note is never access)",
    (
        "CREATE TABLE projects("
        " seq INTEGER PRIMARY KEY,"
        " id TEXT NOT NULL UNIQUE,"
        " name TEXT NOT NULL CHECK(length(name) BETWEEN 1 AND 60),"
        " name_key TEXT NOT NULL UNIQUE,"
        " description TEXT NOT NULL DEFAULT '' CHECK(length(description) <= 300),"
        " created_at TEXT NOT NULL,"
        " updated_at TEXT NOT NULL)",
        "CREATE TABLE project_folders("
        " seq INTEGER PRIMARY KEY,"
        " id TEXT NOT NULL UNIQUE,"
        " project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,"
        " label TEXT NOT NULL,"
        " path TEXT NOT NULL CHECK(length(path) BETWEEN 1 AND 400),"
        " added_at TEXT NOT NULL)",
        "CREATE INDEX project_folders_project ON project_folders(project_id, seq)",
    ),
)

_V6 = Migration(
    6,
    "shortcuts: how often a kind of task worked, and short notes per app (D179)",
    (
        # The plan holds no typed text; the empty project stands for "no project".
        "CREATE TABLE habits("
        " kind TEXT NOT NULL,"
        " project_id TEXT NOT NULL DEFAULT '',"
        " times INTEGER NOT NULL,"
        " plan TEXT NOT NULL,"
        " runs TEXT NOT NULL,"  # The tasks it was seen in: with one of them deleted, it goes too.
        " updated_at TEXT NOT NULL,"
        " PRIMARY KEY(kind, project_id))",
        "CREATE TRIGGER habits_forget AFTER DELETE ON runs BEGIN"
        " DELETE FROM habits WHERE instr(runs, OLD.id) > 0; END",
        "CREATE TABLE app_notes("
        " id TEXT NOT NULL PRIMARY KEY,"
        " app TEXT NOT NULL CHECK(length(app) BETWEEN 1 AND 60),"
        " app_key TEXT NOT NULL,"
        " note TEXT NOT NULL CHECK(length(note) BETWEEN 1 AND 120),"
        " by TEXT NOT NULL CHECK(by IN ('task', 'person')),"
        " updated_at TEXT NOT NULL,"
        " UNIQUE(app_key, note))",
        # A hash of a note that the person deleted: it is not learned again.
        "CREATE TABLE unlearned(mark TEXT NOT NULL PRIMARY KEY) WITHOUT ROWID",
    ),
)

_V7 = Migration(
    7,
    "a learned note belongs to its project and its task (D181)",
    (
        "ALTER TABLE app_notes RENAME TO app_notes_6",
        "CREATE TABLE app_notes("
        " id TEXT NOT NULL PRIMARY KEY,"
        " app TEXT NOT NULL CHECK(length(app) BETWEEN 1 AND 60),"
        " app_key TEXT NOT NULL,"
        " note TEXT NOT NULL CHECK(length(note) BETWEEN 1 AND 120),"
        " by TEXT NOT NULL CHECK(by IN ('task', 'person')),"
        " updated_at TEXT NOT NULL,"
        " project_id TEXT NOT NULL DEFAULT '',"
        " task_id TEXT NOT NULL DEFAULT '',"
        " UNIQUE(app_key, note, project_id))",
        # Where an older learned note came from is not known, so only the person's own stay.
        "INSERT INTO app_notes(id, app, app_key, note, by, updated_at)"
        " SELECT id, app, app_key, note, by, updated_at FROM app_notes_6 WHERE by = 'person'",
        "DROP TABLE app_notes_6",
        "CREATE TRIGGER app_notes_forget AFTER DELETE ON runs BEGIN"
        " DELETE FROM app_notes WHERE by = 'task' AND task_id = OLD.id; END",
    ),
)

MIGRATIONS: tuple[Migration, ...] = (_V1, _V2, _V3, _V4, _V5, _V6, _V7)
SCHEMA_VERSION = MIGRATIONS[-1].version
