"""Separate operator approval and read-back journal for forge mutations."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime

from adhd_hub.backlog.backup_evidence import require_export
from adhd_hub.backlog.classify import _protect
from adhd_hub.backlog.journal import ACTIVE, OperationError
from adhd_hub.backlog.local_apply import verify_local
from adhd_hub.backlog.migration_events import record_event
from adhd_hub.backlog.models import MAX_REMOTE_ITEMS, MIGRATION_LABEL, Disposition, ProtectionFlag
from adhd_hub.backlog.remote_evidence import (
    github_status,
    github_status_allows,
    has_conflicting_changes,
    matches_write,
    same_source,
)
from adhd_hub.backlog.remote_forge import RemoteForge, RemoteWriteError
from adhd_hub.backlog.scanner import ForgeReader, ScanReadError, _login, _remote_id, digest
from adhd_hub.backlog.snapshots import (
    capture_snapshot,
    has_capacity,
    load_snapshot,
    save_snapshot,
)

REMOTE_STEPS = ("precheck", "label", "comment", "close", "postcheck")
REOPEN_STEPS = ("precheck", "reopen", "unlabel", "undo_comment", "postcheck")
_REVERSALS = {"label": "unlabel", "comment": "undo_comment", "close": "reopen"}
LABEL = MIGRATION_LABEL
CLOSE_TEXT = (
    "Moved to the maintainer's private ADHD Progress Hub for internal tracking. "
    "Closed as not planned here; this is not a completion signal. "
    "The original issue and comments are unchanged."
)
UNDO_TEXT = "Reversed the earlier backlog migration notice. Local Hub history was preserved."
GITHUB_REOPEN_NOTICE = (
    "Reopening sets the GitHub status to Backlog. Hub keeps the original status "
    "in its source snapshot. Restoring a different status requires a separate GitHub edit."
)
GITHUB_CLOSE_NOTICE = "Closing sets the GitHub status to Not planned. " + GITHUB_REOPEN_NOTICE
_UNRESOLVED = {"in_flight", "acknowledged"}
_FORBID = {
    ProtectionFlag.incomplete_read,
    ProtectionFlag.locked,
    ProtectionFlag.source_conflict,
}


def _failure(exc):
    if exc.code in {"repository_mismatch", "http_412", "source_changed"}:
        return OperationError("source_changed")
    if exc.code in {"rate_limited", "deadline", "timeout", "transport_error"} or (
        exc.code.startswith("http_5") and not exc.ambiguous
    ):
        return OperationError(exc.code, status="failed_retryable", retry_after=exc.retry_after)
    return OperationError(exc.code, status="failed_permanent")


def _account(reader):
    raw = reader.json(reader.get(f"{reader.cfg.api_root()}/user"), dict)
    login = _login({"user": raw})
    account_id = _remote_id(raw.get("id"))
    if not login or not account_id:
        raise OperationError("forge_account_unknown")
    return {"id": account_id, "login": login}


def _require_github_status(raw, state):
    status = github_status(raw)
    if status == "null":
        raise OperationError("github_issue_status_null")
    if status == "absent":
        raise OperationError("github_issue_status_missing")
    if not github_status_allows(status, state):
        raise OperationError("github_issue_status_unsupported")
    return status


def _github_status_notice(entry):
    if entry["identity"]["provider"] == "github":
        if "close" in entry["writes"]:
            return GITHUB_CLOSE_NOTICE
        if "reopen" in entry["writes"]:
            return GITHUB_REOPEN_NOTICE
    return None


def _local_receipt(conn, journal, plan, item, local_id, *, require_backup=False):
    local = journal._operation(conn, local_id)
    if local["phase"] != "local" or local["plan_id"] != plan.plan_id or local["status"] in ACTIVE:
        raise OperationError("local_operation_unfinished")
    number = item.issue_number
    entry = next((row for row in local["manifest"]["items"] if row["number"] == number), None)
    if entry is None or item.disposition not in {Disposition.migrate, Disposition.consolidate}:
        raise OperationError("remote_ineligible")
    step = journal.step(conn, local_id, number, "verify")
    result = step["result"]
    if (
        step["status"] != "succeeded"
        or result.get("role") not in {"migrated", "consolidated"}
        or not result.get("changed")
    ):
        raise OperationError("not_verified")
    persisted = journal.step(conn, local_id, number, "persist")
    if persisted["status"] != "succeeded" or persisted["result"] != {
        key: value for key, value in result.items() if key != "verified_event_id"
    }:
        raise OperationError("not_verified")
    event = conn.execute(
        """SELECT id,created_at FROM activity_events WHERE id=? AND event_type='backlog.item_verified'
           AND project_slug=? AND thread_id=? AND idempotency_key=?""",
        (
            result.get("verified_event_id"),
            plan.project_slug,
            result["thread_id"],
            f"fbm:{local_id}:item_verified:{number}",
        ),
    ).fetchone()
    if event is None:
        raise OperationError("not_verified")
    snapshot = verify_local(conn, plan=plan, item=item, result=result)
    if require_backup:
        require_export(conn, event["created_at"])
    current = conn.execute(
        "SELECT item FROM backlog_scan_items WHERE scan_id=? AND issue_number=?",
        (plan.scan_id, number),
    ).fetchone()
    from adhd_hub.backlog.models import RecommendationItem

    if not current:
        raise OperationError("plan_stale")
    source = RecommendationItem.model_validate_json(current["item"])
    flags = (
        set(entry["flags"]) | set(snapshot.issue.protection_flags) | set(source.ai_protection_flags)
    )
    if (
        source.issue.source_revision != item.source_revision
        or not set(source.ai_protection_flags).issubset(entry["flags"])
        or flags & _FORBID
        or (flags and not entry["override"])
    ):
        raise OperationError("remote_protected")
    return snapshot


class RemoteReconciliation:
    def __init__(self, migration):
        self.migration = migration
        self.journal = migration.journal
        self.backlog = migration.backlog
        self.hub = migration.hub

    def _policy(self, plan, scan, *, recovery=False):
        from adhd_hub.backlog.service import BacklogError

        if plan.project_slug not in self.hub.settings.backlog_remote_projects:
            raise OperationError("remote_disabled")
        try:
            if recovery:
                cfg, binding = self.backlog._recovery_target(scan)
                return cfg, binding, scan
            project, cfg = self.backlog._matching_target(scan)
        except BacklogError as exc:
            raise OperationError(exc.code) from None
        revision, policy = self.backlog.storage.policy(project.slug)
        if policy and not policy.remote.allow_close:
            raise OperationError("remote_disabled")
        policy_hash = self.backlog._policy_hash(project, cfg, revision)
        current = scan.model_copy(
            update={
                "policy": policy,
                "policy_revision": revision,
                "policy_hash": policy_hash,
            }
        )
        return cfg, {"remote_policy_revision": revision, "remote_policy_hash": policy_hash}, current

    def _execution_policy(self, op, plan, scan):
        recovery = op["phase"] == "reopen"
        cfg, binding, current = self._policy(plan, scan, recovery=recovery)
        if (
            not recovery
            and op["manifest"].get("remote_policy_hash", scan.policy_hash)
            != binding["remote_policy_hash"]
        ):
            raise OperationError("remote_policy_changed")
        return cfg, current

    def _require_backup(self, plan, phase, policy):
        return phase == "remote" and (
            plan.project_slug in self.hub.settings.backlog_require_backup_projects
            or bool(policy and policy.remote.require_backup)
        )

    def manifest(self, plan_id, numbers, *, recovery=False, refresh=None):
        phase = "reopen" if recovery else "remote"
        if not numbers or len(numbers) > MAX_REMOTE_ITEMS or len(set(numbers)) != len(numbers):
            raise OperationError("invalid_remote_selection")
        if refresh is not None and (recovery or len(numbers) != 1 or not refresh.strip()):
            raise OperationError("invalid_remote_refresh")
        plan = self.backlog.get_plan(plan_id)
        scan = self.backlog.get_scan(plan.scan_id)
        cfg, binding, current_scan = self._policy(plan, scan, recovery=recovery)
        policy = current_scan.policy
        if not recovery:
            if current_scan.policy_hash == scan.policy_hash:
                binding = {}
            elif refresh is None:
                raise OperationError("remote_policy_refresh_required")
        remote = policy.remote if policy else None
        if remote and not recovery and len(numbers) > remote.max_closes_per_run:
            raise OperationError("invalid_remote_selection")
        require_backup = self._require_backup(plan, phase, policy)
        local = self.journal.local_operation(plan_id)
        if not local or local["status"] in ACTIVE:
            raise OperationError("local_operation_unfinished")
        items = {item.issue_number: item for item in plan.items}
        local_entries = {row["number"]: row for row in local["manifest"]["items"]}
        entries = []
        status_notice = None
        with self.hub.store._conn() as conn:
            for number in sorted(numbers):
                if number not in items or (
                    not recovery
                    and policy
                    and items[number].disposition not in policy.modes_allowed
                ):
                    raise OperationError("remote_ineligible")
                snapshot = _local_receipt(
                    conn,
                    self.journal,
                    plan,
                    items[number],
                    local["id"],
                    require_backup=require_backup,
                )
                entry = {
                    "number": number,
                    "local_operation_id": local["id"],
                    "identity": snapshot.issue.identity.model_dump(mode="json"),
                    "baseline": snapshot.snapshot_id,
                    "label": remote.label if remote else LABEL,
                    "close_reason": "not_planned" if scan.repository.provider == "github" else None,
                }
                if recovery:
                    entry.update(self._recovery(conn, plan_id, number))
                else:
                    if snapshot.issue.state != "open":
                        raise OperationError("remote_ineligible")
                    entry["supersedes"] = self.journal.remote_predecessor(
                        conn,
                        plan_id,
                        number,
                        phase,
                        replace=refresh is not None,
                    )
                    entry["writes"] = ["label", "comment", "close"]
                    if remote and not remote.comment:
                        entry["writes"].remove("comment")
                marker = digest(
                    [plan_id, snapshot.snapshot_id, number, phase, entry.get("supersedes")]
                )
                notice = _github_status_notice(entry)
                status_notice = notice or status_notice
                comment = UNDO_TEXT if recovery else CLOSE_TEXT
                if notice:
                    comment = f"{comment}\n\n{notice}"
                entry["comment"] = (
                    f"{comment}\n\n<!-- adhd-hub:fbm:{marker} -->"
                    if ("undo_comment" if recovery else "comment") in entry["writes"]
                    else None
                )
                entries.append(entry)

        with self.migration.client() as client:
            reader = ForgeReader(cfg, client, lambda: False)
            forge = RemoteForge(reader)
            try:
                actor = _account(reader)
                forge.check_write_scope()
                label_ids = {
                    label: forge.lookup_label(label)
                    for label in sorted(
                        {
                            row["label"]
                            for row in entries
                            if "label" in row["writes"] or "unlabel" in row["writes"]
                        }
                    )
                }
                for entry in entries:
                    label = entry["label"]
                    label_id = label_ids.get(label)
                    if "label" in entry["writes"]:
                        entry["label_id"] = label_id
                        with self.hub.store._conn() as conn:
                            before = self._load(conn, entry["baseline"])
                        if refresh is not None:
                            before = self._refreshed(
                                reader,
                                current_scan,
                                entry,
                                before,
                                actor,
                                local_entries[entry["number"]]["flags"],
                            )
                        if forge.github:
                            status = _require_github_status(before.raw, "open")
                            if refresh is None:
                                live = _require_github_status(reader.issue(entry["number"]), "open")
                                if live != status:
                                    raise OperationError("remote_source_changed")
                        if label.casefold() in before.issue.labels:
                            if not self._has_label(before, label, label_id):
                                raise OperationError("remote_label_changed")
                            entry["writes"].remove("label")
                        self._ensure_capacity(before, entry, recovery=False)
                    if recovery:
                        if entry["actor"] != actor:
                            raise OperationError("forge_account_changed")
                        if "unlabel" in entry["writes"] and entry["label_id"] != label_id:
                            raise OperationError("remote_label_changed")
                        with self.hub.store._conn() as conn:
                            expected = self._load(conn, entry["baseline"])
                        current = capture_snapshot(reader, scan, entry["number"], None, strict=True)
                        if forge.github:
                            _require_github_status(current.raw, current.issue.state)
                        if not same_source(expected, current):
                            raise OperationError("recovery_source_changed")
                        self._ensure_capacity(current, entry, recovery=True)
            except RemoteWriteError as exc:
                raise _failure(exc) from None
        return {
            "phase": phase,
            "plan_id": plan.plan_id,
            "version": plan.version,
            "project_slug": plan.project_slug,
            "scan_id": scan.scan_id,
            "policy_hash": plan.policy_hash,
            "plan_token": digest(plan.model_dump(mode="json", exclude={"state"})),
            "repository": scan.repository.model_dump(mode="json"),
            "repository_id": scan.repository_id,
            "actor": actor,
            "require_backup": require_backup,
            "refresh_reason": refresh,
            "expected_close_count": 0 if recovery else len(entries),
            "expected_reopen_count": sum("reopen" in row["writes"] for row in entries),
            "expected_comment_count": sum(row["comment"] is not None for row in entries),
            "items": entries,
            **({"github_status_notice": status_notice} if status_notice else {}),
            **binding,
        }

    @staticmethod
    def _ensure_capacity(snapshot, entry, *, recovery):
        writes = set(entry["writes"])
        comments = len(writes & {"comment", "undo_comment"})
        timeline = len(writes & {"label", "unlabel", "close", "reopen"})
        # Reserve capacity for verified compensation as well as the planned writes.
        multiplier = 1 if recovery else 2
        if not has_capacity(
            snapshot, comments=comments * multiplier, timeline=timeline * multiplier
        ):
            raise OperationError("remote_snapshot_capacity")

    @staticmethod
    def _refreshed(reader, scan, entry, original, actor, original_flags):
        latest = capture_snapshot(reader, scan, entry["number"], None, strict=True)
        if (
            not latest.complete
            or latest.issue.identity != original.issue.identity
            or latest.raw["id"] != original.raw["id"]
            or latest.issue.state != "open"
        ):
            raise OperationError("remote_source_changed")
        classification = latest.issue.model_copy(deep=True)
        _protect(classification, datetime.now(UTC), 0, scan.policy)
        flags = set(classification.protection_flags) | set(original_flags)
        assignees = latest.raw.get("assignees")
        if isinstance(assignees, list) and any(
            _login({"user": user}) != actor["login"] for user in assignees
        ):
            flags.add(ProtectionFlag.assigned_other)
        assignee = latest.raw.get("assignee")
        if isinstance(assignee, dict) and _login({"user": assignee}) != actor["login"]:
            flags.add(ProtectionFlag.assigned_other)
        if flags & _FORBID or (flags and scan.policy and not scan.policy.protect.allow_overrides):
            raise OperationError("remote_protected")
        entry["refresh"] = {
            "snapshot_id": latest.snapshot_id,
            "revision": latest.issue.source_revision,
            "title": latest.issue.title,
            "body_hash": latest.issue.body_hash,
            "comment_count": latest.issue.comment_count,
            "url": latest.issue.canonical_url,
            "protection_flags": sorted(flags),
        }
        return latest

    def _recovery(self, conn, plan_id, number):
        if self.journal.prior_remote_item(conn, plan_id, number, "reopen"):
            raise OperationError("remote_already_approved")
        prior = self.journal.prior_remote_item(conn, plan_id, number, "remote")
        if prior is None or prior["status"] in ACTIVE:
            raise OperationError("remote_operation_unfinished")
        op = self.journal._operation(conn, prior["id"])
        writes = []
        checkpoint = None
        for step, undo in _REVERSALS.items():
            row = self.journal.step(conn, prior["id"], number, step)
            result = row["result"]
            if row["status"] != "succeeded" and result.get("delivery") in _UNRESOLVED:
                raise OperationError("remote_outcome_unresolved")
            if row["status"] == "succeeded" and result.get("mutated"):
                writes.append(undo)
                checkpoint = result["snapshot_id"]
        if not writes:
            raise OperationError("nothing_to_reopen")
        entry = next(row for row in op["manifest"]["items"] if row["number"] == number)
        return {
            "prior_operation_id": prior["id"],
            "baseline": checkpoint,
            "actor": op["manifest"]["actor"],
            "label": entry["label"],
            "label_id": entry["label_id"],
            "writes": [step for step in REOPEN_STEPS if step in writes],
        }

    def detach_checkpoint(self, conn, plan_id, number):
        effects = self.journal.remote_effects(conn, plan_id, number)
        if not effects:
            return None
        recovered = self.journal.prior_remote_item(conn, plan_id, number, "reopen")
        if not recovered or recovered["status"] in ACTIVE:
            raise OperationError("remote_recovery_required")
        op = self.journal._operation(conn, recovered["id"])
        entry = next(row for row in op["manifest"]["items"] if row["number"] == number)
        for effect in effects:
            undo = _REVERSALS.get(effect["step"])
            if (
                effect["id"] != entry["prior_operation_id"]
                or effect["status"] != "succeeded"
                or json.loads(effect["result"]).get("mutated") is not True
                or undo not in entry["writes"]
            ):
                raise OperationError("remote_recovery_required")
            reversed_step = self.journal.step(conn, op["id"], number, undo)
            if (
                reversed_step["status"] != "succeeded"
                or reversed_step["result"].get("mutated") is not True
            ):
                raise OperationError("remote_recovery_required")
        checked = self.journal.step(conn, op["id"], number, "postcheck")
        if checked["status"] != "succeeded":
            raise OperationError("remote_recovery_required")
        snapshot = self._load(conn, checked["result"]["snapshot_id"])
        if snapshot.issue.state != "open":
            raise OperationError("remote_recovery_required")
        return snapshot

    @staticmethod
    def verify_detach_source(reader, scan, number, checkpoint):
        current = capture_snapshot(reader, scan, number, None, strict=True)
        if not same_source(checkpoint, current):
            raise OperationError("recovery_source_changed")

    @staticmethod
    def _has_label(snapshot, name, label_id):
        return any(
            label.get("name") == name and label.get("id") == label_id
            for label in snapshot.raw.get("labels", [])
            if isinstance(label, dict)
        )

    @staticmethod
    def _load(conn, snapshot_id):
        snapshot = load_snapshot(conn, snapshot_id)
        if snapshot is None or not snapshot.complete:
            raise OperationError("snapshot_not_verified")
        return snapshot

    def _boundaries(self, conn, op, plan, item, entry, step, *, readback=False):
        self.journal.verify_plan(
            conn,
            op["manifest"],
            check_policy=op["phase"] != "reopen" and not readback,
        )
        action = conn.execute(
            "SELECT status,payload FROM pending_actions WHERE id=?", (op["action_id"],)
        ).fetchone()
        if not action or action["status"] != "approved":
            raise OperationError("remote_approval_lost")
        approval = json.loads(action["payload"])
        if (
            approval["approval_hash"] != op["approval_hash"]
            or digest(approval["manifest"]) != op["approval_hash"]
        ):
            raise OperationError("remote_approval_lost")
        require_backup = False
        if not readback:
            notice = _github_status_notice(entry)
            if notice and op["manifest"].get("github_status_notice") != notice:
                raise OperationError("remote_new_approval_required")
            _, policy = self.backlog.storage.policy(plan.project_slug)
            require_backup = self._require_backup(plan, op["phase"], policy)
            if op["manifest"]["require_backup"] != require_backup:
                raise OperationError("remote_policy_changed")
        original = _local_receipt(
            conn,
            self.journal,
            plan,
            item,
            entry["local_operation_id"],
            require_backup=require_backup,
        )
        before = entry["baseline"]
        if op["phase"] == "remote" and original.snapshot_id != before:
            raise OperationError("snapshot_not_verified")
        order = REMOTE_STEPS if op["phase"] == "remote" else REOPEN_STEPS
        if step != "precheck":
            number = entry["number"]
            if require_backup and entry.get("refresh"):
                refreshed = self.journal.step(conn, op["id"], number, "precheck")
                if refreshed["status"] != "succeeded":
                    raise OperationError("remote_checkpoint_missing")
                require_export(conn, refreshed["updated_at"])
            previous = self.journal.step(conn, op["id"], number, order[order.index(step) - 1])
            if previous["status"] != "succeeded":
                raise OperationError("remote_checkpoint_missing")
            before = previous["result"]["snapshot_id"]
        return self._load(conn, before)

    def execute(self, op, owner, plan, scan, item, entry, step, client):
        op_id, number = op["id"], entry["number"]

        def pulse():
            with self.journal.owned(op_id, owner):
                return False

        from adhd_hub.backlog.service import BacklogError

        with self.journal.owned(op_id, owner) as conn:
            result = self.journal.step(conn, op_id, number, step)["result"]
            dispatched = result.get("delivery") in _UNRESOLVED
            readback = op["readback_only"] or step == "postcheck" or dispatched
            if op["readback_only"] and step in entry["writes"] and not dispatched:
                raise OperationError("remote_new_approval_required")
            before = self._boundaries(conn, op, plan, item, entry, step, readback=readback)
        current_scan = scan
        try:
            if readback:
                _, cfg = self.backlog._matching_target(scan)
            else:
                cfg, current_scan = self._execution_policy(op, plan, scan)
        except BacklogError as exc:
            raise OperationError(exc.code) from None
        reader = ForgeReader(cfg, client, pulse)
        forge = RemoteForge(reader)
        try:
            actor = _account(reader)
            if actor != op["manifest"]["actor"]:
                raise OperationError("forge_account_changed")
            current = capture_snapshot(reader, current_scan, number, None, strict=True)
            if forge.github and not readback and (step == "precheck" or step in entry["writes"]):
                _require_github_status(current.raw, current.issue.state)
            if step == "precheck":
                self._ensure_capacity(current, entry, recovery=op["phase"] == "reopen")
            if step == "precheck" and entry.get("refresh"):
                if not current.complete or current.snapshot_id != entry["refresh"]["snapshot_id"]:
                    raise OperationError("remote_source_changed")
                self._success(op, owner, plan, item, entry, step, current)
                return
            if dispatched:
                self._resolve(op, owner, plan, item, entry, step, before, current, result)
                return
            if not same_source(before, current):
                raise OperationError("remote_source_changed")
            if step not in entry["writes"]:
                self._success(op, owner, plan, item, entry, step, current)
                return
            if step in {"comment", "undo_comment"}:
                marker = entry["comment"].splitlines()[-1]
                if any(marker in (row.get("body") or "") for row in current.comments):
                    raise OperationError("remote_marker_present")
            self._write(
                op, owner, plan, scan, current_scan, item, entry, step, before, forge, current
            )
        except RemoteWriteError as exc:
            raise _failure(exc) from None

    def _write(
        self, op, owner, plan, scan, current_scan, item, entry, step, before, forge, current
    ):
        op_id, number = op["id"], entry["number"]
        reader = forge.reader
        for attempt in range(3):
            forge.check_write_scope()
            if (
                step in {"label", "unlabel"}
                and forge.lookup_label(entry["label"]) != entry["label_id"]
            ):
                raise OperationError("remote_label_changed")
            live = reader.issue(number)
            if forge.github:
                _require_github_status(live, current.issue.state)
            if live != current.raw:
                raise OperationError("remote_source_changed")
            cfg, _ = self._execution_policy(op, plan, scan)
            if cfg.token != reader.cfg.token:
                raise OperationError("forge_credentials_changed")
            intent = {"delivery": "in_flight", "before": before.snapshot_id}
            with self.journal.owned(op_id, owner) as conn:
                self._boundaries(conn, op, plan, item, entry, step)
                self.journal.set_step(
                    conn, op_id, number, step, "running", result=intent, count=False
                )
            try:
                self._dispatch(forge, step, entry)
            except RemoteWriteError as exc:
                if exc.ambiguous:
                    intent["code"] = exc.code
                    with self.journal.owned(op_id, owner) as conn:
                        self.journal.set_step(
                            conn,
                            op_id,
                            number,
                            step,
                            "running",
                            result=intent,
                            count=False,
                        )
                    break
                delay = exc.retry_after if exc.retry_after is not None else 2**attempt
                with self.journal.owned(op_id, owner) as conn:
                    attempt_count = self.journal.step(conn, op_id, number, step)["attempts"]
                    event_id = record_event(
                        conn, "backlog.remote_outcome_observed", plan.project_slug,
                        f"fbm:{op_id}:remote_outcome:{number}:{step}:rejected:{attempt_count}:{attempt}",
                        metadata={
                            "operation_id": op_id, "issue_number": number, "step": step,
                            "status": "verified_not_applied", "previous_status": "in_flight",
                            "error": exc.code, "external_fingerprint": before.snapshot_id,
                        },
                    )
                    rejected = {
                        "delivery": "rejected", "code": exc.code, "before": before.snapshot_id,
                        "observation": {"outcome": "verified_not_applied", "event_id": event_id},
                    }
                    if exc.code == "rate_limited":
                        rejected["retry_at"] = time.time() + delay
                    self.journal.set_step(
                        conn,
                        op_id,
                        number,
                        step,
                        "running",
                        result=rejected,
                        count=False,
                    )
                if exc.code != "rate_limited" or attempt == 2 or delay > 2:
                    raise
                until = time.monotonic() + delay
                while (remaining := until - time.monotonic()) > 0:
                    reader.check()
                    time.sleep(min(remaining, 0.1))
                current = capture_snapshot(reader, current_scan, number, None, strict=True)
                if not same_source(before, current):
                    raise OperationError("remote_source_changed") from None
                if _account(reader) != op["manifest"]["actor"]:
                    raise OperationError("forge_account_changed") from None
            else:
                intent["delivery"] = "acknowledged"
                with self.journal.owned(op_id, owner) as conn:
                    self.journal.set_step(
                        conn, op_id, number, step, "running", result=intent, count=False
                    )
                break
        try:
            current = capture_snapshot(reader, current_scan, number, None, strict=True)
        except ScanReadError as exc:
            if exc.code == "cancelled":
                raise
            raise OperationError("remote_readback_unavailable", status="failed_retryable") from None
        self._resolve(op, owner, plan, item, entry, step, before, current, intent)

    @staticmethod
    def _dispatch(forge, step, entry):
        number = entry["number"]
        if step in {"label", "unlabel"}:
            method = forge.add_label if step == "label" else forge.remove_label
            method(number, entry["label"], entry["label_id"])
        elif step in {"comment", "undo_comment"}:
            forge.comment(number, entry["comment"])
        else:
            forge.set_state(number, "closed" if step == "close" else "open")

    def _resolve(self, op, owner, plan, item, entry, step, before, current, intent):
        # Keep the durable dispatch intent, including a lost acknowledgement code.
        intent = {key: intent[key] for key in ("before", "delivery", "code") if key in intent}
        if intent["before"] == before.snapshot_id and matches_write(
            before,
            current,
            step,
            entry,
            op["manifest"]["actor"],
            acknowledged=intent["delivery"] == "acknowledged",
        ):
            self._success(op, owner, plan, item, entry, step, current, intent=intent)
            return
        outcome = (
            "externally_modified"
            if has_conflicting_changes(before, current, step, entry, op["manifest"]["actor"])
            else "ambiguous"
        )
        number = entry["number"]
        with self.journal.owned(op["id"], owner) as conn:
            self._boundaries(conn, op, plan, item, entry, step, readback=True)
            evidence = self._record_observation(conn, op, number, step, current, intent, outcome)
            self.journal.set_step(
                conn, op["id"], number, step, "needs_review",
                result=intent | {"observation": evidence},
                error="remote_outcome_unresolved",
            )
        raise OperationError("remote_outcome_unresolved")

    def _record_observation(self, conn, op, number, step, snapshot, intent, outcome):
        snapshot_id = save_snapshot(conn, snapshot)
        attempt = self.journal.step(conn, op["id"], number, step)["attempts"]
        event_id = record_event(
            conn, "backlog.remote_outcome_observed", op["manifest"]["project_slug"],
            f"fbm:{op['id']}:remote_outcome:{number}:{step}:{attempt}:{outcome}:{snapshot_id}",
            metadata={
                "operation_id": op["id"], "issue_number": number, "step": step,
                "status": outcome, "previous_status": intent["delivery"],
                "fingerprint": snapshot_id, "external_fingerprint": intent["before"],
            },
        )
        return {"outcome": outcome, "snapshot_id": snapshot_id, "event_id": event_id}

    def _success(self, op, owner, plan, item, entry, step, snapshot, *, intent=None):
        number = entry["number"]
        mutated = intent is not None
        with self.journal.owned(op["id"], owner) as conn:
            # An existing write can be verified after a policy edit without approving another.
            self._boundaries(
                conn,
                op,
                plan,
                item,
                entry,
                step,
                readback=op["readback_only"] or mutated or step == "postcheck",
            )
            evidence = (
                self._record_observation(conn, op, number, step, snapshot, intent, "verified_applied")
                if mutated else None
            )
            snapshot_id = evidence["snapshot_id"] if evidence else save_snapshot(conn, snapshot)
            result = {"snapshot_id": snapshot_id, "mutated": mutated, "state": snapshot.issue.state}
            if evidence:
                result.update(intent=intent, observation=evidence)
                if step == "reopen" and (notice := op["manifest"].get("github_status_notice")):
                    result["github_status_notice"] = notice
            event = None
            if mutated or step == "postcheck" or (step == "precheck" and entry.get("refresh")):
                local = self.journal.step(conn, entry["local_operation_id"], number, "verify")
                event = self.journal._event(
                    conn,
                    "remote_step_verified",
                    op,
                    f"{number}:{step}",
                    number,
                    thread_id=local["result"]["thread_id"],
                    step=step,
                )
            self.journal.set_step(conn, op["id"], number, step, "succeeded", result=result)
        if event:
            self.migration._publish({"event_ids": [event]})
