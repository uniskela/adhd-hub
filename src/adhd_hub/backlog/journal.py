"""SQLite journal for approved backlog operations. The forge queue holds only wakeups."""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import uuid4

from adhd_hub.backlog.models import DraftPlan
from adhd_hub.backlog.scanner import digest
from adhd_hub.models import PendingActionKind

LEASE_SECONDS = 60
ACTIVE = ("queued", "running", "interrupted")


class OperationError(ValueError):
    def __init__(self, code: str, *, status: str = "needs_review", retry_after: int | None = None):
        self.code = code
        self.status = status
        self.retry_after = retry_after
        super().__init__(code)


def stamp() -> str:
    return datetime.now(UTC).isoformat()


def init_operations(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS backlog_operations (
            id TEXT PRIMARY KEY, action_id TEXT NOT NULL UNIQUE REFERENCES pending_actions(id),
            plan_id TEXT NOT NULL REFERENCES backlog_plans(id), target_key TEXT NOT NULL,
            phase TEXT NOT NULL, approval_hash TEXT NOT NULL, manifest TEXT NOT NULL,
            status TEXT NOT NULL, lease_owner TEXT, lease_expires_at REAL,
            cancel_requested INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT,
            retry_issue_number INTEGER
        );
        CREATE UNIQUE INDEX IF NOT EXISTS backlog_operation_active_target
            ON backlog_operations(target_key) WHERE status IN ('queued','running','interrupted');
        CREATE UNIQUE INDEX IF NOT EXISTS backlog_operation_local_plan
            ON backlog_operations(plan_id) WHERE phase = 'local';
        CREATE INDEX IF NOT EXISTS backlog_operation_plan
            ON backlog_operations(plan_id, created_at);
        CREATE TABLE IF NOT EXISTS backlog_operation_steps (
            operation_id TEXT NOT NULL REFERENCES backlog_operations(id),
            issue_number INTEGER NOT NULL, step TEXT NOT NULL, status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0, idempotency_key TEXT NOT NULL UNIQUE,
            last_error_code TEXT, result TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL,
            PRIMARY KEY(operation_id, issue_number, step)
        );
    """)

    columns = {row[1] for row in conn.execute("PRAGMA table_info(backlog_operations)")}
    if "retry_issue_number" not in columns:
        conn.execute("ALTER TABLE backlog_operations ADD COLUMN retry_issue_number INTEGER")
    if "readback_only" not in columns:
        conn.execute("ALTER TABLE backlog_operations ADD COLUMN readback_only INTEGER NOT NULL DEFAULT 0")


class Journal:
    def __init__(self, store):
        self.store = store

    @contextmanager
    def write(self):
        with self.store._conn() as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield conn

    @staticmethod
    def verify_plan(conn, manifest, *, check_policy=True):
        row = conn.execute(
            "SELECT version,draft FROM backlog_plans WHERE id = ?", (manifest["plan_id"],)
        ).fetchone()
        if row is None or row["version"] != manifest["version"]:
            raise OperationError("plan_stale")
        draft = DraftPlan.model_validate_json(row["draft"])
        if digest(draft.model_dump(mode="json", exclude={"state"})) != manifest["plan_token"]:
            raise OperationError("plan_stale")
        if not check_policy:
            return
        revisions = conn.execute(
            """SELECT json_extract(scans.summary, '$.policy_revision') AS scanned,
                      policies.revision AS current
               FROM backlog_scans scans LEFT JOIN backlog_policies policies
                   ON policies.project_slug = ?
               WHERE scans.id = ?""",
            (draft.project_slug, draft.scan_id),
        ).fetchone()
        if revisions is None:
            raise OperationError("plan_stale")
        approved_revision = revisions["scanned"]
        if manifest["phase"] in {"detach", "reopen"}:
            approved_revision = manifest.get("recovery_policy_revision", approved_revision)
        elif manifest["phase"] == "remote":
            approved_revision = manifest.get("remote_policy_revision", approved_revision)
        if approved_revision != revisions["current"]:
            raise OperationError("plan_stale")

    @staticmethod
    def _event(conn, kind, operation, suffix="", number=None, *, thread_id=None, step=None):
        from adhd_hub.backlog.migration_events import record_event

        metadata = {"operation_id": operation["id"]}
        if number is not None:
            metadata["issue_number"] = number
        if step is not None:
            metadata["step"] = step
        return record_event(
            conn,
            f"backlog.{kind}",
            operation["manifest"]["project_slug"],
            f"fbm:{operation['id']}:{kind}:{suffix}",
            metadata=metadata, thread_id=thread_id,
        )

    def submit(self, kind: PendingActionKind, manifest: dict) -> dict:
        payload = {"approval_hash": digest(manifest), "manifest": manifest}
        with self.write() as conn:
            self.verify_plan(conn, manifest)
            prior = conn.execute(
                """SELECT * FROM pending_actions WHERE kind = ? AND status = 'pending'
                   AND json_extract(payload, '$.approval_hash') = ?""",
                (kind.value, payload["approval_hash"]),
            ).fetchone()
            if prior:
                return self.store._row_pending(prior).model_dump(mode="json")
            action_id = uuid4().hex
            conn.execute(
                """INSERT INTO pending_actions (id,kind,status,payload,source_tool,created_at)
                   VALUES (?,?,'pending',?,'api',?)""",
                (action_id, kind.value, json.dumps(payload), stamp()),
            )
            self._event(conn, "plan_submitted", {"id": action_id, "manifest": manifest})
            row = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
            return self.store._row_pending(row).model_dump(mode="json")

    @staticmethod
    def prior_remote_item(conn, plan_id, number, phase):
        return conn.execute(
            """SELECT o.id, o.status FROM backlog_operations o
               JOIN backlog_operation_steps s ON s.operation_id=o.id
               WHERE o.plan_id=? AND o.phase=? AND s.issue_number=? AND s.step='precheck'
               ORDER BY o.rowid DESC LIMIT 1""",
            (plan_id, phase, number),
        ).fetchone()

    @staticmethod
    def remote_effects(conn, plan_id, number):
        return conn.execute(
            """SELECT o.id, s.step, s.status, s.result FROM backlog_operations o
               JOIN backlog_operation_steps s ON s.operation_id=o.id
               WHERE o.plan_id=? AND o.phase='remote' AND s.issue_number=?
                 AND (json_extract(s.result,'$.mutated')=1
                      OR json_extract(s.result,'$.delivery') IN ('in_flight','acknowledged'))""",
            (plan_id, number),
        ).fetchall()

    def remote_predecessor(self, conn, plan_id, number, phase, *, replace=False):
        prior = self.prior_remote_item(conn, plan_id, number, phase)
        if prior is None:
            return None
        if not replace or prior["status"] in ACTIVE or self.remote_effects(conn, plan_id, number):
            raise OperationError("remote_already_approved")
        return prior["id"]

    def approve(self, action_id: str, approval_hash: str, target_key: str, steps: tuple[str, ...]):
        with self.write() as conn:
            row = conn.execute(
                "SELECT * FROM pending_actions WHERE id = ?", (action_id,)
            ).fetchone()
            if not row:
                raise KeyError(action_id)
            action = self.store._row_pending(row)
            manifest = action.payload["manifest"]
            if (
                digest(manifest) != approval_hash
                or action.payload["approval_hash"] != approval_hash
            ):
                raise OperationError("plan_stale")
            previous = conn.execute(
                "SELECT id FROM backlog_operations WHERE action_id = ?", (action_id,)
            ).fetchone()
            if previous:
                return previous["id"], False
            if action.status != "pending":
                raise OperationError("action_resolved")
            self.verify_plan(conn, manifest)
            if manifest["phase"] in {"remote", "reopen"}:
                for item in manifest["items"]:
                    previous = self.remote_predecessor(
                        conn, manifest["plan_id"], item["number"], manifest["phase"],
                        replace=bool(manifest.get("refresh_reason")),
                    )
                    if previous != item.get("supersedes"):
                        raise OperationError("plan_stale")
            op_id = uuid4().hex
            try:
                conn.execute(
                    """INSERT INTO backlog_operations
                       (id,action_id,plan_id,target_key,phase,approval_hash,manifest,status,created_at)
                       VALUES (?,?,?,?,?,?,?,'queued',?)""",
                    (
                        op_id,
                        action_id,
                        manifest["plan_id"],
                        target_key,
                        manifest["phase"],
                        approval_hash,
                        json.dumps(manifest),
                        stamp(),
                    ),
                )
            except sqlite3.IntegrityError:
                raise OperationError("operation_conflict") from None
            conn.executemany(
                """INSERT INTO backlog_operation_steps
                   (operation_id,issue_number,step,status,idempotency_key,updated_at)
                   VALUES (?,?,?,?,?,?)""",
                [
                    (
                        op_id,
                        item["number"],
                        step,
                        "pending",
                        f"fbm:{op_id}:{item['number']}:{step}",
                        stamp(),
                    )
                    for item in manifest["items"]
                    for step in steps
                ],
            )
            conn.execute(
                "UPDATE pending_actions SET status = 'approved', resolved_at = ? WHERE id = ?",
                (stamp(), action_id),
            )
            self._event(conn, "plan_approved", {"id": op_id, "manifest": manifest})
            return op_id, True

    @staticmethod
    def _operation(conn, op_id):
        row = conn.execute("SELECT * FROM backlog_operations WHERE id = ?", (op_id,)).fetchone()
        if not row:
            raise KeyError(op_id)
        op = dict(row)
        op["manifest"] = json.loads(op["manifest"])
        if digest(op["manifest"]) != op["approval_hash"]:
            raise OperationError("journal_corrupt")
        return op

    def read(self, op_id):
        with self.store._conn() as conn:
            op = self._operation(conn, op_id)
            op["steps"] = [
                dict(row) | {"result": json.loads(row["result"])}
                for row in conn.execute(
                    "SELECT * FROM backlog_operation_steps WHERE operation_id = ? ORDER BY rowid",
                    (op_id,),
                )
            ]
        return op

    def history(self, project_slug, plan_id, limit):
        with self.store._conn() as conn:
            rows = conn.execute(
                """SELECT o.id, o.plan_id, json_extract(p.draft, '$.project_slug') AS project_slug,
                          o.phase, o.status,
                          o.created_at, o.started_at, o.finished_at
                   FROM backlog_operations o JOIN backlog_plans p ON p.id=o.plan_id
                   WHERE (? IS NULL OR json_extract(p.draft, '$.project_slug')=?) AND (? IS NULL OR o.plan_id=?)
                   ORDER BY o.rowid DESC LIMIT ?""",
                (project_slug, project_slug, plan_id, plan_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def detached_thread(self, thread_id):
        with self.store._conn() as conn:
            return conn.execute(
                """SELECT 1 FROM backlog_operations o
                   JOIN backlog_operation_steps s ON s.operation_id=o.id
                   WHERE o.phase='detach' AND s.step='detach' AND s.status='succeeded'
                     AND json_extract(s.result,'$.action')='dismiss'
                     AND json_extract(s.result,'$.thread_id')=? LIMIT 1""",
                (thread_id,),
            ).fetchone() is not None

    def local_operation(self, plan_id):
        with self.store._conn() as conn:
            row = conn.execute(
                "SELECT id FROM backlog_operations WHERE plan_id = ? AND phase = 'local'",
                (plan_id,),
            ).fetchone()
        return self.read(row["id"]) if row else None

    def plan_state(self, plan: DraftPlan) -> str:
        with self.store._conn() as conn:
            row = conn.execute(
                """SELECT phase,status FROM backlog_operations WHERE plan_id=?
                   AND phase IN ('local','remote','reopen') ORDER BY rowid DESC LIMIT 1""",
                (plan.plan_id,),
            ).fetchone()
            if not row:
                pending = conn.execute(
                    """SELECT 1 FROM pending_actions WHERE kind='backlog_plan_apply'
                       AND status='pending' AND json_extract(payload, '$.manifest.plan_id')=?
                       AND json_extract(payload, '$.manifest.version')=?""",
                    (plan.plan_id, plan.version),
                ).fetchone()
                return "awaiting_local_approval" if pending else "draft"
            pending = conn.execute(
                """SELECT 1 FROM pending_actions WHERE kind IN ('backlog_remote_reconcile','backlog_remote_reopen')
                   AND status='pending' AND json_extract(payload, '$.manifest.plan_id')=?""",
                (plan.plan_id,),
            ).fetchone()
            if pending and row["status"] in {"completed", "completed_with_failures", "cancelled"}:
                return "awaiting_remote_approval"
        match row["status"]:
            case "running" | "queued":
                return "applying_local" if row["phase"] == "local" else "reconciling_remote"
            case "interrupted":
                return "interrupted"
            case "completed":
                return {"local": "local_applied", "remote": "reconciled", "reopen": "remote_recovered"}[
                    row["phase"]
                ]
            case _:
                return "local_partial" if row["phase"] == "local" else "remote_partial"

    def interrupt_expired(self, *, startup=False, restored=False):
        with self.write() as conn:
            rows = conn.execute(
                """SELECT id FROM backlog_operations WHERE
                   (status='running' AND (lease_expires_at <= ? OR ?))
                   OR (status='queued' AND (? OR ?))""",
                (time.time(), restored, startup, restored),
            ).fetchall()
            for row in rows:
                op = self._operation(conn, row["id"])
                conn.execute(
                    """UPDATE backlog_operations SET status=?, lease_owner=NULL, lease_expires_at=NULL
                       WHERE id=?""",
                    ("cancelled" if op["cancel_requested"] else "interrupted", op["id"]),
                )
                self._event(conn, "operation_interrupted", op, str(op["lease_owner"]))

    def claim(self, op_id, owner):
        with self.write() as conn:
            row = conn.execute(
                """UPDATE backlog_operations SET status='running', lease_owner=?, lease_expires_at=?,
                   started_at=COALESCE(started_at,?) WHERE id=? AND status='queued' AND NOT cancel_requested""",
                (owner, time.time() + LEASE_SECONDS, stamp(), op_id),
            )
            return row.rowcount == 1

    @contextmanager
    def owned(self, op_id, owner, *, allow_cancel=False):
        with self.write() as conn:
            row = conn.execute(
                """SELECT cancel_requested FROM backlog_operations WHERE
                   id=? AND status='running' AND lease_owner=? AND lease_expires_at > ?""",
                (op_id, owner, time.time()),
            ).fetchone()
            if not row:
                raise OperationError("lease_lost")
            if row["cancel_requested"] and not allow_cancel:
                raise OperationError("cancelled")
            conn.execute(
                "UPDATE backlog_operations SET lease_expires_at=? WHERE id=?",
                (time.time() + LEASE_SECONDS, op_id),
            )
            yield conn

    @staticmethod
    def step(conn, op_id, number, step):
        row = conn.execute(
            """SELECT * FROM backlog_operation_steps
               WHERE operation_id=? AND issue_number=? AND step=?""",
            (op_id, number, step),
        ).fetchone()
        return dict(row) | {"result": json.loads(row["result"])}

    @staticmethod
    def set_step(conn, op_id, number, step, status, *, result=None, error=None, count=True):
        conn.execute(
            """UPDATE backlog_operation_steps SET status=?, attempts=attempts+?, last_error_code=?,
               result=COALESCE(?,result), updated_at=? WHERE operation_id=? AND issue_number=? AND step=?""",
            (
                status,
                int(count and status == "running"),
                error,
                json.dumps(result) if result is not None else None,
                stamp(),
                op_id,
                number,
                step,
            ),
        )

    def finish(self, op_id, owner, status):
        with self.owned(op_id, owner, allow_cancel=True) as conn:
            row = self._operation(conn, op_id)
            if row["cancel_requested"]:
                status = "cancelled"
            conn.execute(
                """UPDATE backlog_operations SET status=?,finished_at=?,lease_owner=NULL,
                   lease_expires_at=NULL WHERE id=?""",
                (status, stamp(), op_id),
            )
            self._event(
                conn,
                "operation_completed" if status != "interrupted" else "operation_interrupted",
                row,
                owner,
            )

    def cancel(self, op_id):
        with self.write() as conn:
            op = self._operation(conn, op_id)
            if op["status"] in ACTIVE:
                conn.execute(
                    """UPDATE backlog_operations SET cancel_requested=1, status=CASE
                       WHEN status='running' THEN status ELSE 'cancelled' END WHERE id=?""",
                    (op_id,),
                )
            return op["status"] in ACTIVE

    def requeue(self, op_id, number=None):
        self.interrupt_expired()
        with self.write() as conn:
            op = self._operation(conn, op_id)
            readback_only = op["readback_only"] or bool(conn.execute(
                """SELECT 1 FROM backlog_operation_steps WHERE operation_id=?
                   AND last_error_code='remote_outcome_unresolved' LIMIT 1""",
                (op_id,),
            ).fetchone())
            if number is None:
                if op["status"] != "interrupted":
                    raise OperationError("not_interrupted")
            else:
                if op["status"] not in {"completed_with_failures", "cancelled"}:
                    raise OperationError("not_retryable")
                if op["phase"] == "remote":
                    newest = self.prior_remote_item(conn, op["plan_id"], number, "remote")
                    if newest and newest["id"] != op_id:
                        raise OperationError("remote_approval_superseded")
                    if self.prior_remote_item(conn, op["plan_id"], number, "reopen"):
                        raise OperationError("remote_recovery_started")
                row = conn.execute(
                    """SELECT status,result FROM backlog_operation_steps
                       WHERE operation_id=? AND issue_number=? AND status!='succeeded'
                       ORDER BY rowid LIMIT 1""",
                    (op_id, number),
                ).fetchone()
                if not row or row["status"] == "skipped":
                    raise OperationError("not_retryable")
                delivery = json.loads(row["result"]).get("delivery")
                if readback_only and delivery not in {"in_flight", "acknowledged"}:
                    raise OperationError("remote_new_approval_required")
                if row["status"] == "needs_review" and delivery not in {"in_flight", "acknowledged"}:
                    raise OperationError("not_retryable")
                # Preserve any in-flight remote intent and every successful boundary.
                conn.execute(
                    """UPDATE backlog_operation_steps SET status='pending', last_error_code=NULL
                       WHERE operation_id=? AND issue_number=? AND
                       (status IN ('failed_retryable','failed_permanent') OR
                        (status='needs_review' AND json_extract(result,'$.delivery')
                         IN ('in_flight','acknowledged')))""",
                    (op_id, number),
                )
            if conn.execute(
                """SELECT 1 FROM backlog_operation_steps WHERE operation_id=?
                   AND (? IS NULL OR issue_number=?) AND status!='succeeded'
                   AND json_extract(result,'$.retry_at')>?""",
                (op_id, number, number, time.time()),
            ).fetchone():
                raise OperationError("retry_not_due")
            try:
                conn.execute(
                    """UPDATE backlog_operations SET status='queued', finished_at=NULL, cancel_requested=0,
                       retry_issue_number=COALESCE(?,retry_issue_number), readback_only=? WHERE id=?""",
                    (number, int(readback_only), op_id),
                )
            except sqlite3.IntegrityError:
                raise OperationError("operation_conflict") from None
            return op
