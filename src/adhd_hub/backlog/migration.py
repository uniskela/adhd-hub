"""Preview and execute operator-approved local backlog migrations."""

from __future__ import annotations

import logging
from uuid import uuid4

import httpx

from adhd_hub.backlog.classify import SAFE_DISPOSITIONS
from adhd_hub.backlog.journal import Journal, OperationError
from adhd_hub.backlog.local_apply import (
    LocalApplyError,
    apply_local,
    detach_local,
    preview_detach,
    verify_local,
)
from adhd_hub.backlog.models import (
    ClusterDestination,
    Disposition,
    ExistingThread,
    HistoryPage,
    NewThread,
)
from adhd_hub.backlog.reconciliation import REMOTE_STEPS, REOPEN_STEPS, RemoteReconciliation
from adhd_hub.backlog.scanner import (
    ForgeReader,
    ScanReadError,
    digest,
)
from adhd_hub.backlog.snapshots import capture_snapshot, load_snapshot, save_snapshot
from adhd_hub.backup import backlog_storage_guard
from adhd_hub.models import PendingActionKind
from adhd_hub.store import item_id

log = logging.getLogger(__name__)
LOCAL_STEPS = ("snapshot", "persist", "verify")
FINISHED = {"succeeded", "skipped", "needs_review", "failed_permanent"}
REMOTE_KINDS = {
    PendingActionKind.backlog_remote_reconcile, PendingActionKind.backlog_remote_reopen,
}
ACTION_KINDS = {PendingActionKind.backlog_plan_apply, PendingActionKind.backlog_detach} | REMOTE_KINDS
UNFINISHED = {"open", "blocked"}


def _read_error(exc):
    code = exc.code
    if code in {"source_changed", "repository_mismatch", "stale_snapshot", "source_conflict"}:
        return OperationError(code)
    if code in {"rate_limited", "timeout", "transport_error", "deadline"} or code.startswith(
        "http_5"
    ):
        return OperationError(code, status="failed_retryable", retry_after=exc.retry_after)
    return OperationError(code, status="failed_permanent")


def _target_fingerprint(thread):
    if thread is None:
        return None
    return digest(
        [
            thread.id,
            thread.project_slug,
            thread.status,
            thread.merged_into,
            thread.goal,
            thread.external_provider,
            thread.external_host,
            thread.external_owner,
            thread.external_repo,
            thread.external_issue_number,
            thread.source_sync_state,
        ]
    )


def _phase_steps(phase):
    if phase == "detach":
        return ("detach",)
    if phase == "remote":
        return REMOTE_STEPS
    if phase == "reopen":
        return REOPEN_STEPS
    return LOCAL_STEPS


