"""SQLite changes for an approved local backlog item."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING

from adhd_hub.backlog.models import Disposition
from adhd_hub.backlog.scanner import ScanReadError, digest
from adhd_hub.backlog.snapshots import load_snapshot, save_snapshot
from adhd_hub.forge.thread_refresh import content_hash, issue_snapshot
from adhd_hub.store import item_id, utcnow

if TYPE_CHECKING:
    from adhd_hub.backlog.models import DraftItem, DraftPlan, ScanItem, SourceIdentity
    from adhd_hub.backlog.snapshots import Snapshot

_IDENTITY = ("provider", "host", "owner", "repo", "issue_number")
_PRIMARY_IDENTITY = tuple(f"external_{column}" for column in _IDENTITY)
_PRIMARY_COLUMNS = (
    *_PRIMARY_IDENTITY,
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
    "source_title_derived",
)
_SOURCE_TOOLS = frozenset({"codex", "chatgpt", "cursor", "claude", "claude-code", "openclaw"})
_ROLES = {
    Disposition.mirror: "primary",
    Disposition.migrate: "migrated",
    Disposition.consolidate: "consolidated",
    Disposition.reference: "reference",
}


class LocalApplyError(ValueError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def init_links(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS thread_source_links (
            id TEXT PRIMARY KEY,
            thread_id TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN ('migrated','consolidated','reference')),
            provider TEXT NOT NULL, host TEXT NOT NULL, owner TEXT NOT NULL, repo TEXT NOT NULL,
            issue_number INTEGER NOT NULL,
            canonical_url TEXT NOT NULL,
            snapshot_id TEXT REFERENCES forge_issue_snapshots(id) ON DELETE RESTRICT,
            previous_primary TEXT,
            plan_id TEXT, plan_item_id TEXT,
            created_at TEXT NOT NULL, created_by TEXT,
            removed_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_tsl_thread ON thread_source_links(thread_id);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_tsl_retained_identity
            ON thread_source_links(provider, host, owner, repo, issue_number)
            WHERE role IN ('migrated','consolidated') AND removed_at IS NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS idx_tsl_reference_once
            ON thread_source_links(thread_id, provider, host, owner, repo, issue_number)
            WHERE role = 'reference' AND removed_at IS NULL;
    """)


def _identity(identity: SourceIdentity) -> tuple:
    return identity.provider, identity.host, identity.owner, identity.repo, identity.number


def _where(columns: tuple[str, ...]) -> str:
    return " AND ".join(f"{column} = ?" for column in columns)


def _primary(conn, identity):
    return conn.execute(
        f"SELECT * FROM threads WHERE {_where(_PRIMARY_IDENTITY)}", _identity(identity)
    ).fetchone()


def _check_project(conn, slug):
    project = conn.execute("SELECT archived_at FROM projects WHERE slug = ?", (slug,)).fetchone()
    if project is None or project["archived_at"] is not None:
        raise LocalApplyError("invalid_project")


def _thread(conn, thread_id):
    return conn.execute("SELECT * FROM threads WHERE id = ?", (thread_id,)).fetchone()


def _thread_revision(thread):
    values = dict(thread)
    values.pop("updated_at")
    values.pop("last_reminded_at")
    return digest(values)


def _require_destination(thread, project, *, unfinished=True):
    if thread is None or thread["project_slug"] != project or thread["merged_into"]:
        raise LocalApplyError("invalid_destination")
    if unfinished and thread["status"] not in {"open", "blocked"}:
        raise LocalApplyError("destination_finished")


def _legacy_mapping(conn, thread_id):
    row = conn.execute(
        "SELECT value FROM meta WHERE key = ?", (f"forge_issue:{thread_id}",)
    ).fetchone()
    return row["value"] if row else None


def _write_mapping(conn, thread_id, mapping):
    key = f"forge_issue:{thread_id}"
    if mapping is None:
        conn.execute("DELETE FROM meta WHERE key = ?", (key,))
    else:
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (key, mapping))


def _write_thread(conn, thread_id, values):
    conn.execute(
        f"UPDATE threads SET {', '.join(f'{column} = ?' for column in values)} WHERE id = ?",
        (*values.values(), thread_id),
    )


