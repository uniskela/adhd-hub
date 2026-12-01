from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from adhd_hub.models import (
    EnergyLevel,
    PendingAction,
    PendingActionKind,
    PendingActionStatus,
    Project,
    ProjectUpsert,
    Reminder,
    ReminderCreate,
    ReminderKind,
    Thread,
    ThreadStatus,
    ThreadUpsert,
)
from adhd_hub.timeutil import ensure_aware_utc
from adhd_hub.work_identity import (
    WORK_IDENTITY_MIGRATED_META,
    DuplicateExternalIdentityError,
    ExternalIdentity,
    ExternalIssueState,
    WorkSource,
    host_from_forge_browse_root,
    normalize_external_identity,
    resolve_work_source,
    thread_has_external_identity,
)

log = logging.getLogger(__name__)


class RetainedExternalIdentityError(DuplicateExternalIdentityError):
    def __init__(self, thread_id: str) -> None:
        super().__init__("already_associated")
        self.thread_id = thread_id


def utcnow() -> datetime:
    return datetime.now(UTC)


def _parse_dt(value: str | None) -> datetime | None:
    if value is None or value == "":
        return None
    return ensure_aware_utc(value) or datetime.fromisoformat(value)


def slugify(text: str) -> str:
    s = text.lower().strip()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s[:64] or "untitled"


def normalize_workspace_path(path: str | None) -> str | None:
    if not path or not str(path).strip():
        return None
    p = str(path).strip().replace("\\", "/")
    # Drop trailing slash except drive roots like C:/
    if len(p) > 3:
        p = p.rstrip("/")
    return p.casefold()


def workspace_basename(path: str | None) -> str | None:
    norm = normalize_workspace_path(path)
    if not norm:
        return None
    parts = [x for x in norm.split("/") if x and not (len(x) == 2 and x[1] == ":")]
    return parts[-1] if parts else None


