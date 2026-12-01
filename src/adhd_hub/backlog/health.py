"""Quiet backlog recommendations derived solely from completed local scans."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import Field

from adhd_hub.backlog.models import VERSION, Contract, Relationship, ScanSummary

Signal = Literal["handoff_accumulation", "possible_duplicates", "stale_issues"]


class BacklogHealthHint(Contract):
    project_slug: str
    scan_id: str
    signals: list[Signal]
    handoff_count: int
    duplicate_count: int
    stale_count: int
    summary: str


class BacklogHealthPage(Contract):
    schema_version: Literal[1] = VERSION
    items: list[BacklogHealthHint] = Field(default_factory=list)


def _meta_key(slug: str, scope: str) -> str:
    return f"backlog_health:{scope}:{slug}"


def _snoozed(store, slug, today):
    until = store.get_meta(_meta_key(slug, "snooze"))
    return bool(until and until > today.isoformat())


def snooze_health(backlog, project_slug):
    policy = backlog.get_policy(project_slug)
    until = datetime.now(UTC) + timedelta(days=policy.health.snooze_days)
    backlog.hub.store.set_meta(_meta_key(project_slug, "snooze"), until.isoformat())
    return {"schema_version": VERSION, "snoozed_until": until.isoformat()}


def _summarize(backlog, scan, policy, today):
    opened = [item for item in backlog.storage.items(scan.scan_id) if item.issue.state == "open"]
    handoffs = [
        item for item in opened if item.issue.inbox_match and item.issue.author_role == "trusted"
    ]
    duplicates = sum(
        row.deterministic.relationship in {Relationship.same_outcome, Relationship.checkpoint_of}
        for row in handoffs
    )
    recent = today - timedelta(days=policy.protect.stale_days)
    mirrored_recent = today - timedelta(days=policy.health.mirrored_inactive_days)
    stale = sum(
        bool(
            row.issue.updated_at
            and (
                row.issue.updated_at <= recent
                or (row.issue.linked_role == "primary" and row.issue.updated_at <= mirrored_recent)
            )
        )
        for row in handoffs
    )

    signals = []
    sentences = []
    usable_ratio = (
        scan.selector == "all_open"
        and scan.listing_complete is True
        and len(handoffs) >= min(3, policy.health.open_adhd_issue_threshold)
    )
    if len(handoffs) >= policy.health.open_adhd_issue_threshold or (
        usable_ratio and len(handoffs) / len(opened) >= policy.health.adhd_ratio_threshold
    ):
        signals.append("handoff_accumulation")
        sentences.append(f"{len(handoffs)} open handoffs are ready for a backlog review.")
    if duplicates:
        signals.append("possible_duplicates")
        sentences.append(
            f"Possible overlap affects {duplicates} issue{'s' if duplicates != 1 else ''}."
        )
    if stale:
        signals.append("stale_issues")
        sentences.append(f"{stale} issue{'s have' if stale != 1 else ' has'} been quiet.")
    if not signals:
        return None
    return BacklogHealthHint(
        project_slug=scan.project_slug,
        scan_id=scan.scan_id,
        signals=signals,
        handoff_count=len(handoffs),
        duplicate_count=duplicates,
        stale_count=stale,
        summary=" ".join(sentences),
    )


def backlog_health(backlog, project_slug=None):
    from adhd_hub.backlog.service import BacklogError

    store = backlog.hub.store
    if project_slug is not None:
        backlog.get_policy(project_slug)
    with store._conn() as conn:
        rows = conn.execute(
            """WITH latest AS (
                   SELECT summary, row_number() OVER (
                       PARTITION BY json_extract(summary, '$.project_slug')
                       ORDER BY created_at DESC, rowid DESC
                   ) AS position
                   FROM backlog_scans
                   WHERE status='completed'
                     AND (? IS NULL OR json_extract(summary, '$.project_slug')=?)
               )
               SELECT summary FROM latest WHERE position=1""",
            (project_slug, project_slug),
        ).fetchall()
    today = datetime.now(UTC)
    hints = []
    for row in rows:
        scan = ScanSummary.model_validate_json(row["summary"])
        if _snoozed(store, scan.project_slug, today) or backlog.storage.stale(scan.scan_id):
            continue
        try:
            backlog._current_target(scan)
            policy = backlog.get_policy(scan.project_slug)
        except BacklogError:
            continue
        if policy.health.enabled and (hint := _summarize(backlog, scan, policy, today)):
            hints.append(hint)
    return BacklogHealthPage(items=sorted(hints, key=lambda item: item.project_slug))


def digest_backlog_health(backlog, slug):
    """Claim at most one session recommendation per project snooze window."""
    from adhd_hub.backlog.service import BacklogError

    if not slug:
        return None
    try:
        hints = backlog_health(backlog, slug).items
        days = backlog.get_policy(slug).health.snooze_days
    except BacklogError:
        return None
    if not hints:
        return None
    today = datetime.now(UTC)
    store = backlog.hub.store
    key = _meta_key(slug, "digest")
    until = (today + timedelta(days=days)).isoformat()
    with store._conn() as conn:
        saved = conn.execute(
            """INSERT INTO meta (key,value) VALUES (?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value WHERE meta.value<=?""",
            (key, until, today.isoformat()),
        )
        return hints[0] if saved.rowcount == 1 else None
