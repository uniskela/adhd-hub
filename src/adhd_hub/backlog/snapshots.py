from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pydantic import ConfigDict

from adhd_hub import __version__
from adhd_hub.backlog.models import Contract, ProtectionFlag, ScanItem, ScanSummary
from adhd_hub.backlog.scanner import (
    ForgeReader,
    ScanReadError,
    _login,
    _pr_event,
    issue_data,
    more_pages,
    repository_for,
    trusted_authors,
)
from adhd_hub.forge.config import ForgeProvider

if TYPE_CHECKING:
    from sqlite3 import Connection

_MAX_BODY_BYTES = 1024 * 1024
_MAX_COMMENTS = 2000
_MAX_TIMELINE = 2000
_JSON = json.JSONEncoder(ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"))
_TIMELINE_EVENTS = {
    "label",
    "labeled",
    "unlabeled",
    "close",
    "closed",
    "reopen",
    "reopened",
    "cross-referenced",
    "referenced",
    "renamed",
    "assigned",
    "unassigned",
    "pin",
    "pinned",
    "unpin",
    "unpinned",
}


class Snapshot(Contract):
    model_config = ConfigDict(frozen=True)

    snapshot_id: str
    snapshot_hash: str
    issue: ScanItem
    repository_id: str
    raw: dict[str, Any]
    comments: list[dict[str, Any]]
    timeline: list[dict[str, Any]]
    complete: bool
    fetched_at: datetime
    api_host: str
    hub_version: str


def has_capacity(snapshot: Snapshot, *, comments: int, timeline: int) -> bool:
    return snapshot.complete and (
        len(snapshot.comments) + comments <= _MAX_COMMENTS
        and len(snapshot.timeline) + timeline <= _MAX_TIMELINE
    )


def init_snapshots(conn: Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS forge_issue_snapshots (
            id TEXT PRIMARY KEY,
            provider TEXT NOT NULL, host TEXT NOT NULL, owner TEXT NOT NULL, repo TEXT NOT NULL,
            issue_number INTEGER NOT NULL,
            repository_id TEXT NOT NULL,
            issue TEXT NOT NULL,
            raw TEXT NOT NULL,
            timeline TEXT NOT NULL,
            remote_comment_count INTEGER NOT NULL,
            captured_comment_count INTEGER NOT NULL,
            complete INTEGER NOT NULL CHECK (complete IN (0, 1)),
            snapshot_hash TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            api_host TEXT NOT NULL,
            hub_version TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_fis_identity
            ON forge_issue_snapshots(provider, host, owner, repo, issue_number, fetched_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_fis_dedupe
            ON forge_issue_snapshots(provider, host, owner, repo, issue_number, snapshot_hash);
        CREATE TABLE IF NOT EXISTS forge_issue_snapshot_comments (
            snapshot_id TEXT NOT NULL REFERENCES forge_issue_snapshots(id) ON DELETE RESTRICT,
            remote_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            raw TEXT NOT NULL,
            PRIMARY KEY (snapshot_id, remote_id)
        );
    """)


def _remote_id(value: Any) -> str | None:
    if type(value) is int and 0 < value < 2**63:
        return str(value)
    if (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value.isascii()
        and value.isprintable()
        and value.strip() == value
    ):
        return value
    return None


def _body_within_limit(body: Any) -> bool:
    return isinstance(body, str) and len(body.encode("utf-8")) <= _MAX_BODY_BYTES


def _event_name(row: dict[str, Any]) -> str:
    event = row.get("event") or row.get("type")
    return event.strip().casefold() if isinstance(event, str) else ""


def _read_rows(
    reader: ForgeReader, number: int, resource: str, limit: int, *, strict: bool
) -> tuple[list[dict[str, Any]], bool]:
    gitea = reader.cfg.provider == ForgeProvider.gitea
    page_size = 50 if gitea else 100
    size_param = "limit" if gitea else "per_page"
    rows: list[dict[str, Any]] = []
    complete = True
    # Timelines may contain all the comments alongside the events preserved here.
    page_budget = (limit + (_MAX_COMMENTS if resource == "timeline" else 0) - 1) // page_size + 2
    for page in range(1, page_budget + 1):
        try:
            response = reader.get(
                f"{reader.repository_url}/issues/{number}/{resource}",
                {size_param: page_size, "page": page},
            )
            payload = reader.json(response, list)
        except ScanReadError as exc:
            if strict or exc.code == "cancelled":
                raise
            return rows, False
        except (RecursionError, ValueError):
            return rows, False
        if len(payload) > page_size:
            return rows, False
        for row in payload:
            if not isinstance(row, dict):
                complete = False
                continue
            if (
                resource == "timeline"
                and _event_name(row) not in _TIMELINE_EVENTS
                and not _pr_event(row)
            ):
                continue
            if len(rows) == limit:
                return rows, False
            try:
                if resource == "comments" and not _body_within_limit(row.get("body")):
                    complete = False
                    continue
                _JSON.encode(row)
            except (ValueError, RecursionError):
                complete = False
                continue
            rows.append(row)
        if not more_pages(response, len(payload), page_size):
            return rows, complete
    return rows, False


def _fingerprint(value: Any) -> str:
    digest = hashlib.sha256()
    for part in _JSON.iterencode(value):
        digest.update(part.encode())
    return digest.hexdigest()


def _snapshot_digest(fields: dict[str, Any]) -> str:
    # Allow an identical recapture to reuse the first row and its capture timestamp.
    return _fingerprint({key: value for key, value in fields.items() if key != "fetched_at"})


def capture_snapshot(
    reader: ForgeReader, scan: ScanSummary, number: int, expected_revision: str | None,
    *, strict: bool = False,
) -> Snapshot:
    if type(number) is not int or not 0 < number < 2**63:
        raise ScanReadError("invalid_snapshot_source")
    try:
        if repository_for(reader.cfg) != scan.repository:
            raise ScanReadError("repository_mismatch")
        _, repository_id = reader.repository(scan.repository)
        if _remote_id(repository_id) is None or repository_id != scan.repository_id:
            raise ScanReadError("repository_mismatch")
        raw = reader.issue(number)
        if raw.get("number") != number or _remote_id(raw.get("id")) is None:
            raise ScanReadError("source_changed")
        issue, _ = issue_data(raw, reader.cfg, scan.repository, scan.policy)
        raw_hash = _fingerprint(raw)
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ScanReadError("invalid_snapshot_source") from None
    if expected_revision is not None and issue.source_revision != expected_revision:
        raise ScanReadError("source_changed")

    body = raw.get("body")
    complete = body is None or _body_within_limit(body)
    if not complete:
        raw = {key: value for key, value in raw.items() if key != "body"}

    comment_rows, comments_complete = _read_rows(reader, number, "comments", _MAX_COMMENTS, strict=strict)
    comments: dict[str, dict[str, Any]] = {}
    for row in comment_rows:
        remote_id = _remote_id(row.get("id"))
        if remote_id is None or remote_id in comments:
            comments_complete = False
        else:
            comments[remote_id] = row
    timeline, timeline_complete = _read_rows(reader, number, "timeline", _MAX_TIMELINE, strict=strict)
    flags = set(issue.protection_flags)
    complete = (
        complete
        and comments_complete
        and timeline_complete
        and ProtectionFlag.incomplete_read not in flags
        and len(comments) == issue.comment_count
    )

    try:
        after_hash = _fingerprint(reader.issue(number))
        _, after_repository_id = reader.repository(scan.repository)
    except ScanReadError as exc:
        if strict or exc.code in {"cancelled", "repository_mismatch"}:
            raise
        complete = False
    except (TypeError, ValueError, RecursionError, OverflowError):
        complete = False
    else:
        if after_hash != raw_hash or after_repository_id != repository_id:
            raise ScanReadError("source_changed")

    trusted = trusted_authors(reader.cfg, scan.policy)
    if any(_login(row) not in trusted for row in comments.values()):
        flags.add(ProtectionFlag.external_participants)
    if any(_event_name(row) in {"pin", "pinned"} for row in timeline):
        flags.add(ProtectionFlag.pinned)
    if any(_pr_event(row) for row in timeline):
        flags.add(ProtectionFlag.linked_pull_request)
    if not complete:
        flags.add(ProtectionFlag.incomplete_read)
    issue.protection_flags = sorted(flags)

    data = {
        "issue": issue.model_dump(mode="json"),
        "repository_id": repository_id,
        "raw": raw,
        "comments": list(comments.values()),
        "timeline": timeline,
        "complete": complete,
        "fetched_at": datetime.now(UTC),
        "api_host": urlsplit(reader.cfg.api_root()).netloc.casefold(),
        "hub_version": __version__,
    }
    snapshot_hash = _snapshot_digest(data)
    return Snapshot(snapshot_id=snapshot_hash, snapshot_hash=snapshot_hash, **data)


def _validate(snapshot: Snapshot) -> None:
    ids = [_remote_id(row.get("id")) for row in snapshot.comments]
    if (
        snapshot.snapshot_id != snapshot.snapshot_hash
        or snapshot.snapshot_hash
        != _snapshot_digest(
            snapshot.model_dump(mode="json", exclude={"snapshot_id", "snapshot_hash"})
        )
        or None in ids
        or len(ids) != len(set(ids))
        or len(ids) > _MAX_COMMENTS
        or len(snapshot.timeline) > _MAX_TIMELINE
        or (snapshot.complete and len(ids) != snapshot.issue.comment_count)
        or snapshot.raw.get("number") != snapshot.issue.identity.number
        or _remote_id(snapshot.raw.get("id")) is None
    ):
        raise ScanReadError("snapshot_corrupt")


def save_snapshot(conn: Connection, snapshot: Snapshot) -> str:
    """Insert once in the calling transaction and verify an existing row before reuse."""
    try:
        _validate(snapshot)
        raw = _JSON.encode(snapshot.raw)
        timeline = _JSON.encode(snapshot.timeline)
    except (TypeError, ValueError, RecursionError):
        raise ScanReadError("snapshot_corrupt") from None
    identity = snapshot.issue.identity
    if not conn.in_transaction:
        conn.execute("BEGIN")
    conn.execute("SAVEPOINT insert_issue_snapshot")
    try:
        inserted = conn.execute(
            """INSERT INTO forge_issue_snapshots (
                id, provider, host, owner, repo, issue_number, repository_id, issue, raw,
                timeline, remote_comment_count, captured_comment_count, complete, snapshot_hash,
                fetched_at, api_host, hub_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO NOTHING""",
            (
                snapshot.snapshot_id,
                identity.provider,
                identity.host,
                identity.owner,
                identity.repo,
                identity.number,
                snapshot.repository_id,
                snapshot.issue.model_dump_json(),
                raw,
                timeline,
                snapshot.issue.comment_count,
                len(snapshot.comments),
                int(snapshot.complete),
                snapshot.snapshot_hash,
                snapshot.fetched_at.isoformat(),
                snapshot.api_host,
                snapshot.hub_version,
            ),
        )
        if inserted.rowcount:
            conn.executemany(
                """INSERT INTO forge_issue_snapshot_comments (snapshot_id, remote_id, position, raw)
                VALUES (?, ?, ?, ?)""",
                (
                    (snapshot.snapshot_id, _remote_id(row.get("id")), position, _JSON.encode(row))
                    for position, row in enumerate(snapshot.comments)
                ),
            )
        else:
            load_snapshot(conn, snapshot.snapshot_id)
    except BaseException:
        conn.execute("ROLLBACK TO insert_issue_snapshot")
        raise
    finally:
        conn.execute("RELEASE insert_issue_snapshot")
    return snapshot.snapshot_id


def load_snapshot(conn: Connection, snapshot_id: str) -> Snapshot | None:
    row = conn.execute(
        """SELECT provider, host, owner, repo, issue_number, repository_id, issue, raw, timeline,
                  remote_comment_count, captured_comment_count, complete, snapshot_hash, fetched_at,
                  api_host, hub_version
           FROM forge_issue_snapshots WHERE id = ?""",
        (snapshot_id,),
    ).fetchone()
    if row is None:
        return None
    try:
        (
            provider,
            host,
            owner,
            repo,
            number,
            repository_id,
            issue_json,
            raw,
            timeline,
            remote_count,
            captured_count,
            complete,
            snapshot_hash,
            fetched_at,
            api_host,
            hub_version,
        ) = row
        issue = ScanItem.model_validate_json(issue_json)
        if (
            (
                issue.identity.provider,
                issue.identity.host,
                issue.identity.owner,
                issue.identity.repo,
                issue.identity.number,
            )
            != (provider, host, owner, repo, number)
            or issue.comment_count != remote_count
            or type(captured_count) is not int
            or not 0 <= captured_count <= _MAX_COMMENTS
            or complete not in (0, 1)
        ):
            raise ScanReadError("snapshot_corrupt")
        comments = []
        rows = conn.execute(
            """SELECT remote_id, position, raw FROM forge_issue_snapshot_comments
               WHERE snapshot_id = ? ORDER BY position LIMIT ?""",
            (snapshot_id, captured_count + 1),
        )
        for index, (remote_id, position, comment_json) in enumerate(rows):
            comment = json.loads(comment_json)
            if (
                position != index
                or not isinstance(comment, dict)
                or _remote_id(comment.get("id")) != remote_id
            ):
                raise ScanReadError("snapshot_corrupt")
            comments.append(comment)
        if len(comments) != captured_count:
            raise ScanReadError("snapshot_corrupt")
        snapshot = Snapshot(
            snapshot_id=snapshot_id,
            snapshot_hash=snapshot_hash,
            issue=issue,
            repository_id=repository_id,
            raw=json.loads(raw),
            comments=comments,
            timeline=json.loads(timeline),
            complete=bool(complete),
            fetched_at=fetched_at,
            api_host=api_host,
            hub_version=hub_version,
        )
        _validate(snapshot)
    except (TypeError, ValueError, RecursionError):
        raise ScanReadError("snapshot_corrupt") from None
    return snapshot