def _parse_external_labels(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return [str(x) for x in raw]
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if isinstance(data, list):
            return [str(x) for x in data]
    return []


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return value if isinstance(value, dict) else {}
    return {}


def item_id(summary: str, key: str = "") -> str:
    raw = f"{summary.strip().lower()}::{key}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class Store:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        from adhd_hub.backlog.storage import init_schema as init_backlog_schema

        with self._conn() as conn:
            init_backlog_schema(conn)
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL,
                    energy TEXT NOT NULL,
                    source_tool TEXT,
                    workspace_path TEXT,
                    project_slug TEXT,
                    chat_ref TEXT,
                    transcript_ref TEXT,
                    origin TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_reminded_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_threads_status ON threads(status);
                CREATE INDEX IF NOT EXISTS idx_threads_slug ON threads(project_slug);

                CREATE TABLE IF NOT EXISTS reminders (
                    id TEXT PRIMARY KEY,
                    message TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    due_at TEXT,
                    created_at TEXT NOT NULL,
                    handled INTEGER NOT NULL DEFAULT 0,
                    last_fired_at TEXT
                );

                CREATE TABLE IF NOT EXISTS progress_notes (
                    id TEXT PRIMARY KEY,
                    project_slug TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_progress_slug ON progress_notes(project_slug);

                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS projects (
                    slug TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    description TEXT,
                    repo_url TEXT,
                    workspace_paths TEXT NOT NULL DEFAULT '[]',
                    default_energy TEXT NOT NULL DEFAULT 'unknown',
                    forge_owner TEXT,
                    forge_repo TEXT,
                    forge_wiki_path TEXT,
                    forge_project_id TEXT,
                    parent_slug TEXT REFERENCES projects(slug) ON DELETE SET NULL,
                    sort_order INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_projects_updated ON projects(updated_at);

                CREATE TABLE IF NOT EXISTS pending_actions (
                    id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    payload TEXT NOT NULL DEFAULT '{}',
                    reason TEXT,
                    source_tool TEXT,
                    created_at TEXT NOT NULL,
                    resolved_at TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_pending_status ON pending_actions(status);
                """
            )
            cols = {r[1] for r in conn.execute("PRAGMA table_info(projects)").fetchall()}
            if "forge_project_id" not in cols:
                conn.execute("ALTER TABLE projects ADD COLUMN forge_project_id TEXT")
            if "repo_url" not in cols:
                conn.execute("ALTER TABLE projects ADD COLUMN repo_url TEXT")
            if "archived_at" not in cols:
                conn.execute("ALTER TABLE projects ADD COLUMN archived_at TEXT")
            if "default_work_source" not in cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN default_work_source TEXT "
                    "NOT NULL DEFAULT 'local'"
                )
            if "forge_connection_profile_id" not in cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN forge_connection_profile_id TEXT"
                )
            if "tags" not in cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN tags TEXT NOT NULL DEFAULT '[]'"
                )
            if "parent_slug" not in cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN parent_slug TEXT "
                    "REFERENCES projects(slug) ON DELETE SET NULL"
                )
            if "sort_order" not in cols:
                conn.execute(
                    "ALTER TABLE projects ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_projects_parent ON projects(parent_slug)"
            )

            thread_cols = {row[1] for row in conn.execute("PRAGMA table_info(threads)")}
            for column in (
                "resume_step",
                "paused_at",
                "goal",
                "focus",
                "next_steps",
                "blocked_reason",
                "work_source",
                "external_provider",
                "external_host",
                "external_owner",
                "external_repo",
                "external_issue_state",
                "external_updated_at",
                "external_fingerprint",
                "external_labels",
                "source_issue_url",
                "source_imported_at",
                "source_content_hash",
                "source_snapshot",
                "source_sync_state",
                "source_conflicts",
                "triage_snooze_until",
                "merged_into",
            ):
                if column not in thread_cols:
                    conn.execute(f"ALTER TABLE threads ADD COLUMN {column} TEXT")
            if "external_issue_number" not in thread_cols:
                conn.execute("ALTER TABLE threads ADD COLUMN external_issue_number INTEGER")
            if "source_title_derived" not in thread_cols:
                conn.execute(
                    "ALTER TABLE threads ADD COLUMN source_title_derived INTEGER NOT NULL DEFAULT 0"
                )

            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_threads_external_identity
                ON threads(
                    external_provider,
                    external_host,
                    external_owner,
                    external_repo,
                    external_issue_number
                )
                WHERE external_provider IS NOT NULL
                  AND external_host IS NOT NULL
                  AND external_owner IS NOT NULL
                  AND external_repo IS NOT NULL
                  AND external_issue_number IS NOT NULL
                """
            )

            note_cols = {row[1] for row in conn.execute("PRAGMA table_info(progress_notes)")}
            if "thread_id" not in note_cols:
                conn.execute("ALTER TABLE progress_notes ADD COLUMN thread_id TEXT")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_progress_thread ON progress_notes(thread_id)"
            )

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS forge_activity_cache (
                    id TEXT PRIMARY KEY,
                    thread_id TEXT NOT NULL,
                    remote_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    author TEXT,
                    body TEXT NOT NULL DEFAULT '',
                    created_at TEXT,
                    html_url TEXT,
                    event TEXT,
                    fetched_at TEXT NOT NULL,
                    UNIQUE(thread_id, remote_id, kind)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_forge_activity_thread "
                "ON forge_activity_cache(thread_id, fetched_at)"
            )

            # Foundation B3 — append-only activity ledger (never UPDATE/DELETE rows).
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_events (
                    id TEXT PRIMARY KEY,
                    schema_version INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    project_slug TEXT,
                    work_id TEXT,
                    thread_id TEXT,
                    actor TEXT,
                    source TEXT,
                    idempotency_key TEXT,
                    metadata TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_activity_events_created "
                "ON activity_events(created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_activity_events_type "
                "ON activity_events(event_type, created_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_activity_events_thread "
                "ON activity_events(thread_id, created_at)"
            )
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_activity_events_idempotency
                ON activity_events(idempotency_key)
                WHERE idempotency_key IS NOT NULL AND idempotency_key != ''
                """
            )

            self._init_source_authority_guards(conn)

    @staticmethod
    def _init_source_authority_guards(conn: sqlite3.Connection) -> None:
        # SQLite enforces the invariant for both app writes and restored rows.
        for event in ("INSERT", "UPDATE"):
            primary_event = (
                event if event == "INSERT" else "UPDATE OF external_provider, external_host, "
                "external_owner, external_repo, external_issue_number"
            )
            link_event = (
                event if event == "INSERT" else "UPDATE OF role, thread_id, provider, "
                "host, owner, repo, issue_number, removed_at"
            )
            conn.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS threads_primary_excludes_retained_{event.lower()}
                BEFORE {primary_event} ON threads
                WHEN NEW.external_issue_number IS NOT NULL AND EXISTS (
                    SELECT 1 FROM thread_source_links
                    WHERE provider = NEW.external_provider AND host = NEW.external_host
                      AND owner = NEW.external_owner AND repo = NEW.external_repo
                      AND issue_number = NEW.external_issue_number AND removed_at IS NULL
                      AND (role IN ('migrated', 'consolidated') OR thread_id = NEW.id)
                )
                BEGIN
                    SELECT RAISE(ABORT, 'primary conflicts with source link');
                END
                """
            )
            conn.execute(
                f"""
                CREATE TRIGGER IF NOT EXISTS retained_excludes_threads_primary_{event.lower()}
                BEFORE {link_event} ON thread_source_links
                WHEN NEW.removed_at IS NULL AND EXISTS (
                    SELECT 1 FROM threads
                    WHERE external_provider = NEW.provider AND external_host = NEW.host
                      AND external_owner = NEW.owner AND external_repo = NEW.repo
                      AND external_issue_number = NEW.issue_number
                      AND (NEW.role IN ('migrated', 'consolidated') OR id = NEW.thread_id)
                )
                BEGIN
                    SELECT RAISE(ABORT, 'source link conflicts with primary');
                END
                """
            )

    def _row_thread(self, row: sqlite3.Row) -> Thread:
        keys = set(row.keys())
        next_raw = row["next_steps"] if "next_steps" in keys else None
        next_steps: list[str] = []
        if next_raw:
            try:
                parsed = json.loads(next_raw)
                if isinstance(parsed, list):
                    next_steps = [str(x) for x in parsed if str(x).strip()][:3]
            except (TypeError, json.JSONDecodeError):
                next_steps = []
        return Thread(
            id=row["id"],
            merged_into=row["merged_into"] if "merged_into" in keys else None,
            summary=row["summary"],
            resume_step=row["resume_step"] if "resume_step" in keys else None,
            paused_at=(
                _parse_dt(row["paused_at"])
                if "paused_at" in keys and row["paused_at"]
                else None
            ),
            status=ThreadStatus(row["status"]),
            energy=EnergyLevel(row["energy"]),
            source_tool=row["source_tool"],
            workspace_path=row["workspace_path"],
            project_slug=row["project_slug"],
            chat_ref=row["chat_ref"],
            transcript_ref=row["transcript_ref"],
            origin=row["origin"],
            created_at=_parse_dt(row["created_at"]) or utcnow(),
            updated_at=_parse_dt(row["updated_at"]) or utcnow(),
            last_reminded_at=_parse_dt(row["last_reminded_at"]) if row["last_reminded_at"] else None,
            triage_snooze_until=(
                _parse_dt(row["triage_snooze_until"])
                if "triage_snooze_until" in keys and row["triage_snooze_until"]
                else None
            ),
            goal=row["goal"] if "goal" in keys else None,
            focus=row["focus"] if "focus" in keys else None,
            next_steps=next_steps,
            blocked_reason=row["blocked_reason"] if "blocked_reason" in keys else None,
            work_source=(
                WorkSource(row["work_source"])
                if "work_source" in keys and row["work_source"]
                else None
            ),
            external_provider=(
                WorkSource(row["external_provider"])
                if "external_provider" in keys and row["external_provider"]
                else None
            ),
            external_host=row["external_host"] if "external_host" in keys else None,
            external_owner=row["external_owner"] if "external_owner" in keys else None,
            external_repo=row["external_repo"] if "external_repo" in keys else None,
            external_issue_number=(
                int(row["external_issue_number"])
                if "external_issue_number" in keys and row["external_issue_number"] is not None
                else None
            ),
            external_issue_state=(
                ExternalIssueState(row["external_issue_state"])
                if "external_issue_state" in keys and row["external_issue_state"]
                else None
            ),
            external_updated_at=(
                row["external_updated_at"] if "external_updated_at" in keys else None
            ),
            external_fingerprint=(
                row["external_fingerprint"] if "external_fingerprint" in keys else None
            ),
            external_labels=_parse_external_labels(
                row["external_labels"] if "external_labels" in keys else None
            ),
            source_issue_url=row["source_issue_url"] if "source_issue_url" in keys else None,
            source_imported_at=(row["source_imported_at"] if "source_imported_at" in keys else None),
            source_content_hash=(row["source_content_hash"] if "source_content_hash" in keys else None),
            source_snapshot=_parse_json_object(
                row["source_snapshot"] if "source_snapshot" in keys else None
            ),
            source_sync_state=(row["source_sync_state"] if "source_sync_state" in keys else None),
            source_conflicts=_parse_json_object(
                row["source_conflicts"] if "source_conflicts" in keys else None
            ),
            source_title_derived=bool(
                row["source_title_derived"] if "source_title_derived" in keys else False
            ),
        )

    def upsert_thread(
        self, payload: ThreadUpsert, *, external_identity: ExternalIdentity | None = None
    ) -> Thread:
        now = utcnow()
        tid = payload.id or item_id(
            payload.summary,
            payload.transcript_ref or payload.workspace_path or payload.project_slug or "",
        )
        slug = payload.project_slug or slugify(payload.summary)
        next_json = (
            json.dumps(payload.next_steps)
            if payload.next_steps is not None
            else None
        )
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
            if existing:
                if existing["merged_into"]:
                    raise ValueError("merged_thread_read_only: update the merge target instead")
                # Preserve structured fields when caller omits them (None).
                goal = payload.goal if payload.goal is not None else existing["goal"]
                focus = payload.focus if payload.focus is not None else existing["focus"]
                blocked = (
                    payload.blocked_reason
                    if payload.blocked_reason is not None
                    else existing["blocked_reason"]
                )
                resume = (
                    payload.resume_step
                    if payload.resume_step is not None
                    else existing["resume_step"]
                )
                if payload.next_steps is not None:
                    next_store = next_json
                else:
                    next_store = existing["next_steps"]
                work_source = (
                    payload.work_source.value
                    if payload.work_source is not None
                    else dict(existing).get("work_source")
                )
                # Linked threads keep a pinned work_source; ignore conflicting upserts.
                if (
                    dict(existing).get("external_issue_number") is not None
                    and dict(existing).get("external_provider")
                ):
                    work_source = dict(existing).get("work_source") or dict(existing).get(
                        "external_provider"
                    )
                # Clear pause only when progress fields are explicitly updated
                # (upsert_progress). Summary-only upserts keep paused_at.
                progress_touched = any(
                    value is not None
                    for value in (
                        payload.goal,
                        payload.focus,
                        payload.next_steps,
                        payload.blocked_reason,
                        payload.resume_step,
                    )
                )
                paused_at = None if progress_touched else existing["paused_at"]
                conn.execute(
                    """
                    UPDATE threads SET
                        summary = ?, status = ?, energy = ?,
                        source_tool = COALESCE(?, source_tool),
                        workspace_path = COALESCE(?, workspace_path),
                        project_slug = COALESCE(?, project_slug),
                        chat_ref = COALESCE(?, chat_ref),
                        transcript_ref = COALESCE(?, transcript_ref),
                        origin = ?,
                        goal = ?,
                        focus = ?,
                        next_steps = ?,
                        blocked_reason = ?,
                        resume_step = ?,
                        work_source = ?,
                        paused_at = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        payload.summary,
                        payload.status.value,
                        payload.energy.value,
                        payload.source_tool,
                        payload.workspace_path,
                        slug,
                        payload.chat_ref,
                        payload.transcript_ref,
                        payload.origin,
                        goal,
                        focus,
                        next_store,
                        blocked,
                        resume,
                        work_source,
                        paused_at,
                        now.isoformat(),
                        tid,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO threads (
                        id, summary, status, energy, source_tool, workspace_path,
                        project_slug, chat_ref, transcript_ref, origin,
                        created_at, updated_at, last_reminded_at,
                        goal, focus, next_steps, blocked_reason, resume_step,
                        work_source
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tid,
                        payload.summary,
                        payload.status.value,
                        payload.energy.value,
                        payload.source_tool,
                        payload.workspace_path,
                        slug,
                        payload.chat_ref,
                        payload.transcript_ref,
                        payload.origin,
                        now.isoformat(),
                        now.isoformat(),
                        payload.goal,
                        payload.focus,
                        next_json if next_json is not None else "[]",
                        payload.blocked_reason,
                        payload.resume_step,
                        payload.work_source.value if payload.work_source else None,
                    ),
                )
            if external_identity is not None:
                return self._attach_external_identity(conn, tid, external_identity)
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
        assert row is not None
        return self._row_thread(row)

    def get_thread(self, thread_id: str) -> Thread | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return self._row_thread(row) if row else None

    def list_threads(
        self,
        *,
        status: ThreadStatus | None = ThreadStatus.open,
        project_slug: str | None = None,
        project_slugs: list[str] | None = None,
        energy: EnergyLevel | None = None,
        limit: int = 100,
        offset: int = 0,
        order_by_id: bool = False,
        after_id: str | None = None,
    ) -> list[Thread]:
        clauses: list[str] = []
        args: list[Any] = []
        if status is not None:
            clauses.append("status = ?")
            args.append(status.value)
        # project_slugs (IN) wins when both are set — callers expand parent scope there.
        if project_slugs is not None:
            scoped = [slugify(s) for s in project_slugs if s]
            # Preserve order while dropping empties/dupes for stable IN lists.
            seen: set[str] = set()
            scoped_unique: list[str] = []
            for s in scoped:
                if not s or s in seen:
                    continue
                seen.add(s)
                scoped_unique.append(s)
            if not scoped_unique:
                return []
            placeholders = ", ".join("?" for _ in scoped_unique)
            clauses.append(f"project_slug IN ({placeholders})")
            args.extend(scoped_unique)
        elif project_slug:
            clauses.append("project_slug = ?")
            args.append(slugify(project_slug))
        if energy:
            clauses.append("energy = ?")
            args.append(energy.value)
        # ID keyset is for stable multi-page walks (rewrite-all); default stays
        # updated_at DESC + OFFSET for UI/recency callers.
        if order_by_id and after_id is not None:
            clauses.append("id > ?")
            args.append(after_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        page = max(0, int(limit))
        if order_by_id:
            sql = f"SELECT * FROM threads {where} ORDER BY id ASC LIMIT ?"
            args.append(page)
        else:
            start = max(0, int(offset))
            sql = f"SELECT * FROM threads {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?"
            args.extend([page, start])
        with self._conn() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._row_thread(r) for r in rows]

    def mark_status(
        self, thread_id: str, status: ThreadStatus, note: str | None = None
    ) -> Thread | None:
        thread, _ = self.transition_status(thread_id, status, note=note)
        return thread

    def transition_status(
        self, thread_id: str, status: ThreadStatus, note: str | None = None
    ) -> tuple[Thread | None, bool]:
        """Atomically change status; retries preserve the original completion time."""
        now = utcnow()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT merged_into FROM threads WHERE id = ?", (thread_id,)
            ).fetchone()
            if existing and existing["merged_into"]:
                raise ValueError("merged_thread_read_only: update the merge target instead")
            changed = (
                conn.execute(
                    "UPDATE threads SET status = ?, updated_at = ? WHERE id = ? AND status <> ?",
                    (status.value, now.isoformat(), thread_id, status.value),
                ).rowcount
                > 0
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                return None, False
            if changed and note:
                conn.execute(
                    "INSERT INTO progress_notes (id, project_slug, content, created_at, thread_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        str(uuid4()),
                        row["project_slug"] or slugify(row["summary"]),
                        f"[status→{status.value}] {note}",
                        now.isoformat(),
                        thread_id,
                    ),
                )
        return self._row_thread(row), changed

    def pause_thread(self, thread_id: str, next_step: str) -> Thread:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                raise KeyError(thread_id)
            if row["status"] not in {"open", "blocked"}:
                raise ValueError("Only unfinished work can be paused")
            now = utcnow().isoformat()
            conn.execute(
                "UPDATE threads SET resume_step = ?, paused_at = ?, updated_at = ? WHERE id = ?",
                (next_step, now, now, thread_id),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return self._row_thread(row)

    def touch_reminded(self, thread_ids: list[str]) -> None:
        if not thread_ids:
            return
        now = utcnow().isoformat()
        with self._conn() as conn:
            for tid in thread_ids:
                conn.execute(
                    "UPDATE threads SET last_reminded_at = ? WHERE id = ?",
                    (now, tid),
                )

    def confirm_thread_relevant(self, thread_id: str) -> Thread:
        """Acknowledge a stale thread is still relevant — never auto-dismisses."""
        now = utcnow().isoformat()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                raise KeyError(thread_id)
            if row["status"] not in {"open", "blocked"}:
                raise ValueError("Only unfinished work can be triaged")
            conn.execute(
                """
                UPDATE threads
                SET last_reminded_at = ?, triage_snooze_until = NULL
                WHERE id = ?
                """,
                (now, thread_id),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return self._row_thread(row)

    def snooze_thread_triage(self, thread_id: str, *, days: int = 7) -> Thread:
        """Quiet stale-thread triage prompts until ``days`` from now."""
        from datetime import timedelta

        quiet_days = max(1, min(30, int(days)))
        until = (utcnow() + timedelta(days=quiet_days)).isoformat()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                raise KeyError(thread_id)
            if row["status"] not in {"open", "blocked"}:
                raise ValueError("Only unfinished work can be triaged")
            conn.execute(
                "UPDATE threads SET triage_snooze_until = ? WHERE id = ?",
                (until, thread_id),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return self._row_thread(row)

    def list_forge_activity(
        self, thread_id: str, *, limit: int = 50
    ) -> list[dict[str, str]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT id, thread_id, remote_id, kind, author, body, created_at,
                       html_url, event, fetched_at
                FROM forge_activity_cache
                WHERE thread_id = ? AND remote_id != '__empty__'
                ORDER BY created_at DESC, remote_id DESC
                LIMIT ?
                """,
                (thread_id, limit),
            ).fetchall()
        return [
            {
                "id": r["id"],
                "thread_id": r["thread_id"],
                "remote_id": r["remote_id"],
                "kind": r["kind"],
                "author": r["author"] or "",
                "body": r["body"] or "",
                "created_at": r["created_at"] or "",
                "html_url": r["html_url"] or "",
                "event": r["event"] or "",
                "fetched_at": r["fetched_at"] or "",
            }
            for r in rows
        ]

    def forge_activity_fetched_at(self, thread_id: str) -> str | None:
        meta = self.get_meta(f"forge_activity_fetched:{thread_id}")
        if meta:
            return meta
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT fetched_at FROM forge_activity_cache
                WHERE thread_id = ?
                ORDER BY fetched_at DESC LIMIT 1
                """,
                (thread_id,),
            ).fetchone()
        return row["fetched_at"] if row else None

    def replace_forge_activity(
        self,
        thread_id: str,
        items: list[dict[str, Any]],
        *,
        fetched_at: str | None = None,
    ) -> None:
        """Replace cached forge comments/timeline for a thread (idempotent by remote id)."""
        stamp = fetched_at or utcnow().isoformat()
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM forge_activity_cache WHERE thread_id = ?", (thread_id,)
            )
            inserted = 0
            for item in items:
                remote_id = str(item.get("remote_id") or "").strip()
                kind = str(item.get("kind") or "comment").strip() or "comment"
                if not remote_id:
                    continue
                conn.execute(
                    """
                    INSERT INTO forge_activity_cache (
                        id, thread_id, remote_id, kind, author, body, created_at,
                        html_url, event, fetched_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(uuid4()),
                        thread_id,
                        remote_id,
                        kind,
                        str(item.get("author") or "")[:200] or None,
                        str(item.get("body") or ""),
                        str(item.get("created_at") or "") or None,
                        str(item.get("html_url") or "") or None,
                        str(item.get("event") or "") or None,
                        stamp,
                    ),
                )
                inserted += 1
            if inserted == 0:
                # Sentinel so empty successful fetches still have a TTL marker.
                conn.execute(
                    """
                    INSERT INTO forge_activity_cache (
                        id, thread_id, remote_id, kind, author, body, created_at,
                        html_url, event, fetched_at
                    ) VALUES (?, ?, '__empty__', 'meta', NULL, '', NULL, NULL, NULL, ?)
                    """,
                    (str(uuid4()), thread_id, stamp),
                )
        self.set_meta(f"forge_activity_fetched:{thread_id}", stamp)

    def add_progress_note(
        self,
        project_slug: str,
        content: str,
        *,
        thread_id: str | None = None,
    ) -> str:
        nid = str(uuid4())
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO progress_notes (id, project_slug, content, created_at, thread_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (nid, project_slug, content, utcnow().isoformat(), thread_id),
            )
        return nid

    def list_progress_notes(
        self,
        project_slug: str,
        limit: int = 50,
        *,
        thread_id: str | None = None,
    ) -> list[dict[str, str]]:
        with self._conn() as conn:
            if thread_id:
                rows = conn.execute(
                    """
                    SELECT id, project_slug, content, created_at, thread_id FROM progress_notes
                    WHERE project_slug = ? AND thread_id = ?
                    ORDER BY created_at DESC LIMIT ?
                    """,
                    (project_slug, thread_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, project_slug, content, created_at, thread_id FROM progress_notes
                    WHERE project_slug = ? ORDER BY created_at DESC LIMIT ?
                    """,
                    (project_slug, limit),
                ).fetchall()
        return [
            {
                "id": r["id"],
                "project_slug": r["project_slug"],
                "content": r["content"],
                "created_at": r["created_at"],
                "thread_id": r["thread_id"] or "",
            }
            for r in rows
        ]

    def create_reminder(self, payload: ReminderCreate) -> Reminder:
        rid = str(uuid4())
        now = utcnow()
        with self._conn() as conn:
            conn.execute(
                """
                INSERT INTO reminders (id, message, kind, due_at, created_at, handled, last_fired_at)
                VALUES (?, ?, ?, ?, ?, 0, NULL)
                """,
                (
                    rid,
                    payload.message,
                    payload.kind.value,
                    payload.due_at.isoformat() if payload.due_at else None,
                    now.isoformat(),
                ),
            )
        return Reminder(
            id=rid,
            message=payload.message,
            kind=payload.kind,
            due_at=payload.due_at,
            created_at=now,
            handled=False,
        )

    def _row_reminder(self, row: sqlite3.Row) -> Reminder:
        return Reminder(
            id=row["id"],
            message=row["message"],
            kind=ReminderKind(row["kind"]),
            due_at=datetime.fromisoformat(row["due_at"]) if row["due_at"] else None,
            created_at=datetime.fromisoformat(row["created_at"]),
            handled=bool(row["handled"]),
            last_fired_at=(
                datetime.fromisoformat(row["last_fired_at"]) if row["last_fired_at"] else None
            ),
        )

    def list_reminders(self, *, include_handled: bool = False) -> list[Reminder]:
        with self._conn() as conn:
            if include_handled:
                rows = conn.execute("SELECT * FROM reminders ORDER BY created_at DESC").fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM reminders WHERE handled = 0 ORDER BY created_at DESC"
                ).fetchall()
        return [self._row_reminder(r) for r in rows]

    def due_reminders(self, now: datetime | None = None) -> list[Reminder]:
        now = now or utcnow()
        out: list[Reminder] = []
        for rem in self.list_reminders(include_handled=False):
            # Snooze gate: future due_at hides the reminder for every kind.
            if rem.due_at and rem.due_at > now:
                continue
            if rem.kind == ReminderKind.once:
                if rem.due_at and rem.due_at <= now:
                    out.append(rem)
            elif rem.kind == ReminderKind.session:
                out.append(rem)
            elif rem.kind == ReminderKind.daily:
                # Once per calendar day, unless a snooze window just ended.
                if (
                    rem.due_at is not None
                    and (rem.last_fired_at is None or rem.last_fired_at < rem.due_at)
                ) or rem.last_fired_at is None or rem.last_fired_at.date() < now.date():
                    out.append(rem)
            elif rem.kind == ReminderKind.random:
                # Surfaced by digest with low probability at API layer; still list here
                out.append(rem)
        return out

    def snooze_reminder(self, reminder_id: str, *, minutes: int = 60) -> Reminder:
        from datetime import timedelta

        now = utcnow()
        snooze_until = now + timedelta(minutes=max(5, minutes))
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            if not row:
                raise KeyError(reminder_id)
            rem = self._row_reminder(row)
            # Never pull a future once-reminder earlier; only push due_at forward.
            if rem.kind == ReminderKind.once and rem.due_at and rem.due_at > snooze_until:
                due = rem.due_at
            else:
                due = snooze_until
            conn.execute(
                """
                UPDATE reminders
                SET due_at = ?, handled = 0
                WHERE id = ?
                """,
                (due.isoformat(), reminder_id),
            )
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        assert row is not None
        return self._row_reminder(row)

    def dismiss_reminder(self, reminder_id: str) -> Reminder:
        now = utcnow().isoformat()
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            if not row:
                raise KeyError(reminder_id)
            conn.execute(
                "UPDATE reminders SET handled = 1, last_fired_at = ? WHERE id = ?",
                (now, reminder_id),
            )
            row = conn.execute("SELECT * FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
        assert row is not None
        return self._row_reminder(row)

    def mark_reminder_fired(self, reminder_id: str, *, handle_once: bool = True) -> None:
        now = utcnow().isoformat()
        with self._conn() as conn:
            row = conn.execute("SELECT kind FROM reminders WHERE id = ?", (reminder_id,)).fetchone()
            if not row:
                return
            handled = 1 if handle_once and row["kind"] == ReminderKind.once.value else 0
            conn.execute(
                "UPDATE reminders SET last_fired_at = ?, handled = ? WHERE id = ?",
                (now, handled, reminder_id),
            )

    def append_activity_event(self, event: Any) -> Any | None:
        """Insert an activity event. Returns None when idempotency_key already exists."""
        with self._conn() as conn:
            return self._append_activity_event(conn, event)

    @staticmethod
    def _append_activity_event(conn: sqlite3.Connection, event: Any) -> Any | None:
        from adhd_hub.events import ActivityEvent

        if not isinstance(event, ActivityEvent):
            raise TypeError("event must be ActivityEvent")
        meta_json = json.dumps(event.metadata or {}, ensure_ascii=False, sort_keys=True)
        if event.idempotency_key:
            existing = conn.execute(
                "SELECT id FROM activity_events WHERE idempotency_key = ?",
                (event.idempotency_key,),
            ).fetchone()
            if existing:
                return None
        try:
            conn.execute(
                """
                INSERT INTO activity_events(
                    id, schema_version, event_type, created_at,
                    project_slug, work_id, thread_id, actor, source,
                    idempotency_key, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.id,
                    int(event.schema_version),
                    event.event_type,
                    event.created_at,
                    event.project_slug,
                    event.work_id,
                    event.thread_id,
                    event.actor,
                    event.source,
                    event.idempotency_key,
                    meta_json,
                ),
            )
        except sqlite3.IntegrityError:
            # Race on unique idempotency_key.
            return None
        return event

    def get_activity_event(self, event_id: str) -> Any | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM activity_events WHERE id = ?",
                (event_id,),
            ).fetchone()
        return self._row_activity_event(row) if row else None

    def list_activity_events(
        self,
        *,
        limit: int = 50,
        after_id: str | None = None,
        event_type: str | None = None,
        thread_id: str | None = None,
        project_slug: str | None = None,
    ) -> list[Any]:
        limit = max(1, min(int(limit), 500))
        clauses: list[str] = []
        params: list[Any] = []
        if after_id:
            with self._conn() as conn:
                anchor = conn.execute(
                    "SELECT created_at FROM activity_events WHERE id = ?",
                    (after_id,),
                ).fetchone()
            if not anchor:
                # Unknown Last-Event-ID: skip catch-up rather than dumping oldest rows.
                return []
            clauses.append("(created_at > ? OR (created_at = ? AND id > ?))")
            params.extend([anchor["created_at"], anchor["created_at"], after_id])
        if event_type:
            clauses.append("event_type = ?")
            params.append(event_type)
        if thread_id:
            clauses.append("thread_id = ?")
            params.append(thread_id)
        if project_slug:
            clauses.append("project_slug = ?")
            params.append(project_slug)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM activity_events {where} "
            "ORDER BY created_at ASC, id ASC LIMIT ?"
        )
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_activity_event(row) for row in rows]

    def list_recent_activity_events(
        self,
        *,
        limit: int = 20,
        event_types: list[str] | None = None,
    ) -> list[Any]:
        limit = max(1, min(int(limit), 100))
        clauses: list[str] = []
        params: list[Any] = []
        if event_types:
            placeholders = ",".join("?" for _ in event_types)
            clauses.append(f"event_type IN ({placeholders})")
            params.extend(event_types)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = (
            f"SELECT * FROM activity_events {where} "
            "ORDER BY created_at DESC, id DESC LIMIT ?"
        )
        params.append(limit)
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_activity_event(row) for row in rows]

    def _row_activity_event(self, row: sqlite3.Row) -> Any:
        from adhd_hub.events import ActivityEvent

        meta_raw = row["metadata"] or "{}"
        try:
            metadata = json.loads(meta_raw) if meta_raw else {}
        except (TypeError, json.JSONDecodeError):
            metadata = {}
        if not isinstance(metadata, dict):
            metadata = {}
        return ActivityEvent(
            id=row["id"],
            schema_version=int(row["schema_version"]),
            event_type=row["event_type"],
            created_at=row["created_at"],
            project_slug=row["project_slug"],
            work_id=row["work_id"],
            thread_id=row["thread_id"],
            actor=row["actor"],
            source=row["source"],
            idempotency_key=row["idempotency_key"],
            metadata=metadata,
        )

    def get_meta(self, key: str) -> str | None:
        with self._conn() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None

    def set_meta(self, key: str, value: str | dict[str, Any]) -> None:
        if not isinstance(value, str):
            value = json.dumps(value)
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delete_meta(self, key: str) -> None:
        with self._conn() as conn:
            conn.execute("DELETE FROM meta WHERE key = ?", (key,))

    def list_meta_prefix(self, prefix: str) -> dict[str, str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT key, value FROM meta WHERE key LIKE ?",
                (f"{prefix}%",),
            ).fetchall()
        return {row["key"]: row["value"] for row in rows}

    @staticmethod
    def _retained_source_thread_id(
        conn: sqlite3.Connection, identity: ExternalIdentity
    ) -> str | None:
        row = conn.execute(
            """
            SELECT thread_id FROM thread_source_links
            WHERE provider = ? AND host = ? AND owner = ? AND repo = ? AND issue_number = ?
              AND role IN ('migrated', 'consolidated') AND removed_at IS NULL
            """,
            (identity.provider.value, identity.host, identity.owner, identity.repo, identity.number),
        ).fetchone()
        return row["thread_id"] if row else None

    def retained_source_thread_id(self, identity: ExternalIdentity) -> str | None:
        with self._conn() as conn:
            return self._retained_source_thread_id(conn, identity)

    def set_legacy_forge_mapping(
        self, thread_id: str, identity: ExternalIdentity
    ) -> bool:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._retained_source_thread_id(conn, identity):
                return False
            current = self._primary_for_identity(conn, identity)
            if current and current["id"] != thread_id:
                return False
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"forge_issue:{thread_id}", str(identity.number)),
            )
        return True

    @staticmethod
    def _primary_for_identity(
        conn: sqlite3.Connection, identity: ExternalIdentity
    ) -> sqlite3.Row | None:
        return conn.execute(
            """
            SELECT * FROM threads
            WHERE external_provider = ? AND external_host = ? AND external_owner = ?
              AND external_repo = ? AND external_issue_number = ?
            """,
            (identity.provider.value, identity.host, identity.owner, identity.repo, identity.number),
        ).fetchone()

    def get_thread_by_external_identity(
        self,
        provider: WorkSource | str,
        host: str | None,
        owner: str,
        repo: str,
        number: int,
    ) -> Thread | None:
        identity = normalize_external_identity(provider, host, owner, repo, number)
        with self._conn() as conn:
            row = self._primary_for_identity(conn, identity)
        return self._row_thread(row) if row else None

    def attach_external_identity(
        self,
        thread_id: str,
        identity: ExternalIdentity,
        *,
        dual_write_meta: bool = True,
        external_issue_state: ExternalIssueState | None = None,
    ) -> Thread:
        """Pin work_source to provider and store host-scoped external identity (internal)."""
        identity = normalize_external_identity(
            identity.provider,
            identity.host,
            identity.owner,
            identity.repo,
            identity.number,
        )
        current = self.get_thread(thread_id)
        if not current:
            raise KeyError("thread_not_found")
        if current.merged_into:
            raise DuplicateExternalIdentityError("merged_thread_read_only: use the merge target")
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._attach_external_identity(
                conn, thread_id, identity, dual_write_meta=dual_write_meta,
                external_issue_state=external_issue_state,
            )

    def _attach_external_identity(
        self,
        conn: sqlite3.Connection,
        thread_id: str,
        identity: ExternalIdentity,
        *,
        dual_write_meta: bool = True,
        external_issue_state: ExternalIssueState | None = None,
    ) -> Thread:
        retained = self._retained_source_thread_id(conn, identity)
        if retained:
            raise RetainedExternalIdentityError(retained)
        existing = self._primary_for_identity(conn, identity)
        if existing and existing["id"] != thread_id:
            raise DuplicateExternalIdentityError(
                f"external identity already linked to thread {existing['id']}"
            )
        row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        if not row:
            raise KeyError("thread_not_found")
        current = self._row_thread(row)
        if current.merged_into:
            raise DuplicateExternalIdentityError("merged_thread_read_only: use the merge target")
        if thread_has_external_identity(current):
            pinned = normalize_external_identity(
                current.external_provider or WorkSource.github,
                current.external_host,
                current.external_owner or "",
                current.external_repo or "",
                int(current.external_issue_number or 0),
            )
            if pinned != identity:
                raise DuplicateExternalIdentityError(
                    f"thread {thread_id} already linked to a different external identity"
                )
        now = utcnow().isoformat()
        try:
            changed = conn.execute(
                """
                UPDATE threads SET
                    work_source = ?,
                    external_provider = ?,
                    external_host = ?,
                    external_owner = ?,
                    external_repo = ?,
                    external_issue_number = ?,
                    external_issue_state = COALESCE(?, external_issue_state),
                    updated_at = ?
                WHERE id = ? AND merged_into IS NULL
                """,
                (
                    identity.provider.value,
                    identity.provider.value,
                    identity.host,
                    identity.owner,
                    identity.repo,
                    identity.number,
                    external_issue_state.value if external_issue_state else None,
                    now,
                    thread_id,
                ),
            ).rowcount
            if not changed:
                raise DuplicateExternalIdentityError(
                    "merged_thread_read_only: review the source issue separately"
                )
        except sqlite3.IntegrityError as exc:
            raise DuplicateExternalIdentityError(
                "external identity already linked to another thread"
            ) from exc
        if dual_write_meta:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"forge_issue:{thread_id}", str(identity.number)),
            )
        out = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        assert out is not None
        return self._row_thread(out)

    def get_or_create_thread_for_external_identity(
        self,
        *,
        identity: ExternalIdentity,
        project_slug: str,
        summary: str,
        external_issue_state: ExternalIssueState | None = None,
        source_tool: str | None = "forge-import",
    ) -> tuple[Thread, bool]:
        """Atomic lookup-or-create + attach. Never leaves an orphan without identity."""
        identity = normalize_external_identity(
            identity.provider,
            identity.host,
            identity.owner,
            identity.repo,
            identity.number,
        )
        now = utcnow().isoformat()
        tid = item_id(
            summary,
            f"{identity.provider.value}:{identity.host}/{identity.owner}/{identity.repo}#{identity.number}",
        )
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            retained = self._retained_source_thread_id(conn, identity)
            if retained:
                raise RetainedExternalIdentityError(retained)
            found = self._primary_for_identity(conn, identity)
            if found:
                return self._row_thread(found), False
            conn.execute(
                """
                INSERT INTO threads(
                    id, summary, status, energy, source_tool, workspace_path,
                    project_slug, chat_ref, transcript_ref, origin,
                    created_at, updated_at, last_reminded_at,
                    goal, focus, next_steps, blocked_reason, resume_step,
                    work_source, external_provider, external_host, external_owner,
                    external_repo, external_issue_number, external_issue_state
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tid,
                    summary[:500],
                    ThreadStatus.open.value,
                    EnergyLevel.unknown.value,
                    source_tool,
                    None,
                    project_slug,
                    None,
                    None,
                    "forge-import",
                    now,
                    now,
                    None,
                    None,
                    None,
                    "[]",
                    None,
                    None,
                    identity.provider.value,
                    identity.provider.value,
                    identity.host,
                    identity.owner,
                    identity.repo,
                    identity.number,
                    external_issue_state.value if external_issue_state else None,
                ),
            )
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (f"forge_issue:{tid}", str(identity.number)),
            )
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
        assert row is not None
        return self._row_thread(row), True

    @staticmethod
    def primary_matches(thread: Thread, expected: Thread | None = None) -> bool:
        if not thread_has_external_identity(thread):
            return False
        fields = (
            "external_provider", "external_host", "external_owner", "external_repo",
            "external_issue_number",
        )
        return expected is None or all(
            getattr(thread, field) == getattr(expected, field) for field in fields
        )

    def apply_external_projection(
        self,
        thread_id: str,
        *,
        summary: str,
        external_issue_state: ExternalIssueState,
        external_updated_at: str,
        external_fingerprint: str,
        external_labels: list[str] | tuple[str, ...] | None = None,
        expected_primary: Thread | None = None,
    ) -> dict[str, Any]:
        """Update repo-owned projection only; never Hub continuity fields."""
        labels_json = json.dumps(list(external_labels or []))
        now = utcnow().isoformat()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                raise KeyError("thread_not_found")
            current = self._row_thread(row)
            if not self.primary_matches(current, expected_primary):
                return {"applied": False, "reason": "source_authority_changed", "thread_id": thread_id}
            if current.external_fingerprint == external_fingerprint:
                # Refresh the forge wall-clock even when content has not changed.
                stamp = str(external_updated_at or "").strip()
                if stamp and stamp != current.external_updated_at:
                    conn.execute(
                        "UPDATE threads SET external_updated_at = ? WHERE id = ?", (stamp, thread_id)
                    )
                return {"applied": False, "reason": "fingerprint_match", "thread_id": thread_id}
            conn.execute(
                """
                UPDATE threads SET
                    summary = ?,
                    external_issue_state = ?,
                    external_updated_at = ?,
                    external_fingerprint = ?,
                    external_labels = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    summary[:500],
                    external_issue_state.value,
                    external_updated_at,
                    external_fingerprint,
                    labels_json,
                    now,
                    thread_id,
                ),
            )
        return {"applied": True, "thread_id": thread_id}

    def update_forge_source(
        self,
        thread_id: str,
        *,
        issue_url: str,
        imported_at: str | None,
        content_hash: str | None,
        snapshot: dict[str, Any],
        sync_state: str,
        conflicts: dict[str, Any] | None = None,
        title_derived: bool | None = None,
        changes: dict[str, Any] | None = None,
        external_updated_at: str | None = None,
        expected_primary: Thread | None = None,
    ) -> Thread:
        """Atomically apply allowlisted source fields and save the three-way base."""
        changes = changes or {}
        allowed = {"summary", "goal", "focus", "next_steps", "blocked_reason", "resume_step"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"unsupported source fields: {sorted(unknown)}")
        assignments = [
            "source_issue_url = ?",
            "source_imported_at = ?",
            "source_content_hash = ?",
            "source_snapshot = ?",
            "source_sync_state = ?",
            "source_conflicts = ?",
        ]
        args: list[Any] = [
            issue_url,
            imported_at,
            content_hash,
            json.dumps(snapshot, sort_keys=True),
            sync_state,
            json.dumps(conflicts or {}, sort_keys=True),
        ]
        if title_derived is not None:
            assignments.append("source_title_derived = ?")
            args.append(1 if title_derived else 0)
        if external_updated_at is not None and str(external_updated_at).strip():
            from adhd_hub.timeutil import to_iso_utc

            stamp = to_iso_utc(str(external_updated_at).strip()) or str(external_updated_at).strip()
            assignments.append("external_updated_at = ?")
            args.append(stamp)
        for field, value in changes.items():
            assignments.append(f"{field} = ?")
            args.append(json.dumps(value) if field == "next_steps" else value)
        assignments.append("updated_at = ?")
        args.append(utcnow().isoformat())
        args.append(thread_id)
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                raise KeyError("thread_not_found")
            current = self._row_thread(row)
            if not self.primary_matches(current, expected_primary):
                return current
            conn.execute(f"UPDATE threads SET {', '.join(assignments)} WHERE id = ?", args)
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        assert row is not None
        return self._row_thread(row)

    def mark_forge_source_unavailable(
        self, thread_id: str, *, expected_primary: Thread | None = None
    ) -> Thread:
        return self.set_forge_source_state(
            thread_id, "unavailable", expected_primary=expected_primary
        )

    def set_forge_source_state(
        self, thread_id: str, state: str, *, conflicts: dict[str, Any] | None = None,
        expected_primary: Thread | None = None,
    ) -> Thread:
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
            if not row:
                raise KeyError("thread_not_found")
            current = self._row_thread(row)
            if not self.primary_matches(current, expected_primary):
                return current
            conn.execute(
                "UPDATE threads SET source_sync_state = ?, source_conflicts = ? WHERE id = ?",
                (state, json.dumps(conflicts or {}, sort_keys=True), thread_id),
            )
            updated = conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()
        return self._row_thread(updated)

    def migrate_forge_source_metadata(self) -> int:
        """Add refresh eligibility only where a stable external identity already exists."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                """
                SELECT id, external_provider, external_host, external_owner,
                       external_repo, external_issue_number
                FROM threads
                WHERE source_issue_url IS NULL
                  AND external_provider IN ('github', 'gitea')
                  AND external_host IS NOT NULL
                  AND external_owner IS NOT NULL
                  AND external_repo IS NOT NULL
                  AND external_issue_number IS NOT NULL
                  AND origin IN ('forge-inbox', 'forge-import')
                """
            ).fetchall()
            for row in rows:
                host = "github.com" if row["external_provider"] == "github" else row["external_host"]
                url = (
                    f"https://{host}/{row['external_owner']}/{row['external_repo']}"
                    f"/issues/{row['external_issue_number']}"
                )
                conn.execute(
                    "UPDATE threads SET source_issue_url = ?, source_sync_state = 'untracked' "
                    "WHERE id = ?",
                    (url, row["id"]),
                )
        return len(rows)

    def list_externally_linked_threads(self, *, limit: int = 500) -> list[Thread]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM threads
                WHERE external_provider IS NOT NULL
                  AND external_host IS NOT NULL
                  AND external_owner IS NOT NULL
                  AND external_repo IS NOT NULL
                  AND external_issue_number IS NOT NULL
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._row_thread(row) for row in rows]

    def try_attach_from_forge_config(
        self,
        thread_id: str,
        number: int,
        *,
        provider: str,
        browse_root: str | None,
        owner: str,
        repo: str,
    ) -> Thread | None:
        """Dual-write first-class identity when forge target is confident; else meta-only."""
        try:
            src = WorkSource(provider)
        except ValueError:
            return None
        if src not in (WorkSource.github, WorkSource.gitea):
            return None
        host = host_from_forge_browse_root(src, browse_root)
        if not host or not owner.strip() or not repo.strip():
            return None
        try:
            identity = normalize_external_identity(src, host, owner, repo, number)
            return self.attach_external_identity(thread_id, identity)
        except (ValueError, DuplicateExternalIdentityError, KeyError) as exc:
            log.warning("skip first-class forge attach for %s: %s", thread_id, exc)
            return None

    def migrate_work_identity(
        self,
        resolve_forge_target: Callable[[str | None], dict[str, str] | None],
    ) -> dict[str, Any]:
        """One-shot fail-safe promote of forge_issue meta → first-class identity.

        ``resolve_forge_target(project_slug)`` returns a confident dict with keys
        provider, host, owner, repo — or None when identity cannot be established.
        """
        if self.get_meta(WORK_IDENTITY_MIGRATED_META) == "1":
            return {"skipped": True, "reason": "already_migrated"}

        mappings = self.list_meta_prefix("forge_issue:")
        promoted: list[str] = []
        unresolved: list[dict[str, str]] = []

        for key, raw_number in mappings.items():
            thread_id = key.removeprefix("forge_issue:")
            thread = self.get_thread(thread_id)
            if not thread:
                unresolved.append(
                    {"thread_id": thread_id, "reason": "missing_thread", "number": str(raw_number)}
                )
                continue
            if thread_has_external_identity(thread):
                promoted.append(thread_id)
                continue
            if not str(raw_number).isdigit():
                unresolved.append(
                    {
                        "thread_id": thread_id,
                        "reason": "invalid_number",
                        "number": str(raw_number),
                    }
                )
                continue
            target = resolve_forge_target(thread.project_slug)
            if not target:
                unresolved.append(
                    {
                        "thread_id": thread_id,
                        "reason": "unresolved_forge_target",
                        "number": str(raw_number),
                    }
                )
                log.warning(
                    "work identity migration unresolved for thread %s (forge_issue=%s)",
                    thread_id,
                    raw_number,
                )
                continue
            try:
                identity = normalize_external_identity(
                    target["provider"],
                    target["host"],
                    target["owner"],
                    target["repo"],
                    int(raw_number),
                )
                # Leave external_issue_state null — never infer from Hub status.
                self.attach_external_identity(thread_id, identity, dual_write_meta=True)
                promoted.append(thread_id)
            except (ValueError, DuplicateExternalIdentityError, KeyError) as exc:
                unresolved.append(
                    {
                        "thread_id": thread_id,
                        "reason": f"attach_failed:{exc}",
                        "number": str(raw_number),
                    }
                )
                log.warning("work identity migration attach failed for %s: %s", thread_id, exc)

        self.set_meta(WORK_IDENTITY_MIGRATED_META, "1")
        result = {
            "promoted": promoted,
            "unresolved": unresolved,
            "promoted_count": len(promoted),
            "unresolved_count": len(unresolved),
        }
        if unresolved:
            log.warning(
                "work identity migration complete with %s unresolved mapping(s)",
                len(unresolved),
            )
        else:
            log.info(
                "work identity migration complete (%s promoted)",
                len(promoted),
            )
        return result

    def _row_pending(self, row: sqlite3.Row) -> PendingAction:
        try:
            payload = json.loads(row["payload"] or "{}")
        except json.JSONDecodeError:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        return PendingAction(
            id=row["id"],
            kind=PendingActionKind(row["kind"]),
            status=PendingActionStatus(row["status"]),
            payload=payload,
            reason=row["reason"],
            source_tool=row["source_tool"],
            created_at=datetime.fromisoformat(row["created_at"]),
            resolved_at=(
                datetime.fromisoformat(row["resolved_at"]) if row["resolved_at"] else None
            ),
        )

    def create_pending_action(
        self,
        *,
        kind: PendingActionKind,
        payload: dict[str, Any],
        reason: str | None = None,
        source_tool: str | None = None,
    ) -> PendingAction:
        now = utcnow()
        aid = item_id(kind.value, json.dumps(payload, sort_keys=True) + now.isoformat())
        with self._conn() as conn:
            # Deduplicate identical pending actions
            rows = conn.execute(
                "SELECT * FROM pending_actions WHERE status = 'pending' AND kind = ?",
                (kind.value,),
            ).fetchall()
            for row in rows:
                existing = self._row_pending(row)
                if existing.payload == payload:
                    return existing
            conn.execute(
                """
                INSERT INTO pending_actions (
                    id, kind, status, payload, reason, source_tool, created_at, resolved_at
                ) VALUES (?, ?, 'pending', ?, ?, ?, ?, NULL)
                """,
                (
                    aid,
                    kind.value,
                    json.dumps(payload),
                    reason,
                    source_tool,
                    now.isoformat(),
                ),
            )
            row = conn.execute("SELECT * FROM pending_actions WHERE id = ?", (aid,)).fetchone()
        assert row is not None
        return self._row_pending(row)

    def list_pending_actions(
        self, *, status: PendingActionStatus | None = PendingActionStatus.pending
    ) -> list[PendingAction]:
        with self._conn() as conn:
            if status is None:
                rows = conn.execute(
                    "SELECT * FROM pending_actions ORDER BY created_at DESC LIMIT 100"
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM pending_actions WHERE status = ?
                    ORDER BY created_at DESC LIMIT 100
                    """,
                    (status.value,),
                ).fetchall()
        return [self._row_pending(r) for r in rows]

    def get_pending_action(self, action_id: str) -> PendingAction | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
        return self._row_pending(row) if row else None

    def _thread_merge_preview(
        self, conn: sqlite3.Connection, source_id: str, target_id: str
    ) -> dict[str, Any]:
        from adhd_hub.overlap import merge_blocked_reason

        threads = []
        projects = []
        source_links = []
        for tid in (source_id, target_id):
            row = conn.execute("SELECT * FROM threads WHERE id = ?", (tid,)).fetchone()
            if not row:
                raise KeyError(tid)
            thread = self._row_thread(row)
            threads.append(thread)
            project_row = conn.execute(
                "SELECT * FROM projects WHERE slug = ?", (thread.project_slug,)
            ).fetchone()
            projects.append(self._row_project(project_row) if project_row else None)
            source_links.append(
                bool(
                    conn.execute(
                        """
                        SELECT 1 FROM meta WHERE key = ?
                        UNION ALL
                        SELECT 1 FROM thread_source_links WHERE thread_id = ?
                          AND role IN ('migrated', 'consolidated') AND removed_at IS NULL
                        LIMIT 1
                        """,
                        (f"forge_issue:{tid}", tid),
                    ).fetchone()
                )
            )
        reason = merge_blocked_reason(*threads, *projects, has_source_links=any(source_links))
        return {
            "source": threads[0].model_dump(mode="json"),
            "target": threads[1].model_dump(mode="json"),
            "work_sources": [resolve_work_source(p, t).value for p, t in zip(projects, threads)],
            "merge_allowed": reason is None,
            "merge_blocked_reason": reason,
            "policy": "Keep target state; retain source state and history under original IDs.",
        }

    def thread_merge_preview(self, source_id: str, target_id: str) -> dict[str, Any]:
        with self._conn() as conn:
            conn.execute("BEGIN")
            return self._thread_merge_preview(conn, source_id, target_id)

    def approve_thread_merge(self, action_id: str) -> dict[str, Any]:
        """Validate the reviewed state and archive the source in one transaction."""
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
            if not row:
                raise KeyError(action_id)
            action = self._row_pending(row)
            if action.kind != PendingActionKind.merge_threads:
                raise ValueError("merge_action_required")
            if action.status != PendingActionStatus.pending:
                return {"already_resolved": True, "action": action.model_dump(mode="json")}
            preview = action.payload
            source_id, target_id = preview["source"]["id"], preview["target"]["id"]
            current = self._thread_merge_preview(conn, source_id, target_id)
            if not current["merge_allowed"]:
                raise ValueError(f"merge_refused:{current['merge_blocked_reason']}")
            current_review, saved_review = current.copy(), preview.copy()
            for snapshot in (current_review, saved_review):
                for side in ("source", "target"):
                    snapshot[side] = {
                        field: value for field, value in snapshot[side].items()
                        if field not in {"last_reminded_at", "triage_snooze_until"}
                    }
            if current_review != saved_review:
                raise ValueError("merge_preview_stale: review and request a new merge")
            now = utcnow().isoformat()
            conn.execute(
                "UPDATE threads SET merged_into = ?, status = 'dismissed', updated_at = ? "
                "WHERE id = ?",
                (target_id, now, source_id),
            )
            conn.execute("UPDATE threads SET updated_at = ? WHERE id = ?", (now, target_id))
            conn.execute(
                "INSERT INTO progress_notes (id, project_slug, content, created_at, thread_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    uuid4().hex,
                    current["target"]["project_slug"],
                    (
                        f"Human-confirmed merge: retained thread {source_id} under {target_id}; "
                        "target state kept, source history unchanged."
                    ),
                    now,
                    target_id,
                ),
            )
            event_ids = []
            for tid in (source_id, target_id):
                event_id = uuid4().hex
                event_ids.append(event_id)
                conn.execute(
                    "INSERT INTO activity_events (id, schema_version, event_type, created_at, "
                    "project_slug, work_id, thread_id, actor, source, idempotency_key, metadata) "
                    "VALUES (?, 1, 'thread.merged', ?, ?, ?, ?, 'ui', 'api', ?, ?)",
                    (
                        event_id,
                        now,
                        current["target"]["project_slug"],
                        target_id,
                        tid,
                        f"merge:{action_id}:{tid}",
                        json.dumps({"reason": "human_confirmed_merge"}),
                    ),
                )
            conn.execute(
                "UPDATE pending_actions SET status = 'approved', resolved_at = ? WHERE id = ?",
                (now, action_id),
            )
            resolved = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
        return {
            "approved": True,
            "_event_ids": event_ids,
            "action": self._row_pending(resolved).model_dump(mode="json"),
            "result": {
                "source_thread_id": source_id,
                "target_thread_id": target_id,
                "history_preserved": True,
                "remote_changed": False,
            },
        }

    def merged_thread_ids(self, target_id: str) -> list[str]:
        with self._conn() as conn:
            rows = conn.execute(
                "WITH RECURSIVE retained(id) AS (SELECT id FROM threads WHERE id = ? "
                "UNION SELECT t.id FROM threads t JOIN retained r ON t.merged_into = r.id) "
                "SELECT id FROM retained ORDER BY id",
                (target_id,),
            ).fetchall()
        return [row["id"] for row in rows]

    def resolve_pending_action(
        self, action_id: str, status: PendingActionStatus
    ) -> PendingAction | None:
        if status not in (PendingActionStatus.approved, PendingActionStatus.rejected):
            raise ValueError("invalid_status")
        now = utcnow().isoformat()
        with self._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
            if not row:
                return None
            if row["status"] != PendingActionStatus.pending.value:
                return self._row_pending(row)
            conn.execute(
                """
                UPDATE pending_actions SET status = ?, resolved_at = ? WHERE id = ?
                """,
                (status.value, now, action_id),
            )
            out = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
        return self._row_pending(out) if out else None

    def count_open(self) -> int:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM threads WHERE status = ?",
                (ThreadStatus.open.value,),
            ).fetchone()
        return int(row["c"]) if row else 0

    def count_status(self, status: ThreadStatus) -> int:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM threads WHERE status = ?",
                (status.value,),
            ).fetchone()
        return int(row["c"]) if row else 0

    def _row_project(self, row: sqlite3.Row) -> Project:
        raw_paths = row["workspace_paths"] or "[]"
        try:
            paths = json.loads(raw_paths)
        except json.JSONDecodeError:
            paths = []
        if not isinstance(paths, list):
            paths = []
        raw_tags = dict(row).get("tags") or "[]"
        try:
            tags = json.loads(raw_tags)
        except json.JSONDecodeError:
            tags = []
        if not isinstance(tags, list):
            tags = []
        from adhd_hub.models import normalize_project_tags

        return Project(
            slug=row["slug"],
            title=row["title"],
            description=row["description"],
            repo_url=dict(row).get("repo_url"),
            workspace_paths=[str(p) for p in paths],
            tags=normalize_project_tags([str(t) for t in tags]),
            parent_slug=dict(row).get("parent_slug") or None,
            sort_order=int(dict(row).get("sort_order") or 0),
            default_energy=EnergyLevel(row["default_energy"] or "unknown"),
            default_work_source=WorkSource(
                dict(row).get("default_work_source") or WorkSource.local.value
            ),
            forge_owner=row["forge_owner"],
            forge_repo=row["forge_repo"],
            forge_wiki_path=row["forge_wiki_path"],
            forge_project_id=dict(row).get("forge_project_id"),
            forge_connection_profile_id=dict(row).get("forge_connection_profile_id"),
            archived_at=(
                datetime.fromisoformat(row["archived_at"])
                if dict(row).get("archived_at")
                else None
            ),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def upsert_project(self, payload: ProjectUpsert) -> Project:
        now = utcnow()
        slug = slugify(payload.slug or payload.title)
        paths = []
        for p in payload.workspace_paths:
            n = normalize_workspace_path(p)
            if n and n not in paths:
                paths.append(n)
        with self._conn() as conn:
            existing = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
            if existing:
                # Merge paths
                try:
                    old = json.loads(existing["workspace_paths"] or "[]")
                except json.JSONDecodeError:
                    old = []
                merged = list(dict.fromkeys([*(str(x) for x in old), *paths]))
                repo_url = (
                    payload.repo_url
                    if "repo_url" in payload.model_fields_set
                    else dict(existing).get("repo_url")
                )
                default_work_source = (
                    payload.default_work_source.value
                    if payload.default_work_source is not None
                    else (dict(existing).get("default_work_source") or WorkSource.local.value)
                )
                if "tags" in payload.model_fields_set:
                    tags_json = json.dumps(payload.tags or [])
                else:
                    tags_json = dict(existing).get("tags") or "[]"
                if "parent_slug" in payload.model_fields_set:
                    parent_slug = slugify(payload.parent_slug) if payload.parent_slug else None
                else:
                    parent_slug = dict(existing).get("parent_slug") or None
                if "sort_order" in payload.model_fields_set and payload.sort_order is not None:
                    sort_order = int(payload.sort_order)
                else:
                    sort_order = int(dict(existing).get("sort_order") or 0)
                conn.execute(
                    """
                    UPDATE projects SET
                        title = ?, description = COALESCE(?, description), repo_url = ?,
                        workspace_paths = ?, tags = ?, parent_slug = ?, sort_order = ?,
                        default_energy = ?,
                        default_work_source = ?,
                        forge_owner = COALESCE(?, forge_owner),
                        forge_repo = COALESCE(?, forge_repo),
                        forge_wiki_path = COALESCE(?, forge_wiki_path),
                        forge_project_id = COALESCE(?, forge_project_id),
                        forge_connection_profile_id = ?,
                        updated_at = ?
                    WHERE slug = ?
                    """,
                    (
                        payload.title,
                        payload.description,
                        repo_url,
                        json.dumps(merged),
                        tags_json,
                        parent_slug,
                        sort_order,
                        payload.default_energy.value,
                        default_work_source,
                        payload.forge_owner,
                        payload.forge_repo,
                        payload.forge_wiki_path,
                        payload.forge_project_id,
                        (
                            payload.forge_connection_profile_id
                            if "forge_connection_profile_id" in payload.model_fields_set
                            else dict(existing).get("forge_connection_profile_id")
                        ),
                        now.isoformat(),
                        slug,
                    ),
                )
            else:
                parent_slug = (
                    slugify(payload.parent_slug) if payload.parent_slug else None
                )
                if "sort_order" in payload.model_fields_set and payload.sort_order is not None:
                    sort_order = int(payload.sort_order)
                else:
                    sibling_row = conn.execute(
                        """
                        SELECT COALESCE(MAX(sort_order), -1) AS m FROM projects
                        WHERE IFNULL(parent_slug, '') = IFNULL(?, '')
                        """,
                        (parent_slug,),
                    ).fetchone()
                    sort_order = int(sibling_row["m"] if sibling_row else -1) + 1
                conn.execute(
                    """
                    INSERT INTO projects (
                        slug, title, description, repo_url, workspace_paths, tags,
                        parent_slug, sort_order,
                        default_energy,
                        default_work_source,
                        forge_owner, forge_repo, forge_wiki_path, forge_project_id,
                        forge_connection_profile_id,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slug,
                        payload.title,
                        payload.description,
                        payload.repo_url,
                        json.dumps(paths),
                        json.dumps(payload.tags or []),
                        parent_slug,
                        sort_order,
                        payload.default_energy.value,
                        (payload.default_work_source or WorkSource.local).value,
                        payload.forge_owner,
                        payload.forge_repo,
                        payload.forge_wiki_path,
                        payload.forge_project_id,
                        payload.forge_connection_profile_id,
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slug,)).fetchone()
        assert row is not None
        return self._row_project(row)

    def get_project(self, slug: str) -> Project | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (slugify(slug),)).fetchone()
        return self._row_project(row) if row else None

    def list_projects(
        self, limit: int = 200, *, include_archived: bool = False
    ) -> list[Project]:
        with self._conn() as conn:
            if include_archived:
                rows = conn.execute(
                    """
                    SELECT * FROM projects
                    ORDER BY sort_order ASC, title COLLATE NOCASE ASC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM projects
                    WHERE archived_at IS NULL
                    ORDER BY sort_order ASC, title COLLATE NOCASE ASC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [self._row_project(r) for r in rows]

    def project_last_touch_by_slug(self) -> dict[str, str]:
        """Max thread updated_at per project_slug (ISO strings)."""
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT COALESCE(NULLIF(project_slug, ''), 'unclassified') AS slug,
                       MAX(updated_at) AS last_touch
                FROM threads
                GROUP BY COALESCE(NULLIF(project_slug, ''), 'unclassified')
                """
            ).fetchall()
        return {
            str(row["slug"]): str(row["last_touch"])
            for row in rows
            if row["last_touch"]
        }

    def set_project_archived(self, slug: str, *, archived: bool) -> Project:
        safe = slugify(slug)
        now = utcnow()
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
            if not row:
                raise KeyError(safe)
            conn.execute(
                """
                UPDATE projects SET archived_at = ?, updated_at = ? WHERE slug = ?
                """,
                (now.isoformat() if archived else None, now.isoformat(), safe),
            )
            if archived:
                # Children become top-level when the parent is archived.
                conn.execute(
                    """
                    UPDATE projects SET parent_slug = NULL, updated_at = ?
                    WHERE parent_slug = ?
                    """,
                    (now.isoformat(), safe),
                )
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
        assert row is not None
        return self._row_project(row)

    def count_project_children(self, slug: str) -> int:
        safe = slugify(slug)
        with self._conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM projects WHERE parent_slug = ?",
                (safe,),
            ).fetchone()
        return int(row["n"] if row else 0)

    def list_child_slugs(self, slug: str) -> list[str]:
        safe = slugify(slug)
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT slug FROM projects
                WHERE parent_slug = ?
                ORDER BY sort_order ASC, title COLLATE NOCASE
                """,
                (safe,),
            ).fetchall()
        return [str(r["slug"]) for r in rows]

    def project_children_map(self) -> dict[str, list[str]]:
        """Parent slug → child slugs from one projects-table read (for rail aggregation)."""
        with self._conn() as conn:
            rows = conn.execute("SELECT slug, parent_slug FROM projects").fetchall()
        children: dict[str, list[str]] = {}
        for row in rows:
            parent = row["parent_slug"]
            if parent:
                children.setdefault(str(parent), []).append(str(row["slug"]))
        return children

    def project_scope_slugs(
        self,
        slug: str,
        *,
        children: dict[str, list[str]] | None = None,
    ) -> list[str]:
        """Return ``slug`` plus all nested descendants via ``parent_slug`` (any depth).

        Unregistered / inbox-style slugs with no registry row still return ``[slug]``
        so leaf filtering stays exact. Includes archived descendants so organising
        parents keep descendant work visible when selected.

        Pass a prebuilt ``children`` map (from :meth:`project_children_map`) when
        expanding many roots so the projects table is read once.
        """
        safe = slugify(slug)
        if not safe:
            return []
        tree = self.project_children_map() if children is None else children
        out: list[str] = []
        seen: set[str] = set()
        stack = [safe]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            out.append(cur)
            # Preserve sibling order from list_child_slugs (title/sort_order) when present.
            kids = tree.get(cur, [])
            # Reverse so first child is processed next when using stack LIFO + extend reverse.
            stack.extend(reversed(kids))
        return out

    def move_project(
        self,
        slug: str,
        *,
        parent_slug: str | None,
        before_slug: str | None = None,
    ) -> Project:
        """Set parent and insert among siblings (before_slug or append)."""
        safe = slugify(slug)
        parent_key = slugify(parent_slug) if parent_slug else None
        before_key = slugify(before_slug) if before_slug else None
        now = utcnow().isoformat()
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
            if not row:
                raise KeyError(safe)
            if parent_key:
                parent_row = conn.execute(
                    "SELECT slug FROM projects WHERE slug = ?", (parent_key,)
                ).fetchone()
                if not parent_row:
                    raise ValueError("parent_not_found")
            # Sibling list for the destination parent, excluding the moved row.
            if parent_key is None:
                siblings = conn.execute(
                    """
                    SELECT slug FROM projects
                    WHERE parent_slug IS NULL AND slug != ?
                    ORDER BY sort_order ASC, title COLLATE NOCASE
                    """,
                    (safe,),
                ).fetchall()
            else:
                siblings = conn.execute(
                    """
                    SELECT slug FROM projects
                    WHERE parent_slug = ? AND slug != ?
                    ORDER BY sort_order ASC, title COLLATE NOCASE
                    """,
                    (parent_key, safe),
                ).fetchall()
            order = [str(r["slug"]) for r in siblings]
            if before_key:
                if before_key == safe:
                    raise ValueError("invalid_before_slug")
                if before_key not in order:
                    raise ValueError("before_not_sibling")
                insert_at = order.index(before_key)
                order.insert(insert_at, safe)
            else:
                order.append(safe)
            conn.execute(
                """
                UPDATE projects SET parent_slug = ?, updated_at = ? WHERE slug = ?
                """,
                (parent_key, now, safe),
            )
            for index, sibling_slug in enumerate(order):
                conn.execute(
                    """
                    UPDATE projects SET sort_order = ?, updated_at = ? WHERE slug = ?
                    """,
                    (index, now, sibling_slug),
                )
            out = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
        assert out is not None
        return self._row_project(out)

    def set_project_forge_connection_profile(
        self, slug: str, profile_id: str | None
    ) -> Project:
        safe = slugify(slug)
        now = utcnow()
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
            if not row:
                raise KeyError(safe)
            conn.execute(
                """
                UPDATE projects
                SET forge_connection_profile_id = ?, updated_at = ?
                WHERE slug = ?
                """,
                (profile_id, now.isoformat(), safe),
            )
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
        assert row is not None
        return self._row_project(row)

    def count_projects_with_forge_connection_profile(self, profile_id: str) -> int:
        with self._conn() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS n FROM projects
                WHERE forge_connection_profile_id = ?
                """,
                (profile_id,),
            ).fetchone()
        return int(row["n"] if row else 0)

    def resolve_project_by_workspace(self, workspace_path: str | None) -> Project | None:
        norm = normalize_workspace_path(workspace_path)
        if not norm:
            return None
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM projects").fetchall()
        best: Project | None = None
        best_len = -1
        for row in rows:
            proj = self._row_project(row)
            for p in proj.workspace_paths:
                np = normalize_workspace_path(p)
                if not np:
                    continue
                if (norm == np or norm.startswith(np + "/") or np.startswith(norm + "/")) and len(
                    np
                ) > best_len:
                    best = proj
                    best_len = len(np)
        if best:
            return best
        # Fallback: match basename to slug
        base = workspace_basename(workspace_path)
        if base:
            return self.get_project(slugify(base))
        return None

    def ensure_project_for_slug(
        self,
        slug: str,
        *,
        title: str | None = None,
        workspace_path: str | None = None,
    ) -> Project:
        existing = self.get_project(slug)
        paths = [workspace_path] if workspace_path else []
        if existing:
            if workspace_path:
                return self.upsert_project(
                    ProjectUpsert(
                        slug=existing.slug,
                        title=existing.title,
                        description=existing.description,
                        repo_url=existing.repo_url,
                        workspace_paths=paths,
                        default_energy=existing.default_energy,
                        default_work_source=existing.default_work_source,
                        forge_owner=existing.forge_owner,
                        forge_repo=existing.forge_repo,
                        forge_wiki_path=existing.forge_wiki_path,
                        forge_project_id=existing.forge_project_id,
                        forge_connection_profile_id=existing.forge_connection_profile_id,
                    )
                )
            return existing
        display = title or slug.replace("-", " ").title()
        return self.upsert_project(ProjectUpsert(slug=slug, title=display, workspace_paths=paths))

    def rename_project(
        self,
        old_slug: str,
        new_slug: str,
        *,
        title: str | None = None,
    ) -> Project:
        old = slugify(old_slug)
        new = slugify(new_slug)
        if not new:
            raise ValueError("invalid_slug")
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (old,)).fetchone()
            if not row:
                raise KeyError("not_found")
            if old != new:
                clash = conn.execute("SELECT 1 FROM projects WHERE slug = ?", (new,)).fetchone()
                if clash:
                    raise ValueError("conflict")
            now = utcnow().isoformat()
            new_title = title or row["title"]
            if old == new:
                conn.execute(
                    "UPDATE projects SET title = ?, updated_at = ? WHERE slug = ?",
                    (new_title, now, old),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO projects (
                        slug, title, description, repo_url, workspace_paths, tags,
                        parent_slug, sort_order,
                        default_energy, default_work_source,
                        forge_owner, forge_repo, forge_wiki_path, forge_project_id,
                        forge_connection_profile_id, archived_at,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new,
                        new_title,
                        row["description"],
                        dict(row).get("repo_url"),
                        row["workspace_paths"],
                        row["tags"],
                        dict(row).get("parent_slug"),
                        int(dict(row).get("sort_order") or 0),
                        row["default_energy"],
                        dict(row).get("default_work_source") or WorkSource.local.value,
                        row["forge_owner"],
                        row["forge_repo"],
                        row["forge_wiki_path"],
                        dict(row).get("forge_project_id"),
                        dict(row).get("forge_connection_profile_id"),
                        dict(row).get("archived_at"),
                        row["created_at"],
                        now,
                    ),
                )
                # Keep child parent links pointing at the renamed slug.
                conn.execute(
                    "UPDATE projects SET parent_slug = ? WHERE parent_slug = ?",
                    (new, old),
                )
                conn.execute(
                    "UPDATE threads SET project_slug = ? WHERE project_slug = ?",
                    (new, old),
                )
                conn.execute(
                    "UPDATE progress_notes SET project_slug = ? WHERE project_slug = ?",
                    (new, old),
                )
                conn.execute(
                    "UPDATE backlog_policies SET project_slug = ? WHERE project_slug = ?",
                    (new, old),
                )
                conn.execute("DELETE FROM projects WHERE slug = ?", (old,))
            out = conn.execute("SELECT * FROM projects WHERE slug = ?", (new,)).fetchone()
        assert out is not None
        return self._row_project(out)

    def delete_project(self, slug: str) -> dict[str, Any]:
        """Remove project registry row; clear thread/progress slug refs. Does not wipe wiki."""
        safe = slugify(slug)
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM projects WHERE slug = ?", (safe,)).fetchone()
            if not row:
                raise KeyError("not_found")
            thread_count = conn.execute(
                "SELECT COUNT(*) AS c FROM threads WHERE project_slug = ?",
                (safe,),
            ).fetchone()
            open_count = conn.execute(
                "SELECT COUNT(*) AS c FROM threads WHERE project_slug = ? AND status = 'open'",
                (safe,),
            ).fetchone()
            conn.execute(
                "UPDATE threads SET project_slug = NULL WHERE project_slug = ?",
                (safe,),
            )
            conn.execute(
                "UPDATE progress_notes SET project_slug = ? WHERE project_slug = ?",
                (f"deleted:{safe}", safe),
            )
            conn.execute("DELETE FROM projects WHERE slug = ?", (safe,))
        return {
            "deleted": safe,
            "threads_cleared": int(thread_count["c"]) if thread_count else 0,
            "open_threads_cleared": int(open_count["c"]) if open_count else 0,
        }

    def delete_threads_by_ids(self, thread_ids: list[str]) -> int:
        """Hard-delete specific threads (sample-pack revert only)."""
        ids = [tid for tid in thread_ids if tid]
        if not ids:
            return 0
        placeholders = ", ".join("?" for _ in ids)
        with self._conn() as conn:
            cur = conn.execute(
                f"DELETE FROM threads WHERE id IN ({placeholders})",
                ids,
            )
            return int(cur.rowcount)

    def delete_progress_notes_for_slugs(self, slugs: list[str]) -> int:
        cleaned = [slugify(s) for s in slugs if s and slugify(s)]
        if not cleaned:
            return 0
        placeholders = ", ".join("?" for _ in cleaned)
        with self._conn() as conn:
            cur = conn.execute(
                f"DELETE FROM progress_notes WHERE project_slug IN ({placeholders})",
                cleaned,
            )
            return int(cur.rowcount)

    def backdate_thread(self, thread_id: str, updated_at_iso: str) -> int:
        """Set updated_at on one thread (sample Quiet check-in)."""
        if not thread_id:
            return 0
        with self._conn() as conn:
            cur = conn.execute(
                "UPDATE threads SET updated_at = ?, last_reminded_at = NULL, "
                "triage_snooze_until = NULL WHERE id = ?",
                (updated_at_iso, thread_id),
            )
            return int(cur.rowcount)

    def thread_counts_by_project(self) -> dict[str, dict[str, int]]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT COALESCE(project_slug, '') AS slug, status, COUNT(*) AS c
                FROM threads GROUP BY COALESCE(project_slug, ''), status
                """
            ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            slug = row["slug"] or "unclassified"
            bucket = out.setdefault(slug, {"open": 0, "blocked": 0, "done": 0, "dismissed": 0})
            status = row["status"]
            if status in bucket:
                bucket[status] = int(row["c"])
        return out

    def list_insight_event_rows(
        self,
        *,
        since_iso: str,
        event_types: list[str],
    ) -> list[dict[str, Any]]:
        """Raw activity rows for insights aggregation (excludes forge.* at call site).

        ``since_iso`` may be local-offset; it is normalized to UTC before the
        TEXT compare so rows stored via ``utcnow_iso()`` are not dropped.
        """
        types = [t for t in event_types if t]
        if not types:
            return []
        since_dt = datetime.fromisoformat(since_iso)
        if since_dt.tzinfo is None:
            since_dt = since_dt.replace(tzinfo=UTC)
        since_utc = since_dt.astimezone(UTC).isoformat()
        placeholders = ",".join("?" for _ in types)
        sql = (
            f"SELECT event_type, created_at, project_slug FROM activity_events "
            f"WHERE created_at >= ? AND event_type IN ({placeholders}) "
            "ORDER BY created_at, id"
        )
        params: list[Any] = [since_utc, *types]
        with self._conn() as conn:
            rows = list(conn.execute(sql, params).fetchall())
        return [
            {
                "event_type": row["event_type"],
                "created_at": row["created_at"],
                "project_slug": row["project_slug"],
            }
            for row in rows
        ]

    def analytics_added_done(self, days: int = 14, timezone: str = "UTC") -> list[dict[str, Any]]:
        """Per-day created vs completed from the activity ledger (Slice A)."""
        from datetime import timedelta

        from adhd_hub.insights import INSIGHT_EVENT_TYPES, aggregate_insight_rows
        from adhd_hub.timeutil import resolve_zone

        zone = resolve_zone(timezone)
        now = utcnow().astimezone(zone)
        days = max(1, min(int(days), 90))
        start = (now - timedelta(days=days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        rows = self.list_insight_event_rows(
            since_iso=start.astimezone(UTC).isoformat(),
            event_types=sorted(INSIGHT_EVENT_TYPES),
        )
        return aggregate_insight_rows(
            rows, timezone=timezone, chart_days=days, as_of=now.date()
        )["added_vs_finished"]

    def done_counts(self, timezone: str = "UTC") -> dict[str, int]:
        from datetime import timedelta

        from adhd_hub.timeutil import resolve_zone

        zone = resolve_zone(timezone)
        now = utcnow().astimezone(zone)
        today = now.date()
        week_start = today - timedelta(days=today.weekday())
        done_today = 0
        done_week = 0
        streak_days: set = set()
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT updated_at FROM threads WHERE status = ?",
                (ThreadStatus.done.value,),
            ).fetchall()
        for row in rows:
            try:
                d = datetime.fromisoformat(row["updated_at"]).astimezone(zone).date()
            except ValueError:
                continue
            if d == today:
                done_today += 1
            if week_start <= d <= today:
                done_week += 1
            streak_days.add(d)
        streak = 0
        cursor = today
        while cursor in streak_days:
            streak += 1
            cursor = cursor - timedelta(days=1)
        return {
            "done_today": done_today,
            "done_week": done_week,
            "day_streak": streak,
            "done_total": len(rows),
        }