class MigrationService:
    def __init__(self, backlog):
        self.backlog = backlog
        self.hub = backlog.hub
        self.journal = Journal(self.hub.store)
        self.remote = RemoteReconciliation(self)

    def _context(self, plan_id):
        plan = self.backlog.get_plan(plan_id)
        scan = self.backlog.get_scan(plan.scan_id)
        _, cfg = self.backlog._ready(scan)
        sources = {
            row.issue.identity.number: row for row in self.backlog.storage.items(scan.scan_id)
        }
        return plan, scan, cfg, sources

    def _destination(self, plan, item, sources, items):
        root = item
        seen = {item.issue_number}
        while isinstance(root.destination, ClusterDestination):
            number = root.destination.issue_number
            if number in seen or number not in items:
                raise OperationError("invalid_destination")
            seen.add(number)
            root = items[number]
        if root != item and root.disposition not in {Disposition.migrate, Disposition.consolidate}:
            raise OperationError("invalid_destination")
        source = sources[root.issue_number].issue
        if isinstance(root.destination, ExistingThread):
            tid = root.destination.thread_id
        elif (
            root.disposition in {Disposition.migrate, Disposition.mirror}
            and source.linked_thread_id
        ):
            tid = source.linked_thread_id
        elif isinstance(root.destination, NewThread) or (
            root.destination is None
            and root.disposition in {Disposition.migrate, Disposition.mirror}
        ):
            if root.disposition not in {
                Disposition.migrate,
                Disposition.consolidate,
                Disposition.mirror,
            }:
                raise OperationError("invalid_destination")
            if any(
                isinstance(other.destination, ClusterDestination)
                and other.destination.issue_number == root.issue_number
                for other in items.values()
            ):
                tid = item_id("fbm-cluster", f"{plan.plan_id}:{root.issue_number}")
            else:
                repo = source.identity
                tid = item_id(
                    "fbm", f"{repo.provider}:{repo.host}:{repo.owner}/{repo.repo}#{repo.number}"
                )
                thread = self.hub.store.get_thread(tid)
                if thread and thread.status == "dismissed" and self.journal.detached_thread(tid):
                    tid = item_id("fbm-detached", f"{plan.plan_id}:{tid}")
            return tid, root == item, root.issue_number, None
        else:
            raise OperationError("destination_required")
        thread = self.hub.store.get_thread(tid)
        if (
            not thread
            or thread.project_slug != plan.project_slug
            or thread.status not in UNFINISHED
            or thread.merged_into
        ):
            raise OperationError("invalid_destination")
        if (
            item.disposition in {Disposition.mirror, Disposition.migrate}
            and source.linked_thread_id != tid
        ):
            raise OperationError("invalid_destination")
        return tid, False, root.issue_number, _target_fingerprint(thread)

    def local_manifest(self, plan_id):
        plan, scan, _, sources = self._context(plan_id)
        if self.journal.local_operation(plan_id):
            raise OperationError("plan_locked")
        if scan.repository_id is None:
            raise OperationError("repository_identity_unverified")
        items = {item.issue_number: item for item in plan.items}
        entries = []
        for item in plan.items:
            row = sources.get(item.issue_number)
            if row is None or row.issue.source_revision != item.source_revision:
                raise OperationError("plan_stale")
            source = row.issue
            flags = sorted(
                set(source.protection_flags)
                | set(row.ai_protection_flags)
                | set(item.protection_flags)
            )
            if item.protection_override and scan.policy and not scan.policy.protect.allow_overrides:
                raise OperationError("protection_overrides_disabled")
            if flags and item.disposition not in SAFE_DISPOSITIONS and not item.protection_override:
                raise OperationError("protected_requires_override")
            if item.disposition != Disposition.skip and source.source_conflict:
                raise OperationError("source_conflict")
            if item.disposition == Disposition.skip:
                continue
            tid, create, root, fingerprint = self._destination(plan, item, sources, items)
            entries.append(
                {
                    "number": item.issue_number,
                    "identity": source.identity.model_dump(mode="json"),
                    "revision": source.source_revision,
                    "body_hash": source.body_hash,
                    "comment_count": source.comment_count,
                    "linked_thread_id": source.linked_thread_id,
                    "disposition": item.disposition.value,
                    "thread_id": tid,
                    "create": create,
                    "root": root,
                    "fingerprint": fingerprint,
                    "flags": flags,
                    "override": item.protection_override,
                    "fields": item.proposed_fields.model_dump(mode="json"),
                }
            )
        if not entries:
            raise OperationError("no_migration_items")
        return {
            "phase": "local",
            "plan_id": plan.plan_id,
            "version": plan.version,
            "project_slug": plan.project_slug,
            "scan_id": scan.scan_id,
            "policy_hash": plan.policy_hash,
            "plan_token": digest(plan.model_dump(mode="json", exclude={"state"})),
            "repository": scan.repository.model_dump(mode="json"),
            "repository_id": scan.repository_id,
            "items": sorted(
                entries,
                key=lambda entry: (
                    entry["root"],
                    entry["root"] != entry["number"],
                    entry["number"],
                ),
            ),
        }

    def _manifest(self, plan_id, phase, numbers, refresh):
        if phase == "remote":
            return self.remote.manifest(plan_id, numbers, refresh=refresh.reason if refresh else None)
        if phase != "local" or numbers or refresh:
            raise OperationError("unsupported_phase")
        return self.local_manifest(plan_id)

    def preview(self, plan_id, phase, numbers=(), refresh=None):
        manifest = self._manifest(plan_id, phase, numbers, refresh)
        return {"schema_version": 1, "approval_hash": digest(manifest), **manifest}

    def submit(self, plan_id, phase, numbers=(), refresh=None):
        kind = (
            PendingActionKind.backlog_plan_apply if phase == "local"
            else PendingActionKind.backlog_remote_reconcile
        )
        return {"pending": True, "action": self.journal.submit(
            kind, self._manifest(plan_id, phase, numbers, refresh)
        )}

    def reopen(self, plan_id, number, preview_only):
        manifest = self.remote.manifest(plan_id, [number], recovery=True)
        if preview_only:
            return {"schema_version": 1, "approval_hash": digest(manifest), **manifest}
        return {"pending": True, "action": self.journal.submit(
            PendingActionKind.backlog_remote_reopen, manifest,
        )}

    def _detach_manifest(self, plan_id, number):
        plan = self.backlog.get_plan(plan_id)
        scan = self.backlog.get_scan(plan.scan_id)
        cfg, recovery_binding = self.backlog._recovery_target(scan)
        op = self.journal.local_operation(plan_id)
        if not op or op["status"] not in {"completed", "completed_with_failures", "cancelled"}:
            raise OperationError("local_operation_unfinished")
        item = next((row for row in plan.items if row.issue_number == number), None)
        with self.hub.store._conn() as conn:
            step = (
                self.journal.step(conn, op["id"], number, "verify")
                if item and any(step["issue_number"] == number for step in op["steps"])
                else None
            )
            if step is None or step["status"] != "succeeded":
                raise OperationError("not_verified")
            checkpoint = self.remote.detach_checkpoint(conn, plan_id, number)
            preview = preview_detach(conn, plan=plan, item=item, result=step["result"])
        entry = {"number": number, "preview": preview, "local_result": step["result"]}
        if checkpoint is not None:
            with self.client() as client:
                self.remote.verify_detach_source(
                    ForgeReader(cfg, client, lambda: False), scan, number, checkpoint
                )
            entry["recovery_snapshot_id"] = checkpoint.snapshot_id
        return {
            "phase": "detach",
            "plan_id": plan_id,
            "version": plan.version,
            "project_slug": plan.project_slug,
            "scan_id": scan.scan_id,
            "policy_hash": plan.policy_hash,
            "plan_token": digest(plan.model_dump(mode="json", exclude={"state"})),
            "repository": scan.repository.model_dump(mode="json"),
            "repository_id": scan.repository_id,
            "items": [entry],
            **recovery_binding,
        }

    def detach(self, plan_id, number, preview_only):
        manifest = self._detach_manifest(plan_id, number)
        if preview_only:
            return {"schema_version": 1, "approval_hash": digest(manifest), **manifest}
        return {
            "pending": True,
            "action": self.journal.submit(PendingActionKind.backlog_detach, manifest),
        }

    def approve(self, action, payload):
        manifest = action.payload["manifest"]
        if action.kind in REMOTE_KINDS:
            if payload is None or not payload.confirm_remote_changes:
                raise OperationError("remote_confirmation_required")
            if any(
                getattr(payload, name) != manifest[name]
                for name in ("expected_close_count", "expected_comment_count", "expected_reopen_count")
            ):
                raise OperationError("count_mismatch")
        elif payload is None or not payload.confirm_backlog_plan:
            raise OperationError("backlog_confirmation_required")
        existing = self._approved_operation(action.id)
        if existing:
            if payload.approval_hash != existing["approval_hash"]:
                raise OperationError("plan_stale")
            return {"approved": True, "operation_id": existing["id"], "already_resolved": True}
        if action.status != "pending":
            raise OperationError("action_resolved")
        if payload.approval_hash != action.payload["approval_hash"]:
            raise OperationError("plan_stale")
        with self.hub.store._conn() as conn:
            self.journal.verify_plan(conn, manifest)
        if action.kind == PendingActionKind.backlog_detach:
            current = self._detach_manifest(manifest["plan_id"], manifest["items"][0]["number"])
        else:
            try:
                current = (
                    self.remote.manifest(
                        manifest["plan_id"], [entry["number"] for entry in manifest["items"]],
                        recovery=action.kind == PendingActionKind.backlog_remote_reopen,
                        refresh=manifest.get("refresh_reason"),
                    ) if action.kind in REMOTE_KINDS else self.local_manifest(manifest["plan_id"])
                )
            except OperationError as exc:
                existing = self._approved_operation(action.id)
                if exc.code in {"plan_locked", "remote_already_approved"} and existing:
                    return self._approval_receipt(existing["id"], False)
                raise
        if digest(current) != payload.approval_hash:
            raise OperationError("plan_stale")
        op_id, created = self.journal.approve(
            action.id,
            payload.approval_hash,
            digest(manifest["repository"]),
            _phase_steps(manifest["phase"]),
        )
        return self._approval_receipt(op_id, created)

    def _approved_operation(self, action_id):
        with self.hub.store._conn() as conn:
            row = conn.execute(
                "SELECT id, approval_hash FROM backlog_operations WHERE action_id=?", (action_id,)
            ).fetchone()
        return dict(row) if row else None

    def _approval_receipt(self, op_id, created):
        return {
            "approved": True,
            "operation_id": op_id,
            **(self._enqueue(op_id) if created else {"already_resolved": True}),
        }

    def _enqueue(self, op_id):
        job = self.hub.enqueue_forge_job("backlog_operation", payload={"operation_id": op_id})
        return {"job_id": job["job_id"], "operation_id": op_id}

    def history(self, project_slug=None, plan_id=None, limit=30):
        return HistoryPage(operations=self.journal.history(project_slug, plan_id, limit))

    def operation(self, operation_id, *, refresh=True):
        if refresh:
            self.journal.interrupt_expired()
        op = self.journal.read(operation_id)
        return {
            key: value
            for key, value in op.items()
            if key not in {"lease_owner", "lease_expires_at", "manifest", "target_key", "readback_only"}
        } | {
            "schema_version": 1,
            "plan_version": op["manifest"]["version"],
            "project_slug": op["manifest"]["project_slug"],
            "readback_only": bool(op["readback_only"]),
        }

    def resume(self, operation_id):
        self.journal.requeue(operation_id)
        return self._enqueue(operation_id)

    def retry(self, plan_id, number, operation_id=None):
        op = (
            self.journal.read(operation_id)
            if operation_id
            else self.journal.local_operation(plan_id)
        )
        if not op or op["plan_id"] != plan_id:
            raise OperationError("operation_not_found")
        self.journal.requeue(op["id"], number)
        return self._enqueue(op["id"])

    @staticmethod
    def client():
        return httpx.Client(follow_redirects=False)

    def run(self, op_id, *, client=None):
        with backlog_storage_guard(self.hub.settings.data_dir):
            if client is not None:
                return self._run(op_id, client)
            with self.client() as http:
                return self._run(op_id, http)

    def _run(self, op_id, client):
        owner = uuid4().hex
        if not self.journal.claim(op_id, owner):
            return {"operation_id": op_id, "status": self.journal.read(op_id)["status"]}
        op = self.journal.read(op_id)
        manifest = op["manifest"]
        phase = manifest["phase"]
        outcome = "completed"
        try:
            plan = self.backlog.get_plan(manifest["plan_id"])
            scan = self.backlog.get_scan(plan.scan_id)
            items = {item.issue_number: item for item in plan.items}
            sources = {
                row.issue.identity.number: row for row in self.backlog.storage.items(scan.scan_id)
            }
            for entry in manifest["items"]:
                number = entry["number"]
                if op["retry_issue_number"] is not None and op["retry_issue_number"] != number:
                    continue
                for step in _phase_steps(phase):
                    with self.journal.owned(op_id, owner) as conn:
                        row = self.journal.step(conn, op_id, number, step)
                        if row["status"] in FINISHED:
                            if row["status"] != "succeeded":
                                outcome = "completed_with_failures"
                                break
                            continue
                        self.journal.set_step(conn, op_id, number, step, "running")
                    try:
                        self._execute_step(
                            op,
                            owner,
                            plan,
                            scan,
                            items[number],
                            sources[number],
                            entry,
                            step,
                            client,
                        )
                    except (OperationError, LocalApplyError, ScanReadError) as exc:
                        if exc.code in {"lease_lost", "cancelled"}:
                            raise
                        failure = _read_error(exc) if isinstance(exc, ScanReadError) else exc
                        with self.journal.owned(op_id, owner) as conn:
                            self.journal.set_step(
                                conn,
                                op_id,
                                number,
                                step,
                                getattr(failure, "status", "needs_review"),
                                error=failure.code,
                            )
                            current = self.journal.step(conn, op_id, number, step)
                            self.journal._event(
                                conn,
                                "item_failed",
                                op,
                                f"{number}:{step}:{current['attempts']}",
                                number,
                            )
                        outcome = "completed_with_failures"
                        break
            if any(row["status"] != "succeeded" for row in self.journal.read(op_id)["steps"]):
                outcome = "completed_with_failures"
        except OperationError as exc:
            outcome = "cancelled" if exc.code == "cancelled" else "interrupted"
        except Exception as exc:  # noqa: BLE001 — leave the journal resumable without provider data in logs
            log.warning("Backlog operation interrupted (%s)", type(exc).__name__)
            outcome = "interrupted"
        try:
            self.journal.finish(op_id, owner, outcome)
        except OperationError:
            self.journal.interrupt_expired()
        return {"operation_id": op_id, "status": self.journal.read(op_id)["status"]}

    def _bind(self, plan, scan, *, local):
        if local:
            # A newer scan must never authorize a write using an older review.
            self.backlog._ready(scan)
        _, cfg = self.backlog._current_target(scan)
        return cfg

    def _execute_step(self, op, owner, plan, scan, item, source, entry, step, client):
        from adhd_hub.backlog.service import BacklogError

        if op["phase"] in {"remote", "reopen"}:
            self.remote.execute(op, owner, plan, scan, item, entry, step, client)
            return

        op_id, number = op["id"], item.issue_number

        def pulse():
            with self.journal.owned(op_id, owner):
                return False

        try:
            if step == "detach":
                cfg, _ = self.backlog._recovery_target(scan)
            elif step != "verify":
                cfg = self._bind(plan, scan, local=step in {"snapshot", "persist"})
        except BacklogError as exc:
            raise OperationError(exc.code) from None

        if step == "snapshot":
            current = set(source.issue.protection_flags) | set(source.ai_protection_flags)
            if not current.issubset(entry["flags"]):
                raise OperationError("plan_stale")
            snapshot = capture_snapshot(
                ForgeReader(cfg, client, pulse), scan, number, entry["revision"]
            )
            flags = set(snapshot.issue.protection_flags)
            with self.journal.owned(op_id, owner) as conn:
                self.journal.verify_plan(conn, op["manifest"])
                snapshot_id = save_snapshot(conn, snapshot)
                if not snapshot.complete:
                    self.journal.set_step(
                        conn,
                        op_id,
                        number,
                        step,
                        "failed_permanent",
                        result={"snapshot_id": snapshot_id},
                        error="incomplete_snapshot",
                    )
                elif flags - set(entry["flags"]) and item.disposition not in SAFE_DISPOSITIONS:
                    self.journal.set_step(
                        conn,
                        op_id,
                        number,
                        step,
                        "needs_review",
                        result={"snapshot_id": snapshot_id},
                        error="protection_changed",
                    )
                else:
                    self.journal.set_step(
                        conn, op_id, number, step, "succeeded", result={"snapshot_id": snapshot_id}
                    )
                    return
            if not snapshot.complete:
                raise OperationError("incomplete_snapshot", status="failed_permanent")
            raise OperationError("protection_changed")

        if step == "persist":
            # Re-fetch even when resuming after a durable snapshot.
            snapshot = capture_snapshot(
                ForgeReader(cfg, client, pulse), scan, number, entry["revision"]
            )
            with self.journal.owned(op_id, owner) as conn:
                self.journal.verify_plan(conn, op["manifest"])
                if self.backlog.storage.stale_in(conn, scan.scan_id):
                    raise OperationError("plan_stale")
                flags = conn.execute(
                    "SELECT item FROM backlog_scan_items WHERE scan_id=? AND issue_number=?",
                    (scan.scan_id, number),
                ).fetchone()
                from adhd_hub.backlog.models import RecommendationItem

                current = RecommendationItem.model_validate_json(flags["item"])
                if not set(current.ai_protection_flags).issubset(entry["flags"]):
                    raise OperationError("protection_changed")
                ident = source.issue.identity
                primary = conn.execute(
                    """SELECT id FROM threads WHERE external_provider=? AND external_host=?
                       AND external_owner=? AND external_repo=? AND external_issue_number=?""",
                    (ident.provider, ident.host, ident.owner, ident.repo, ident.number),
                ).fetchone()
                if (primary["id"] if primary else None) != entry["linked_thread_id"]:
                    raise OperationError("source_association_changed")
                prior = self.journal.step(conn, op_id, number, "snapshot")
                expected = load_snapshot(conn, prior["result"]["snapshot_id"])
                if (
                    expected is None
                    or not snapshot.complete
                    or snapshot.snapshot_hash != expected.snapshot_hash
                ):
                    raise OperationError("source_changed")
                target = conn.execute(
                    "SELECT * FROM threads WHERE id=?", (entry["thread_id"],)
                ).fetchone()
                if entry["fingerprint"] is not None and (
                    target is None
                    or _target_fingerprint(self.hub.store._row_thread(target))
                    != entry["fingerprint"]
                ):
                    raise OperationError("destination_changed")
                if not entry["create"] and entry["root"] != number:
                    holder = self.journal.step(conn, op_id, entry["root"], "verify")
                    if holder["status"] != "succeeded":
                        raise OperationError(
                            "cluster_holder_not_verified", status="failed_retryable"
                        )
                result = apply_local(
                    conn,
                    plan=plan,
                    item=item,
                    source=source.issue,
                    snapshot=expected,
                    destination=entry["thread_id"],
                    create=entry["create"],
                    operation_id=op_id,
                )
                self.journal.set_step(conn, op_id, number, step, "succeeded", result=result)
            self._publish(result)
            return

        if step == "verify":
            with self.journal.owned(op_id, owner) as conn:
                self.journal.verify_plan(conn, op["manifest"], check_policy=False)
                result = self.journal.step(conn, op_id, number, "persist")["result"]
                verify_local(conn, plan=plan, item=item, result=result)
                event = self.journal._event(
                    conn, "item_verified", op, str(number), number, thread_id=result["thread_id"],
                )
                self.journal.set_step(
                    conn,
                    op_id,
                    number,
                    step,
                    "succeeded",
                    result=result | {"verified_event_id": event},
                )
            self._publish({"event_ids": [event]})
            return

        if step == "detach":
            if checkpoint_id := entry.get("recovery_snapshot_id"):
                with self.journal.owned(op_id, owner) as conn:
                    checkpoint = load_snapshot(conn, checkpoint_id)
                if checkpoint is None or not checkpoint.complete:
                    raise OperationError("snapshot_not_verified")
                self.remote.verify_detach_source(
                    ForgeReader(cfg, client, pulse), scan, number, checkpoint
                )
            with self.journal.owned(op_id, owner) as conn:
                # An already approved recovery can finish after another policy edit.
                self.journal.verify_plan(conn, op["manifest"], check_policy=False)
                current = self.remote.detach_checkpoint(conn, plan.plan_id, number)
                if (current.snapshot_id if current else None) != entry.get("recovery_snapshot_id"):
                    raise OperationError("plan_stale")
                result = detach_local(
                    conn,
                    plan=plan,
                    item=item,
                    result=entry["local_result"],
                    expected=entry["preview"],
                    operation_id=op_id,
                )
                self.journal.set_step(conn, op_id, number, step, "succeeded", result=result)
            self._publish(result)
            return

        raise OperationError("invalid_step")

    def sources(self, thread_id):
        thread = self.hub.store.get_thread(thread_id)
        if thread is None:
            raise KeyError(thread_id)
        primary = None
        if thread.external_issue_number:
            primary = {
                "role": "primary", "number": thread.external_issue_number,
                "provider": thread.external_provider, "host": thread.external_host,
                "owner": thread.external_owner, "repo": thread.external_repo,
                "canonical_url": thread.source_issue_url, "state": thread.external_issue_state,
            }
        with self.hub.store._conn() as conn:
            links = conn.execute(
                """SELECT l.id,l.role,l.provider,l.host,l.owner,l.repo,l.issue_number,
                   l.canonical_url,l.snapshot_id,l.created_at,l.removed_at, s.fetched_at, s.complete
                   FROM thread_source_links l LEFT JOIN forge_issue_snapshots s ON s.id=l.snapshot_id
                   WHERE thread_id=? ORDER BY l.created_at,l.id""", (thread_id,),
            ).fetchall()
        return {"schema_version": 1, "primary": primary, "links": [dict(row) for row in links]}

    def _publish(self, result):
        for event_id in result.get("event_ids") or ():
            event = self.hub.store.get_activity_event(event_id)
            if event:
                self.hub.event_bus.publish(event)