def _clear_primary(conn, thread_id, work_source):
    _write_thread(
        conn,
        thread_id,
        {
            **dict.fromkeys(_PRIMARY_COLUMNS),
            "source_title_derived": 0,
            "work_source": work_source,
        },
    )


def _has_primary_fields(thread):
    return any(thread[column] not in (None, 0, "{}", "[]") for column in _PRIMARY_COLUMNS)


def _create_thread(conn, plan, item, source, thread_id, now):
    mirror = item.disposition == Disposition.mirror
    fields = source.structured if mirror else item.proposed_fields
    title = issue_snapshot({"title": source.title})["summary"]
    if not mirror:
        title = item.proposed_fields.title or title
    if not title:
        raise LocalApplyError("empty_title")
    source_tool = next(
        (
            value
            for label in source.labels
            if (value := label.removeprefix("source:").strip().lower()) in _SOURCE_TOOLS
            and label.startswith("source:")
        ),
        "forge-inbox" if mirror else "forge-migration",
    )
    conn.execute(
        """INSERT INTO threads (
            id, summary, status, energy, source_tool, project_slug, origin, created_at, updated_at,
            goal, focus, next_steps, blocked_reason, resume_step, work_source
        ) VALUES (?, ?, ?, 'unknown', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            thread_id,
            title,
            "blocked" if not mirror and fields.blocked_reason else "open",
            source_tool,
            plan.project_slug,
            "forge-inbox" if mirror else "forge-migration",
            now,
            now,
            fields.goal,
            fields.focus,
            json.dumps(fields.next_steps),
            fields.blocked_reason,
            fields.resume_step,
            "local",
        ),
    )


def _add_note(conn, note_id, project, thread_id, content, now):
    conn.execute(
        "INSERT INTO progress_notes (id, project_slug, thread_id, content, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (note_id, project, thread_id, content, now),
    )


def _source_note_id(link_id):
    return item_id("fbm-source-note", link_id)


def _source_note(role, source, snapshot_id):
    identity = source.identity
    verb = "Migrated from" if role == "migrated" else "Consolidated from"
    source_name = f"{identity.owner}/{identity.repo}#{identity.number}"
    parts = [f'{verb} {source_name} "{source.title}" (snapshot {snapshot_id}).']
    fields = source.structured
    for label, value in (
        ("Goal", fields.goal),
        ("Focus", fields.focus),
        ("Next", "\n- " + "\n- ".join(fields.next_steps) if fields.next_steps else None),
        ("Blocked", fields.blocked_reason),
        ("Resume", fields.resume_step),
    ):
        if value:
            parts.append(f"{label}: {value}")
    return "\n".join(parts)


def _role(disposition, create):
    if disposition == Disposition.consolidate and create:
        return "migrated"
    return _ROLES[disposition]


def apply_local(
    conn: sqlite3.Connection,
    *,
    plan: DraftPlan,
    item: DraftItem,
    source: ScanItem,
    snapshot: Snapshot,
    destination: str,
    create: bool,
    operation_id: str,
) -> dict:
    """Persist the selected item in the caller's write transaction."""
    from adhd_hub.backlog.migration_events import record_event

    if not conn.in_transaction:
        raise RuntimeError("write_transaction_required")
    disposition = item.disposition
    role = _role(disposition, create)
    issue = snapshot.issue
    if not snapshot.complete:
        raise LocalApplyError("incomplete_snapshot")
    if (
        source.identity != issue.identity
        or item.issue_number != issue.identity.number
        or source.source_revision != item.source_revision
        or issue.source_revision != item.source_revision
        or source.canonical_url != issue.canonical_url
    ):
        raise LocalApplyError("source_changed")
    _check_project(conn, plan.project_slug)
    identity = _identity(issue.identity)
    primary = _primary(conn, issue.identity)
    retains = role in {"migrated", "consolidated"}
    retained = conn.execute(
        f"SELECT threads.project_slug FROM thread_source_links AS links "
        f"LEFT JOIN threads ON threads.id = links.thread_id WHERE {_where(_IDENTITY)} "
        "AND links.removed_at IS NULL AND links.role IN ('migrated', 'consolidated')",
        identity,
    ).fetchone()
    if any(
        row is not None and row["project_slug"] != plan.project_slug for row in (primary, retained)
    ):
        raise LocalApplyError("source_project_conflict")
    if retained and (retains or role == "primary"):
        raise LocalApplyError("source_already_associated")
    if primary is not None and disposition == Disposition.consolidate:
        raise LocalApplyError("source_already_primary")
    if primary is not None and role in {"migrated", "primary"}:
        _require_destination(primary, plan.project_slug)
        if destination != primary["id"] and (
            not create or (role == "migrated" and source.linked_thread_id != primary["id"])
        ):
            raise LocalApplyError("source_already_primary")
        destination, create = primary["id"], False
    mapping = _legacy_mapping(conn, destination)
    thread = _thread(conn, destination)
    if create:
        if (
            thread is not None
            or mapping is not None
            or conn.execute(
                "SELECT 1 FROM thread_source_links WHERE thread_id = ? "
                "UNION ALL SELECT 1 FROM progress_notes WHERE thread_id = ? LIMIT 1",
                (destination, destination),
            ).fetchone()
        ):
            raise LocalApplyError("destination_id_collision")
    else:
        _require_destination(thread, plan.project_slug)
        if role != "reference" and thread["source_sync_state"] == "conflicted":
            raise LocalApplyError("source_conflict")
    if role != "reference" and (source.source_conflict or issue.source_conflict):
        raise LocalApplyError("source_conflict")

    previous_primary = None
    previous_work_source = None
    if role == "migrated" and not create:
        if primary is None or thread["origin"] not in {"forge-inbox", "forge-import"}:
            raise LocalApplyError("handoff_unavailable")
        if mapping not in (None, str(issue.identity.number)):
            raise LocalApplyError("source_conflict")
        previous_primary = {column: thread[column] for column in (*_PRIMARY_COLUMNS, "work_source")}
        previous_primary["legacy_mapping"] = mapping
    if role == "primary" and primary is None and not create:
        if _has_primary_fields(thread) or mapping is not None:
            raise LocalApplyError("source_conflict")
        previous_work_source = thread["work_source"]

    same_link = conn.execute(
        f"SELECT * FROM thread_source_links WHERE thread_id = ? AND {_where(_IDENTITY)} "
        "AND removed_at IS NULL",
        (destination, *identity),
    ).fetchone()
    if same_link and (role != "reference" or same_link["role"] != "reference"):
        raise LocalApplyError("source_already_associated")
    if role == "reference" and primary is not None and primary["id"] == destination:
        raise LocalApplyError("source_already_primary")

    snapshot_id = save_snapshot(conn, snapshot)
    if same_link:
        return {
            "thread_id": destination,
            "link_id": same_link["id"],
            "snapshot_id": snapshot_id,
            "role": role,
            "created_thread": False,
            "changed": False,
        }
    if role == "primary" and primary is not None:
        return {
            "thread_id": destination,
            "snapshot_id": snapshot_id,
            "role": role,
            "created_thread": False,
            "changed": False,
        }

    now = utcnow().isoformat()
    if create:
        _create_thread(conn, plan, item, source, destination, now)
    key = f"fbm:{operation_id}:{item.issue_number}"
    link_id = note_id = None
    if role == "primary":
        _write_thread(
            conn,
            destination,
            {
                **dict(zip(_PRIMARY_IDENTITY, identity, strict=True)),
                "work_source": issue.identity.provider,
                "external_issue_state": issue.state,
                "external_updated_at": issue.updated_at.isoformat() if issue.updated_at else None,
                "external_labels": json.dumps(issue.labels),
                "source_issue_url": issue.canonical_url,
                "source_imported_at": now,
                "source_content_hash": content_hash(snapshot.raw.get("body") or ""),
                "source_snapshot": json.dumps(issue_snapshot(snapshot.raw)),
                "source_sync_state": "current",
                "source_title_derived": int(create),
            },
        )
        _write_mapping(conn, destination, str(issue.identity.number))
    else:
        if previous_primary is not None:
            _clear_primary(conn, destination, "local")
            _write_mapping(conn, destination, None)
        link_id = item_id(f"{key}:link")
        conn.execute(
            """INSERT INTO thread_source_links (
                id, thread_id, role, provider, host, owner, repo, issue_number, canonical_url,
                snapshot_id, previous_primary, plan_id, plan_item_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                link_id,
                destination,
                role,
                *identity,
                issue.canonical_url,
                snapshot_id,
                json.dumps(previous_primary) if previous_primary is not None else None,
                plan.plan_id,
                item_id(plan.plan_id, str(item.issue_number)),
                now,
            ),
        )
        if retains:
            note_id = _source_note_id(link_id)
            _add_note(
                conn,
                note_id,
                plan.project_slug,
                destination,
                _source_note(role, source, snapshot_id),
                now,
            )

    events = [
        "thread.source_authority_transferred"
        if previous_primary is not None
        else "thread.source_linked"
    ]
    if create:
        events.insert(0, "thread.created")
    event_ids = [
        record_event(
            conn,
            event,
            plan.project_slug,
            f"{key}:{event}",
            thread_id=destination,
            metadata={"role": role, "issue_number": item.issue_number},
        )
        for event in events
    ]
    return {
        "thread_id": destination,
        "link_id": link_id,
        "snapshot_id": snapshot_id,
        "note_id": note_id,
        "event_ids": event_ids,
        "role": role,
        "created_thread": create,
        "changed": True,
        "handoff": previous_primary is not None,
        "previous_work_source": previous_work_source,
        "thread_revision": _thread_revision(_thread(conn, destination)),
    }


def verify_local(
    conn: sqlite3.Connection, *, plan: DraftPlan, item: DraftItem, result: dict
) -> Snapshot:
    """Rehash the immutable snapshot and check the persisted association."""
    _check_project(conn, plan.project_slug)
    try:
        snapshot = load_snapshot(conn, result["snapshot_id"])
    except ScanReadError as exc:
        raise LocalApplyError(exc.code) from None
    if snapshot is None or not snapshot.complete:
        raise LocalApplyError("snapshot_not_verified")
    issue = snapshot.issue
    if issue.identity.number != item.issue_number or issue.source_revision != item.source_revision:
        raise LocalApplyError("snapshot_not_verified")
    thread_id = result["thread_id"]
    thread = _thread(conn, thread_id)
    _require_destination(thread, plan.project_slug, unfinished=False)
    role = _role(item.disposition, result["created_thread"])
    if result["role"] != role:
        raise LocalApplyError("association_not_verified")
    if role == "primary":
        if tuple(thread[column] for column in _PRIMARY_IDENTITY) != _identity(issue.identity):
            raise LocalApplyError("association_not_verified")
    else:
        link = conn.execute(
            "SELECT * FROM thread_source_links WHERE id = ?", (result.get("link_id"),)
        ).fetchone()
        if (
            link is None
            or link["removed_at"]
            or link["thread_id"] != thread_id
            or link["role"] != role
            or tuple(link[column] for column in _IDENTITY) != _identity(issue.identity)
            or link["canonical_url"] != issue.canonical_url
            or (
                result["changed"]
                and (
                    link["plan_id"] != plan.plan_id
                    or link["snapshot_id"] != result["snapshot_id"]
                    or link["plan_item_id"] != item_id(plan.plan_id, str(item.issue_number))
                )
            )
        ):
            raise LocalApplyError("association_not_verified")
        if role in {"migrated", "consolidated"}:
            note = conn.execute(
                "SELECT 1 FROM progress_notes WHERE id = ? AND project_slug = ? AND thread_id = ?",
                (result.get("note_id"), plan.project_slug, thread_id),
            ).fetchone()
            if note is None or result["note_id"] != _source_note_id(link["id"]):
                raise LocalApplyError("source_note_not_verified")
    return snapshot


def preview_detach(
    conn: sqlite3.Connection, *, plan: DraftPlan, item: DraftItem, result: dict
) -> dict:
    """Describe the reversible local change and bind approval to its current state."""
    if not result.get("changed"):
        raise LocalApplyError("detach_unavailable")
    snapshot = verify_local(conn, plan=plan, item=item, result=result)
    thread_id = result["thread_id"]
    thread = _thread(conn, thread_id)
    _require_destination(thread, plan.project_slug)
    revision = _thread_revision(thread)
    note_ids = [
        row[0]
        for row in conn.execute(
            "SELECT id FROM progress_notes WHERE thread_id = ? ORDER BY id", (thread_id,)
        )
    ]
    links = conn.execute(
        "SELECT id, previous_primary, removed_at FROM thread_source_links "
        "WHERE thread_id = ? ORDER BY id",
        (thread_id,),
    ).fetchall()
    mapping = _legacy_mapping(conn, thread_id)
    action = "dismiss" if result["created_thread"] else "unlink"
    if (
        result["created_thread"] or result["handoff"] or result["role"] == "primary"
    ) and revision != result["thread_revision"]:
        raise LocalApplyError("detach_destination_changed")
    if action == "dismiss":
        source_notes = {_source_note_id(link["id"]) for link in links}
        if any(note_id not in source_notes for note_id in note_ids):
            raise LocalApplyError("detach_destination_changed")
        if any(not link["removed_at"] and link["id"] != result["link_id"] for link in links):
            raise LocalApplyError("detach_other_sources")
        if result["role"] != "primary" and (_has_primary_fields(thread) or mapping is not None):
            raise LocalApplyError("detach_authority_conflict")
    if result["role"] == "primary" and mapping != str(snapshot.issue.identity.number):
        raise LocalApplyError("detach_authority_conflict")
    if result["handoff"]:
        previous = next(
            (row["previous_primary"] for row in links if row["id"] == result["link_id"]), None
        )
        if (
            _has_primary_fields(thread)
            or mapping is not None
            or _primary(conn, snapshot.issue.identity) is not None
        ):
            raise LocalApplyError("detach_authority_conflict")
        _previous_primary(previous, _identity(snapshot.issue.identity))
        action = "restore_primary"
    return {
        "thread_id": thread_id,
        "link_id": result.get("link_id"),
        "action": action,
        "revision": digest(
            {
                "thread": revision,
                "notes": note_ids,
                "links": [dict(row) for row in links],
                "mapping": mapping,
            }
        ),
    }


def _previous_primary(raw, identity):
    try:
        primary = json.loads(raw)
        mapping = primary.pop("legacy_mapping")
        if (
            set(primary) != {*_PRIMARY_COLUMNS, "work_source"}
            or tuple(primary[column] for column in _PRIMARY_IDENTITY) != identity
            or mapping not in (None, str(identity[-1]))
        ):
            raise ValueError
    except (TypeError, ValueError, KeyError, AttributeError):
        raise LocalApplyError("detach_authority_conflict") from None
    return primary, mapping


def detach_local(
    conn: sqlite3.Connection,
    *,
    plan: DraftPlan,
    item: DraftItem,
    result: dict,
    expected: dict,
    operation_id: str,
) -> dict:
    """Soft-remove the item association in the caller's write transaction."""
    from adhd_hub.backlog.migration_events import record_event

    if not conn.in_transaction:
        raise RuntimeError("write_transaction_required")
    current = preview_detach(conn, plan=plan, item=item, result=result)
    if current != expected:
        raise LocalApplyError("detach_destination_changed")
    now = utcnow().isoformat()
    thread_id, link_id, action = current["thread_id"], current["link_id"], current["action"]
    if link_id:
        conn.execute("UPDATE thread_source_links SET removed_at = ? WHERE id = ?", (now, link_id))
    if action == "restore_primary":
        row = conn.execute(
            f"SELECT previous_primary, {', '.join(_IDENTITY)} FROM thread_source_links WHERE id = ?",
            (link_id,),
        ).fetchone()
        primary, mapping = _previous_primary(row[0], tuple(row)[1:])
        _write_thread(conn, thread_id, primary)
        _write_mapping(conn, thread_id, mapping)
    elif result["role"] == "primary":
        _clear_primary(conn, thread_id, result["previous_work_source"])
        _write_mapping(conn, thread_id, None)
    if action == "dismiss":
        _write_thread(conn, thread_id, {"status": "dismissed", "updated_at": now})
        _add_note(
            conn,
            item_id("fbm-detach-note", operation_id),
            plan.project_slug,
            thread_id,
            "Dismissed after detaching the backlog source.",
            now,
        )
    event_id = record_event(
        conn,
        "thread.source_unlinked",
        plan.project_slug,
        f"fbm:{operation_id}:{item.issue_number}:detach",
        thread_id=thread_id,
        metadata={"role": result["role"], "issue_number": item.issue_number},
    )
    return {"thread_id": thread_id, "link_id": link_id, "action": action, "event_ids": [event_id]}
