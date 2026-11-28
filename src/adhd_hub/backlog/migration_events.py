from __future__ import annotations

from uuid import uuid4

from adhd_hub.events import EVENT_SCHEMA_VERSION, ActivityEvent, sanitize_event_metadata, utcnow_iso
from adhd_hub.store import Store


def record_event(conn, event_type, project_slug, key, *, thread_id=None, metadata=None):
    event = ActivityEvent(
        id=uuid4().hex,
        schema_version=EVENT_SCHEMA_VERSION,
        event_type=event_type,
        created_at=utcnow_iso(),
        project_slug=project_slug,
        thread_id=thread_id,
        work_id=thread_id,
        actor="system",
        source="api",
        idempotency_key=key,
        metadata=sanitize_event_metadata(metadata),
    )
    if Store._append_activity_event(conn, event):
        return event.id
    return conn.execute(
        "SELECT id FROM activity_events WHERE idempotency_key=?", (key,)
    ).fetchone()["id"]
