from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from types import SimpleNamespace

import httpx
import pytest
from test_backlog_migration import (
    NUMBER,
    OPERATOR_KEY,
    _approval_url,
    _approve,
    _draft,
    _ok,
    _steps,
    _submit,
    _wait,
)

from adhd_hub.backlog import migration, service
from adhd_hub.backlog.reconciliation import GITHUB_CLOSE_NOTICE, GITHUB_REOPEN_NOTICE, LABEL

pytest_plugins = ["test_backlog_migration"]

OPERATOR = {"x-hub-backlog-approval": OPERATOR_KEY}
SELECTION = {"phase": "remote", "issue_numbers": [NUMBER]}
ACTOR = "forge-operator"
_DEFAULT_STATUS = object()
_MISSING_STATUS = object()
GITHUB_BACKLOG = {"category": "backlog", "id": 2, "name": "Backlog"}
GITHUB_TODO = {"category": "planned", "id": 3, "name": "Todo"}
GITHUB_IN_PROGRESS = {"category": "started", "id": 4, "name": "In progress"}
GITHUB_IN_REVIEW = {"category": "started", "id": 8, "name": "In review"}
GITHUB_NOT_PLANNED = {"category": "not_planned", "id": 6, "name": "Not planned"}


@pytest.fixture
def remote(sandbox, monkeypatch):
    return _prepare_remote(sandbox, monkeypatch)


def _prepare_remote(sandbox, monkeypatch, *, initial_status=_DEFAULT_STATUS):
    api, state, start = sandbox
    if initial_status is _DEFAULT_STATUS and state.provider == "github":
        state.issue["status"] = GITHUB_BACKLOG
    elif initial_status is not _DEFAULT_STATUS and initial_status is not _MISSING_STATUS:
        state.issue["status"] = initial_status
    path, _ = _draft(api)
    applied = _wait(api, _ok(_approve(api, _submit(api, path))))
    assert applied["status"] == "completed"
    state.thread_id = _steps(applied)["verify"]["result"]["thread_id"]
    state.local_op_id = applied["id"]
    state.writes = []
    state.hooks = {}
    state.comments = [
        {
            "id": 501,
            "user": {"login": "agent"},
            "author_association": "MEMBER",
            "body": "Original checkpoint comment",
            "created_at": "2025-01-26T08:00:00Z",
            "updated_at": "2025-01-27T08:00:00Z",
        }
    ]
    state.timeline = [{"id": 701, "event": "commented"}]
    state.account = ACTOR
    state.account_id = 1234
    state.preflight = 200
    state.hide_events = False
    state.last_mutation = None
    label = {"id": 71, "name": LABEL}

    def transport(req):
        endpoint = req.url.path
        root = "/repos/demo/board"
        suffix = endpoint.split(root, 1)[-1]
        assert req.url.host == ("git.test" if state.provider == "gitea" else "api.github.com")
        assert req.headers["Authorization"] == "Bearer fixture-read-token"
        state.calls.append((req.method, req.url.host, endpoint))
        if req.method == "GET":
            if endpoint.endswith("/user"):
                return httpx.Response(200, json={"login": state.account, "id": state.account_id})
            if suffix == "":
                return httpx.Response(
                    state.preflight, json={"full_name": "demo/board", "private": False, "id": 123}
                )
            if suffix == f"/labels/{LABEL}":
                return httpx.Response(200, json=label)
            if suffix == "/labels":
                return httpx.Response(200, json=[label])
            if suffix == "/issues":
                return httpx.Response(200, json=[state.issue])
            if suffix == f"/issues/{NUMBER}":
                return httpx.Response(200, json=state.issue, headers={"ETag": '"issue-7"'})
            if suffix == f"/issues/{NUMBER}/comments":
                return httpx.Response(200, json=state.comments)
            if suffix == f"/issues/{NUMBER}/timeline":
                return httpx.Response(200, json=state.timeline)
            raise AssertionError(endpoint)
        data = json.loads(req.content) if req.content else {}
        if req.method == "PATCH":
            assert suffix == f"/issues/{NUMBER}"
            if state.provider == "github":
                assert "If-Match" not in req.headers
                if data["state"] == "closed":
                    assert data["state_reason"] == "not_planned"
            else:
                assert "state_reason" not in data
            action = "close" if data["state"] == "closed" else "reopen"
        elif suffix == f"/issues/{NUMBER}/comments":
            action = "undo_comment" if data["body"].startswith("Reversed") else "comment"
        elif req.method == "DELETE":
            assert suffix in {f"/issues/{NUMBER}/labels/{LABEL}", f"/issues/{NUMBER}/labels/71"}
            action = "unlabel"
        else:
            assert suffix == f"/issues/{NUMBER}/labels"
            assert data["labels"] == ([LABEL] if state.provider == "github" else [71])
            action = "label"
        state.writes.append((action, data))
        hook = state.hooks.get(action)
        if hook and (response := hook("before", req)) is not None:
            return response
        state.last_mutation = action
        state.issue["updated_at"] = f"2025-02-01T08:{len(state.writes):02}:00Z"
        if action in {"comment", "undo_comment"}:
            state.comments.append(
                {
                    "id": 501 + len(state.comments),
                    "body": data["body"],
                    "user": {"login": state.account, "id": state.account_id},
                }
            )
            state.issue["comments"] = len(state.comments)
        else:
            if action in {"close", "reopen"}:
                state.issue["state"] = data["state"]
                state.issue["state_reason"] = data.get("state_reason")
                if state.provider == "github":
                    state.issue["status"] = GITHUB_NOT_PLANNED if action == "close" else GITHUB_BACKLOG
                    if action == "reopen":
                        state.issue["state_reason"] = "reopened"
            elif action == "label":
                state.issue["labels"] = [*state.issue["labels"], label]
            else:
                state.issue["labels"] = [
                    row for row in state.issue["labels"] if row["id"] != label["id"]
                ]
            names = {
                "close": "closed",
                "reopen": "reopened",
                "label": "labeled",
                "unlabel": "unlabeled",
            }
            if not state.hide_events:
                state.timeline.append(
                    {
                        "id": 702 + len(state.timeline),
                        "event" if state.provider == "github" else "type": (
                            names[action]
                            if state.provider == "github"
                            else {
                                "label": "label",
                                "unlabel": "label",
                                "close": "close",
                                "reopen": "reopen",
                            }[action]
                        ),
                        "actor" if state.provider == "github" else "user": {
                            "login": state.account,
                            "id": state.account_id,
                        },
                    }
                )
        if hook and (response := hook("after", req)) is not None:
            return response
        return httpx.Response(200, json={})

    def forge_client(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(migration, "httpx", SimpleNamespace(Client=forge_client))
    monkeypatch.setattr(service, "httpx", SimpleNamespace(Client=forge_client))
    api.hub.settings.backlog_remote_projects = ["demo"]
    return api, state, path, start


def _pending(api, path):
    return _ok(api.agent.post(f"{path}/submit", json=SELECTION))["action"]


def _approve_remote(api, action, **overrides):
    manifest = action["payload"]["manifest"]
    payload = {
        "approval_hash": action["payload"]["approval_hash"],
        "confirm_remote_changes": True,
        **{
            key: manifest[key]
            for key in (
                "expected_close_count",
                "expected_reopen_count",
                "expected_comment_count",
            )
        },
    }
    return api.browser.post(_approval_url(action), json=payload | overrides, headers=OPERATOR)


def _retry(api, path, op_id):
    return api.browser.post(
        f"{path}/items/{NUMBER}/retry",
        params={"operation_id": op_id},
        headers=OPERATOR,
    )


def _actions(state):
    return [action for action, _ in state.writes]


def test_separate_remote_approval_and_verified_reopen(remote):
    api, state, path, _ = remote
    api.hub.settings.backlog_remote_projects = []
    disabled = api.agent.post(f"{path}/preview", json=SELECTION)
    assert (disabled.status_code, disabled.json()["detail"]) == (409, "remote_disabled")
    api.hub.settings.backlog_remote_projects = ["demo"]
    preview = _ok(api.agent.post(f"{path}/preview", json=SELECTION))
    action = _pending(api, path)
    assert preview["approval_hash"] == action["payload"]["approval_hash"]
    assert _ok(api.agent.get(path))["state"] == "awaiting_remote_approval"
    assert preview["expected_close_count"] == preview["expected_comment_count"] == 1
    assert not state.writes
    denied = api.agent.post(
        _approval_url(action), json={"confirm_remote_changes": True}, headers=OPERATOR
    )
    assert denied.status_code == 403
    stale = _approve_remote(api, action, expected_close_count=0)
    assert (stale.status_code, stale.json()["detail"]) == (409, "count_mismatch")
    assert not state.writes
    result = _wait(api, _ok(_approve_remote(api, action)))
    assert result["status"] == "completed", result
    assert _ok(api.agent.get(path))["state"] == "reconciled"
    assert _actions(state) == ["label", "comment", "close"]
    assert state.issue["state"] == "closed"
    assert api.hub.store.get_thread(state.thread_id).status == "open"
    assert _ok(_approve_remote(api, action))["operation_id"] == result["id"]
    assert api.agent.post(f"{path}/submit", json=SELECTION).status_code == 409
    assert len(state.writes) == 3

    api.hub.store.add_progress_note("demo", "Progress after migration", thread_id=state.thread_id)
    recovery = f"{path}/items/{NUMBER}/reopen"
    preview = _ok(api.agent.post(recovery, params={"preview_only": True}))
    assert preview["items"][0]["writes"] == ["reopen", "unlabel", "undo_comment"]
    rewind = _ok(api.agent.post(recovery))["action"]
    assert _wait(api, _ok(_approve_remote(api, rewind)))["status"] == "completed"
    assert _ok(api.agent.get(path))["state"] == "remote_recovered"
    assert _actions(state) == ["label", "comment", "close", "reopen", "unlabel", "undo_comment"]
    assert state.issue["state"] == "open"
    assert not state.issue["labels"]
    assert "adhd-hub:fbm:" in state.comments[1]["body"]
    assert "adhd-hub:fbm:" in state.comments[2]["body"]
    with api.hub.store._conn() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM thread_source_links WHERE removed_at IS NULL"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM progress_notes WHERE thread_id=?",
                (state.thread_id,),
            ).fetchone()[0]
            == 2
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM activity_events WHERE event_type='backlog.remote_step_verified'",
            ).fetchone()[0]
            == 8
        )


@pytest.mark.parametrize(
    "loss", ["comment_success", "close_success", "close_absent", "close_without_event"]
)
def test_ambiguous_writes_reconcile_without_repeating(remote, loss):
    api, state, path, _ = remote
    step = "comment" if loss == "comment_success" else "close"

    def lose_response(boundary, request):
        if (boundary == "before") == (loss == "close_absent"):
            if loss == "close_without_event":
                state.timeline.pop()
            raise httpx.ReadTimeout("lost", request=request)

    state.hooks[step] = lose_response
    result = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    if loss.endswith("_success"):
        assert result["status"] == "completed", result
        assert state.issue["state"] == "closed"
    else:
        assert _steps(result)["close"]["last_error_code"] == "remote_outcome_unresolved"
        state.hooks.clear()
        retried = _wait(api, _ok(_retry(api, path, result["id"]), 202))
        assert _steps(retried)["close"]["status"] == "needs_review"
        assert (
            api.agent.post(f"{path}/items/{NUMBER}/reopen").json()["detail"]
            == "remote_outcome_unresolved"
        )
    assert _actions(state) == ["label", "comment", "close"]
    assert len(state.comments) == 2


@pytest.mark.parametrize("boundary", ["before_first_write", "between_steps", "durable_state_lost"])
def test_source_or_local_drift_prevents_closure(remote, boundary):
    api, state, path, _ = remote
    action = _pending(api, path)
    runner = api.hub.backlog.migration
    original = runner._execute_step

    def inject(op, owner, plan, scan, item, source, entry, step, client):
        if step == "precheck" and boundary == "before_first_write":
            state.comments[0]["body"] = "Independent edit"
        if step == "close" and boundary == "between_steps":
            state.issue["body"] += "Independent update"
        if step == "close" and boundary == "durable_state_lost":
            with api.hub.store._conn() as conn:
                conn.execute(
                    "UPDATE thread_source_links SET removed_at='2025-03-01' WHERE thread_id=?",
                    (state.thread_id,),
                )
        return original(op, owner, plan, scan, item, source, entry, step, client)

    runner._execute_step = inject
    result = _wait(api, _ok(_approve_remote(api, action)))
    assert result["status"] == "completed_with_failures"
    assert state.issue["state"] == "open"
    assert _actions(state) == ([] if boundary == "before_first_write" else ["label", "comment"])


@pytest.mark.parametrize("status", [403, 422, 429])
def test_known_rejections_have_no_ambiguous_write_to_replay(remote, status):
    api, state, path, _ = remote
    retries = 0

    def reject(boundary, request):
        nonlocal retries
        if boundary == "before" and (status != 429 or retries == 0):
            retries += 1
            return httpx.Response(status, headers={"Retry-After": "0"} if status == 429 else {})
        return None

    state.hooks["close"] = reject
    result = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    if status == 429:
        assert result["status"] == "completed", result
        assert _actions(state) == ["label", "comment", "close", "close"]
    else:
        assert _steps(result)["close"]["status"] == "failed_permanent"
        assert _steps(result)["close"]["last_error_code"] == f"http_{status}"
        state.hooks.clear()
        recovery = _ok(api.agent.post(f"{path}/items/{NUMBER}/reopen"))["action"]
        assert recovery["payload"]["manifest"]["expected_reopen_count"] == 0
        assert _wait(api, _ok(_approve_remote(api, recovery)))["status"] == "completed"
        assert _actions(state) == ["label", "comment", "close", "unlabel", "undo_comment"]
        assert state.issue["state"] == "open"


@pytest.mark.parametrize("boundary", ["before_dispatch", "after_applied", "before_commit"])
@pytest.mark.parametrize("write_step", ["label", "comment", "close"])
def test_restart_reconciles_durable_intent_without_replaying(
    remote, monkeypatch, boundary, write_step
):
    api, state, path, start = remote
    runner = api.hub.backlog.migration

    class WorkerExited(BaseException):
        pass

    original_dispatch = runner.remote._dispatch
    original_save_step = runner.journal.set_step

    def dispatch(forge, step, entry):
        if step == write_step and boundary == "before_dispatch":
            raise WorkerExited
        original_dispatch(forge, step, entry)
        if step == write_step and boundary == "after_applied":
            raise WorkerExited

    def save_step(conn, op_id, number, step, status, **kwargs):
        if step == write_step and status == "succeeded" and boundary == "before_commit":
            raise WorkerExited
        return original_save_step(conn, op_id, number, step, status, **kwargs)

    with monkeypatch.context() as injected:
        injected.setattr(runner, "_enqueue", lambda op_id: {})
        op_id = _ok(_approve_remote(api, _pending(api, path)))["operation_id"]
        injected.setattr(runner.remote, "_dispatch", dispatch)
        injected.setattr(runner.journal, "set_step", save_step)
        with pytest.raises(WorkerExited):
            runner.run(op_id)
    with api.hub.store._conn() as conn:
        interrupted = runner.journal.step(conn, op_id, NUMBER, write_step)
        assert interrupted["status"] == "running" and interrupted["result"]["before"]
        key = f"fbm:{op_id}:remote_step_verified:{NUMBER}:{write_step}"
        assert not conn.execute(
            "SELECT 1 FROM activity_events WHERE idempotency_key=?", (key,)
        ).fetchone()
        conn.execute("UPDATE backlog_operations SET lease_expires_at=0 WHERE id=?", (op_id,))
    api.hub._forge_jobs.shutdown(wait=True)
    restarted = start()
    assert _ok(restarted.agent.get(f"/api/backlog/operations/{op_id}"))["status"] == "interrupted"

    receipt = _ok(
        restarted.browser.post(f"/api/backlog/operations/{op_id}/resume", headers=OPERATOR),
        202,
    )
    resumed = _wait(restarted, receipt)
    assert state.issue["state"] == ("open" if boundary == "before_dispatch" else "closed")
    if boundary == "before_dispatch":
        assert _steps(resumed)[write_step]["last_error_code"] == "remote_outcome_unresolved"
        ordered = ["label", "comment", "close"]
        assert _actions(state) == ordered[: ordered.index(write_step)]
    else:
        assert resumed["status"] == "completed", resumed
        assert _actions(state) == ["label", "comment", "close"]


@pytest.mark.parametrize(
    ("write_step", "ack_lost"),
    [("close", False), ("label", True), ("comment", True), ("close", True)],
)
def test_recovers_when_readback_is_unavailable_after_provider_success(remote, write_step, ack_lost):
    api, state, path, _ = remote

    def succeed_then_fail_reads(boundary, request):
        if boundary == "after":
            state.preflight = 503
            if ack_lost:
                raise httpx.ReadTimeout("write acknowledgement lost", request=request)

    state.hooks[write_step] = succeed_then_fail_reads
    result = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    step = _steps(result)[write_step]
    assert step["status"] == "failed_retryable"
    assert step["last_error_code"] == "remote_readback_unavailable"
    assert step["result"]["delivery"] == ("in_flight" if ack_lost else "acknowledged")
    writes = ["label", "comment", "close"]
    assert _actions(state) == writes[: writes.index(write_step) + 1]

    state.preflight = 200
    state.hooks.clear()
    resumed = _wait(api, _ok(_retry(api, path, result["id"]), 202))
    assert resumed["status"] == "completed"
    assert _steps(resumed)[write_step]["result"]["mutated"] is True
    assert _actions(state) == writes
    assert state.issue["state"] == "closed"
    assert len(state.comments) == 2


def test_recovery_preview_does_not_reopen_an_edited_issue(remote):
    api, state, path, _ = remote
    assert _wait(api, _ok(_approve_remote(api, _pending(api, path))))["status"] == "completed"
    endpoint = f"{path}/items/{NUMBER}/reopen"
    action = _ok(api.agent.post(endpoint))["action"]
    state.comments[0]["body"] = "An independent contributor edited this comment"
    stale = _approve_remote(api, action)
    assert (stale.status_code, stale.json()["detail"]) == (409, "recovery_source_changed")
    assert state.issue["state"] == "closed"
    assert _actions(state) == ["label", "comment", "close"]


def test_actor_change_invalidates_approval(remote):
    api, state, path, _ = remote
    action = _pending(api, path)
    state.account_id = 5678
    error = _approve_remote(api, action)
    assert (error.status_code, error.json()["detail"]) == (409, "plan_stale")
    assert not state.writes


def test_unapplied_remote_rejection_preserves_local_detach(remote):
    api, state, path, _ = remote

    def deny(boundary, _request):
        return httpx.Response(403) if boundary == "before" else None

    state.hooks["label"] = deny
    result = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert _steps(result)["label"]["status"] == "failed_permanent"
    assert state.issue["labels"] == []
    preview = _ok(api.agent.post(f"{path}/items/{NUMBER}/detach", params={"preview_only": True}))
    assert preview["items"][0]["preview"]["action"] == "dismiss"


def test_stale_source_reapproval_archives_new_revision_without_changing_continuity(remote):
    api, state, path, _ = remote
    action = _pending(api, path)
    state.issue["body"] += "\nOperator identified a missing prerequisite."
    state.issue["updated_at"] = "2025-02-01T08:00:00Z"
    stale = _wait(api, _ok(_approve_remote(api, action)))
    assert _steps(stale)["precheck"]["last_error_code"] == "remote_source_changed"
    assert _retry(api, path, stale["id"]).json()["detail"] == "not_retryable"
    assert not state.writes
    selection = SELECTION | {"refresh_source": {"reason": "Reviewed the revised prerequisite."}}
    preview = _ok(api.agent.post(f"{path}/preview", json=selection))
    [entry] = preview["items"]
    assert entry["supersedes"] == stale["id"]
    assert entry["refresh"]["snapshot_id"] != entry["baseline"]
    pending = _ok(api.agent.post(f"{path}/submit", json=selection))["action"]
    assert preview["approval_hash"] == pending["payload"]["approval_hash"]
    result = _wait(api, _ok(_approve_remote(api, pending)))
    assert result["status"] == "completed", result
    assert _retry(api, path, stale["id"]).json()["detail"] == "remote_approval_superseded"
    assert _actions(state) == ["label", "comment", "close"]
    with api.hub.store._conn() as conn:
        assert (
            conn.execute("SELECT snapshot_id FROM thread_source_links").fetchone()[0]
            == entry["baseline"]
        )
        assert conn.execute(
            "SELECT 1 FROM forge_issue_snapshots WHERE id=?",
            (entry["refresh"]["snapshot_id"],),
        ).fetchone()
    assert api.hub.store.get_thread(state.thread_id).status == "open"


def test_optional_backup_gate_requires_fresh_cli_archive(remote, monkeypatch, tmp_path):
    import os
    from argparse import Namespace

    from adhd_hub import cli
    from adhd_hub.backup import import_data_dir, is_encrypted_backup
    from adhd_hub.store import Store

    api, state, path, _ = remote
    api.hub.settings.backlog_require_backup_projects = ["demo"]
    missing = api.agent.post(f"{path}/preview", json=SELECTION)
    assert (missing.status_code, missing.json()["detail"]) == (409, "backlog_backup_required")
    output = tmp_path / "migration-backup.enc"
    monkeypatch.setattr(cli, "load_settings", lambda _config: api.hub.settings)
    assert cli.cmd_export(Namespace(config=None, passphrase=None, output=output)) == 0
    assert not is_encrypted_backup(output.read_bytes())
    plain = api.agent.post(f"{path}/preview", json=SELECTION)
    assert (plain.status_code, plain.json()["detail"]) == (409, "backlog_backup_required")
    assert not state.writes

    # An old receipt with matching metadata cannot attest to encryption.
    from adhd_hub.backlog.backup_evidence import _KEY, _signature
    from adhd_hub.backlog.journal import stamp

    receipt = {"path": str(output), "signature": _signature(output.stat()), "cutoff": stamp()}
    with api.hub.store._conn() as conn:
        conn.execute("INSERT INTO meta (key,value) VALUES (?,?)", (_KEY, json.dumps(receipt)))
    legacy = api.agent.post(f"{path}/preview", json=SELECTION)
    assert (legacy.status_code, legacy.json()["detail"]) == (409, "backlog_backup_required")

    passphrase = "disposable archive passphrase"
    args = Namespace(config=None, passphrase=passphrase, output=tmp_path / "fresh.enc")
    assert cli.cmd_export(args) == 0
    output = args.output
    assert is_encrypted_backup(output.read_bytes())
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0
    restored = tmp_path / "backup-restore"
    import_data_dir(restored, output.read_bytes(), passphrase=passphrase)
    with Store(restored / "hub.sqlite3")._conn() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute(
            "SELECT 1 FROM activity_events WHERE event_type='backlog.item_verified'",
        ).fetchone()
        assert conn.execute("SELECT 1 FROM thread_source_links").fetchone()
    action = _pending(api, path)
    assert action["payload"]["manifest"]["require_backup"] is True
    original = output.stat()
    with output.open("r+b") as stream:
        first = stream.read(1)
        stream.seek(0)
        stream.write(bytes([first[0] ^ 0xFF]))
    os.utime(output, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert _approve_remote(api, action).json()["detail"] == "backlog_backup_required"
    assert not state.writes

    output.unlink()
    assert _approve_remote(api, action).json()["detail"] == "backlog_backup_required"
    assert not state.writes

    output.write_bytes(b"invalid backup archive")
    assert _approve_remote(api, action).json()["detail"] == "backlog_backup_required"
    assert not state.writes

    assert cli.cmd_export(args) == 0
    assert _wait(api, _ok(_approve_remote(api, action)))["status"] == "completed"


def test_backup_before_local_verification_blocks_remote_preview(sandbox, monkeypatch, tmp_path):
    from argparse import Namespace

    from adhd_hub import cli

    api, _, _ = sandbox
    api.hub.settings.backlog_require_backup_projects = ["demo"]
    monkeypatch.setattr(cli, "load_settings", lambda _config: api.hub.settings)
    args = Namespace(config=None, passphrase="disposable archive passphrase", output=tmp_path / "old.enc")
    assert cli.cmd_export(args) == 0

    api, state, path, _ = _prepare_remote(sandbox, monkeypatch)
    stale = api.agent.post(f"{path}/preview", json=SELECTION)
    assert (stale.status_code, stale.json()["detail"]) == (409, "backlog_backup_required")
    assert not state.writes


def test_recovery_accepts_provider_milestone_counter_changes(remote):
    api, state, path, _ = remote
    state.issue["milestone"] = {
        "id": 901,
        "title": "Testing",
        "open_issues": 7,
        "closed_issues": 4,
        "updated_at": "2025-02-01T08:30:00Z",
    }

    def counters(boundary, _request):
        if boundary == "after":
            state.issue["milestone"].update(
                open_issues=6,
                closed_issues=5,
                updated_at="2025-02-01T09:00:00Z",
            )

    state.hooks["close"] = counters
    selection = SELECTION | {"refresh_source": {"reason": "Reviewed milestone membership."}}
    pending = _ok(api.agent.post(f"{path}/submit", json=selection))["action"]
    assert _wait(api, _ok(_approve_remote(api, pending)))["status"] == "completed"


def test_concurrent_remote_approvals_create_one_effect_sequence(remote):
    api, state, path, _ = remote
    action = _pending(api, path)
    barrier = Barrier(2)

    def approve(_index):
        barrier.wait(timeout=5)
        return _ok(_approve_remote(api, action))

    with ThreadPoolExecutor(max_workers=2) as workers:
        receipts = list(workers.map(approve, range(2)))
    first, second = sorted(receipts, key=lambda receipt: "job_id" not in receipt)
    assert second["already_resolved"]
    assert second["operation_id"] == first["operation_id"]
    assert _wait(api, first)["status"] == "completed"
    assert _actions(state) == ["label", "comment", "close"]


def test_refreshed_snapshot_requires_export_after_commit(remote, monkeypatch, tmp_path):
    from argparse import Namespace

    from adhd_hub import cli

    api, state, path, _ = remote
    api.hub.settings.backlog_require_backup_projects = ["demo"]
    monkeypatch.setattr(cli, "load_settings", lambda _config: api.hub.settings)
    args = Namespace(config=None, passphrase="disposable archive passphrase", output=tmp_path / "archive.enc")
    assert cli.cmd_export(args) == 0
    state.issue["body"] += "\nNew source revision"
    selection = SELECTION | {"refresh_source": {"reason": "Reviewed the new revision."}}
    pending = _ok(api.agent.post(f"{path}/submit", json=selection))["action"]
    result = _wait(api, _ok(_approve_remote(api, pending)))
    assert _steps(result)["precheck"]["status"] == "succeeded"
    assert _steps(result)["label"]["last_error_code"] == "backlog_backup_required"
    assert not state.writes
    assert cli.cmd_export(args) == 0
    assert _wait(api, _ok(_retry(api, path, result["id"]), 202))["status"] == "completed"
    assert _actions(state) == ["label", "comment", "close"]


@pytest.mark.parametrize("pin_source", ["issue", "timeline"])
def test_gitea_pin_is_visible_in_refreshed_approval(remote, pin_source):
    api, state, path, _ = remote
    if pin_source == "issue":
        state.issue["pin_order"] = 1
    else:
        state.timeline.append({"id": 777, "type": "pin"})
    selection = SELECTION | {"refresh_source": {"reason": "Reviewed pin status."}}
    preview = _ok(api.agent.post(f"{path}/preview", json=selection))
    assert "pinned" in preview["items"][0]["refresh"]["protection_flags"]
    assert not state.writes


@pytest.mark.parametrize("limit", ["comments", "timeline"])
def test_remote_preview_keeps_capacity_for_operations_and_recovery(remote, monkeypatch, limit):
    from adhd_hub.backlog import snapshots

    api, state, path, _ = remote
    monkeypatch.setattr(snapshots, "_MAX_COMMENTS" if limit == "comments" else "_MAX_TIMELINE", 2)
    response = api.agent.post(f"{path}/preview", json=SELECTION)
    assert (response.status_code, response.json()["detail"]) == (409, "remote_snapshot_capacity")
    assert not state.writes


def test_database_restore_excludes_in_flight_writes_and_preserves_reconciliation(remote):
    from adhd_hub.backup import export_data_dir

    api, state, path, start = remote
    requested, release = Event(), Event()

    def hold_close(boundary, _request):
        if boundary == "before":
            requested.set()
            assert release.wait(8)

    state.hooks["close"] = hold_close
    receipt = _ok(_approve_remote(api, _pending(api, path)))
    try:
        assert requested.wait(8)
        archive = export_data_dir(api.hub.settings.data_dir, consistent_database=True)
        busy = api.agent.post("/api/admin/import", files={"file": ("backup.zip", archive)})
        assert (busy.status_code, busy.json()["detail"]) == (409, "backlog_storage_busy")
    finally:
        release.set()
    assert _wait(api, receipt)["status"] == "completed"
    _ok(api.agent.post("/api/admin/import", files={"file": ("backup.zip", archive)}))
    op_id = receipt["operation_id"]
    restored = _ok(api.agent.get(f"/api/backlog/operations/{op_id}"))
    assert restored["status"] == "interrupted"
    assert _steps(restored)["close"]["result"]["delivery"] == "in_flight"
    assert state.issue["state"] == "closed"

    restarted = start()
    resumed = _ok(
        restarted.browser.post(f"/api/backlog/operations/{op_id}/resume", headers=OPERATOR),
        202,
    )
    assert _wait(restarted, resumed)["status"] == "completed"
    assert _actions(state) == ["label", "comment", "close"]


def _start_recovery(api, path):
    assert _wait(api, _ok(_approve_remote(api, _pending(api, path))))["status"] == "completed"
    return _ok(api.agent.post(f"{path}/items/{NUMBER}/reopen"))["action"]


def _detach_after_recovery(api, path):
    detach = f"{path}/items/{NUMBER}/detach"
    preview = _ok(api.agent.post(detach, params={"preview_only": True}))
    assert preview["items"][0]["preview"]["action"] == "dismiss"
    action = _ok(api.agent.post(detach))["action"]
    detached = _wait(api, _ok(_approve(api, action)))
    assert detached["status"] == "completed"
    assert _ok(_approve(api, action))["operation_id"] == detached["id"]
    return detach


def test_verified_reopen_allows_local_detach_and_inbox_resume(remote, monkeypatch):
    from adhd_hub.forge.config import ForgeConfig

    api, state, path, _ = remote
    action = _start_recovery(api, path)
    recovery = _wait(api, _ok(_approve_remote(api, action)))
    assert recovery["status"] == "completed"
    assert _ok(_approve_remote(api, action))["operation_id"] == recovery["id"]

    cfg = ForgeConfig(
        provider=state.provider,
        base_url="https://git.test/api/v1" if state.provider == "gitea" else "https://api.github.com",
        token="fixture-read-token", owner="demo", repo="board", board_enabled=True,
        board_inbox_enabled=True, board_inbox_authors=["agent"],
    )
    project_config = api.hub._forge.forge_config
    monkeypatch.setattr(
        api.hub._forge, "forge_config", lambda slug=None: project_config(slug) if slug else cfg
    )
    board = SimpleNamespace(list_inbox_issues=lambda **_: [state.issue])
    monkeypatch.setattr(api.hub._forge, "_board", lambda _: board)
    assert api.hub.import_forge_inbox(close_imported=False)["skipped_issues"][0]["reason"] == (
        "already_associated"
    )

    detach = _detach_after_recovery(api, path)
    assert api.agent.post(detach, params={"preview_only": True}).status_code == 409
    assert api.hub.store.get_thread(state.thread_id).status == "dismissed"
    first = api.hub.import_forge_inbox(close_imported=False)
    [imported] = first["imported"]
    assert imported["thread_id"] != state.thread_id
    assert api.hub.import_forge_inbox(close_imported=False)["imported"] == []
    with api.hub.store._conn() as conn:
        assert conn.execute(
            "SELECT count(*) FROM threads WHERE external_issue_number=?", (NUMBER,)
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT count(*) FROM backlog_operations WHERE phase IN ('remote','reopen')"
        ).fetchone()[0] == 2


@pytest.mark.parametrize("step", ["reopen", "unlabel"])
def test_incomplete_recovery_blocks_detach(remote, step):
    api, state, path, _ = remote
    action = _start_recovery(api, path)
    state.hooks[step] = lambda boundary, _: httpx.Response(403) if boundary == "before" else None
    operation = _wait(api, _ok(_approve_remote(api, action)))
    assert operation["status"] == "completed_with_failures"
    assert state.issue["state"] == ("closed" if step == "reopen" else "open")
    reply = api.agent.post(f"{path}/items/{NUMBER}/detach", params={"preview_only": True})
    assert (reply.status_code, reply.json()["detail"]) == (409, "remote_recovery_required")


def test_lost_reopen_ack_blocks_detach_until_verified(remote):
    api, state, path, _ = remote
    action = _start_recovery(api, path)

    def lose_response(boundary, request):
        if boundary == "after":
            state.preflight = 503
            raise httpx.ReadTimeout("fixture response lost", request=request)

    state.hooks["reopen"] = lose_response
    operation = _wait(api, _ok(_approve_remote(api, action)))
    assert _steps(operation)["reopen"]["result"]["delivery"] == "in_flight"
    reply = api.agent.post(f"{path}/items/{NUMBER}/detach", params={"preview_only": True})
    assert (reply.status_code, reply.json()["detail"]) == (409, "remote_recovery_required")
    state.preflight = 200
    state.hooks.clear()
    assert _wait(api, _ok(_retry(api, path, operation["id"]), 202))["status"] == "completed"
    _detach_after_recovery(api, path)
    assert _actions(state).count("reopen") == 1


def test_restart_after_reopen_dispatch_preserves_detach_gate(remote, monkeypatch):
    api, state, path, start = remote
    action = _start_recovery(api, path)
    runner = api.hub.backlog.migration

    class WorkerExited(BaseException):
        pass

    dispatch = runner.remote._dispatch

    def exit_after_dispatch(forge, step, entry):
        dispatch(forge, step, entry)
        if step == "reopen":
            raise WorkerExited

    with monkeypatch.context() as injected:
        injected.setattr(runner, "_enqueue", lambda _: {})
        op_id = _ok(_approve_remote(api, action))["operation_id"]
        injected.setattr(runner.remote, "_dispatch", exit_after_dispatch)
        with pytest.raises(WorkerExited):
            runner.run(op_id)
    with api.hub.store._conn() as conn:
        conn.execute("UPDATE backlog_operations SET lease_expires_at=0 WHERE id=?", (op_id,))
    api.hub._forge_jobs.shutdown(wait=True)
    restarted = start()
    assert state.issue["state"] == "open"
    blocked = restarted.agent.post(f"{path}/items/{NUMBER}/detach", params={"preview_only": True})
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "remote_recovery_required")
    receipt = _ok(
        restarted.browser.post(f"/api/backlog/operations/{op_id}/resume", headers=OPERATOR), 202
    )
    assert _wait(restarted, receipt)["status"] == "completed"
    _detach_after_recovery(restarted, path)
    assert _actions(state).count("reopen") == 1


@pytest.mark.parametrize("change", ["local_note", "remote_comment", "remote_closed"])
def test_changes_after_verified_reopen_block_detach(remote, change):
    api, state, path, _ = remote
    assert _wait(api, _ok(_approve_remote(api, _start_recovery(api, path))))["status"] == "completed"
    endpoint = f"{path}/items/{NUMBER}/detach"
    action = _ok(api.agent.post(endpoint))["action"]
    if change == "local_note":
        api.hub.store.add_progress_note("demo", "Newer progress", thread_id=state.thread_id)
        expected = "detach_destination_changed"
    else:
        if change == "remote_comment":
            # The issue count and timestamp can stay the same on an independent edit.
            state.comments[0]["body"] = "Contributor revised their comment"
        else:
            state.issue["state"] = "closed"
        expected = "recovery_source_changed"
    result = _approve(api, action)
    assert (result.status_code, result.json()["detail"]) == (409, expected)
    assert api.hub.store.get_thread(state.thread_id).status == "open"


def test_worker_rechecks_remote_recovery_after_detach_approval(remote, monkeypatch):
    api, state, path, _ = remote
    assert _wait(api, _ok(_approve_remote(api, _start_recovery(api, path))))["status"] == "completed"
    action = _ok(api.agent.post(f"{path}/items/{NUMBER}/detach"))["action"]
    runner = api.hub.backlog.migration
    monkeypatch.setattr(runner, "_enqueue", lambda _: {})
    op_id = _ok(_approve(api, action))["operation_id"]
    state.comments[0]["body"] = "External update after approval"
    runner.run(op_id)
    operation = _ok(api.agent.get(f"/api/backlog/operations/{op_id}"))
    assert _steps(operation)["detach"]["last_error_code"] == "recovery_source_changed"
    assert api.hub.store.get_thread(state.thread_id).status == "open"


def test_concurrent_recovery_approvals_reverse_effects_once(remote):
    api, state, path, _ = remote
    action = _start_recovery(api, path)
    barrier = Barrier(2)
    entered, release = Event(), Event()

    def hold_reopen(boundary, _):
        if boundary == "before":
            entered.set()
            assert release.wait(5)

    state.hooks["reopen"] = hold_reopen

    def approve(_):
        barrier.wait(timeout=5)
        return _ok(_approve_remote(api, action))

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = sorted(workers.map(approve, range(2)), key=lambda row: "job_id" not in row)
        assert entered.wait(5)
        assert second["already_resolved"] and second["operation_id"] == first["operation_id"]
        blocked = api.agent.post(f"{path}/items/{NUMBER}/detach", params={"preview_only": True})
        assert (blocked.status_code, blocked.json()["detail"]) == (409, "remote_recovery_required")
    finally:
        release.set()
    assert _wait(api, first)["status"] == "completed"
    _detach_after_recovery(api, path)
    assert _actions(state).count("reopen") == 1


def test_verified_recovery_is_bound_to_its_migration_cycle(remote):
    api, state, path, _ = remote
    state.account = "agent"
    assert _wait(api, _ok(_approve_remote(api, _start_recovery(api, path))))["status"] == "completed"
    _detach_after_recovery(api, path)

    newer, _ = _draft(api)
    local = _wait(api, _ok(_approve(api, _submit(api, newer))))
    assert local["status"] == "completed", _steps(local)
    second_thread = _steps(local)["verify"]["result"]["thread_id"]
    assert second_thread != state.thread_id
    assert api.hub.store.get_thread(state.thread_id).status == "dismissed"
    action = _start_recovery(api, newer)
    blocked = api.agent.post(f"{newer}/items/{NUMBER}/detach", params={"preview_only": True})
    assert (blocked.status_code, blocked.json()["detail"]) == (409, "remote_recovery_required")
    assert _wait(api, _ok(_approve_remote(api, action)))["status"] == "completed"
    _detach_after_recovery(api, newer)
    assert _actions(state).count("close") == _actions(state).count("reopen") == 2


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize("delivery", ["acknowledged", "lost_ack", "late_event"])
@pytest.mark.parametrize("initial_status", [GITHUB_BACKLOG, GITHUB_TODO, GITHUB_IN_PROGRESS])
def test_github_recorded_status_transition_allows_close_reopen_and_detach(
    sandbox, monkeypatch, delivery, initial_status,
):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=initial_status)

    withheld = []

    def close(boundary, req):
        if boundary == "after":
            if delivery == "late_event":
                withheld.append(state.timeline.pop())
            if delivery != "acknowledged":
                raise httpx.ReadTimeout("fixture acknowledgement lost", request=req)

    def reopen(boundary, req):
        if boundary == "after" and delivery == "lost_ack":
            raise httpx.ReadTimeout("fixture reopen acknowledgement lost", request=req)

    state.hooks |= {"close": close, "reopen": reopen}
    preview = _ok(api.agent.post(f"{path}/preview", json=SELECTION))
    pending = _pending(api, path)
    assert preview["approval_hash"] == pending["payload"]["approval_hash"]
    assert preview["github_status_notice"] == GITHUB_CLOSE_NOTICE
    closed = _wait(api, _ok(_approve_remote(api, pending)))
    if delivery == "late_event":
        assert _steps(closed)["close"]["last_error_code"] == "remote_outcome_unresolved"
        state.timeline.extend(withheld)
        closed = _wait(api, _ok(_retry(api, path, closed["id"]), 202))
    assert closed["status"] == "completed", _steps(closed)["close"]
    before = _steps(closed)["close"]["result"]["intent"]["before"]
    source = _ok(api.agent.get(f"/api/backlog/snapshots/{before}"))
    assert source["raw"]["status"] == initial_status
    endpoint = f"{path}/items/{NUMBER}/reopen"
    preview = _ok(api.agent.post(endpoint, params={"preview_only": True}))
    assert preview["github_status_notice"] == GITHUB_REOPEN_NOTICE
    action = _ok(api.agent.post(endpoint))["action"]
    assert action["payload"]["approval_hash"] == preview["approval_hash"]
    recovery = _wait(api, _ok(_approve_remote(api, action)))
    assert recovery["status"] == "completed"
    assert _steps(recovery)["reopen"]["result"]["github_status_notice"] == GITHUB_REOPEN_NOTICE
    assert GITHUB_REOPEN_NOTICE in state.comments[-1]["body"]
    _detach_after_recovery(api, path)
    assert state.issue["status"] == GITHUB_BACKLOG
    assert _actions(state) == ["label", "comment", "close", "reopen", "unlabel", "undo_comment"]


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize("legacy_journal", [False, True])
def test_retry_resolves_late_evidence_without_continuing_approved_writes(
    sandbox, monkeypatch, legacy_journal,
):
    api, state, path, start = _prepare_remote(sandbox, monkeypatch)
    withheld = []

    def lose_label_response(boundary, req):
        if boundary == "after":
            withheld.append(state.timeline.pop())
            raise httpx.ReadTimeout("fixture acknowledgement lost", request=req)

    state.hooks["label"] = lose_label_response
    first = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert _steps(first)["label"]["last_error_code"] == "remote_outcome_unresolved"
    assert _actions(state) == ["label"]
    if legacy_journal:
        with api.hub.store._conn() as conn:
            conn.execute("ALTER TABLE backlog_operations DROP COLUMN readback_only")
            conn.execute(
                "UPDATE backlog_operation_steps SET result=json_remove(result, '$.observation') "
                "WHERE operation_id=? AND step='label'",
                (first["id"],),
            )
        api.hub._forge_jobs.shutdown(wait=True)
        api = start()
    state.timeline.extend(withheld)

    reconciled = _wait(api, _ok(_retry(api, path, first["id"]), 202))
    assert _actions(state) == ["label"]
    assert reconciled["status"] == "completed_with_failures"
    assert reconciled["approval_hash"] == first["approval_hash"]
    verified = _steps(reconciled)["label"]["result"]
    assert verified["mutated"] is True
    assert verified["intent"]["delivery"] == "in_flight"
    assert verified["observation"]["outcome"] == "verified_applied"
    assert _retry(api, path, first["id"]).status_code == 409


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize(
    ("delta", "outcome"),
    [
        ({"status": None}, "ambiguous"),
        ({"status": []}, "ambiguous"),
        ({"status": {"category": "not_planned", "id": "6", "name": "Not planned"}}, "ambiguous"),
        ({"status": {"category": "not_planned", "id": 7, "name": "Not planned"}}, "ambiguous"),
        ({"status": {"category": "completed", "id": 5, "name": "Done"}}, "ambiguous"),
        ({"title": "Externally edited title"}, "externally_modified"),
        ({"body": "Externally edited body"}, "externally_modified"),
        ({"state_reason": "completed"}, "ambiguous"),
    ],
)
def test_github_status_validation_preserves_strict_source_checks(sandbox, monkeypatch, delta, outcome):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=GITHUB_BACKLOG)
    def change(boundary, _):
        if boundary == "after":
            state.issue.update(status=GITHUB_NOT_PLANNED)
            state.issue.update(delta)

    state.hooks["close"] = change
    operation = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    result = _steps(operation)["close"]["result"]
    assert _steps(operation)["close"]["last_error_code"] == "remote_outcome_unresolved"
    assert result["observation"]["outcome"] == outcome
    assert state.issue["state"] == "closed"
    assert _actions(state) == ["label", "comment", "close"]


@pytest.mark.parametrize("write_step", ["label", "comment", "close"])
def test_unexpected_status_change_is_never_ignored(remote, write_step):
    api, state, path, _ = remote

    def add_status(boundary, _):
        if boundary == "after":
            state.issue["status"] = GITHUB_IN_REVIEW

    state.hooks[write_step] = add_status
    operation = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert _steps(operation)[write_step]["last_error_code"] == "remote_outcome_unresolved"
    expected = (
        "ambiguous" if state.provider == "github" and write_step == "close" else "externally_modified"
    )
    assert _steps(operation)[write_step]["result"]["observation"]["outcome"] == expected


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
def test_evidence_only_retry_is_operator_gated_serialized_and_restart_safe(sandbox, monkeypatch):
    api, state, path, start = _prepare_remote(sandbox, monkeypatch)
    runner = api.hub.backlog.migration
    withheld = []

    def lose_response(boundary, request):
        if boundary == "after":
            withheld.append(state.timeline.pop())
            raise httpx.ReadTimeout("fixture acknowledgement lost", request=request)

    state.hooks["label"] = lose_response
    first = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    op_id = first["id"]
    original = _steps(first)["label"]["result"]
    assert original["observation"]["outcome"] == "ambiguous"
    retry_path = f"{path}/items/{NUMBER}/retry"
    denied = api.agent.post(retry_path, params={"operation_id": op_id})
    assert denied.status_code == 403
    state.timeline.extend(withheld)

    class WorkerExited(BaseException):
        pass

    with monkeypatch.context() as injected:
        injected.setattr(runner, "_enqueue", lambda _: {})
        barrier = Barrier(2)

        def request_recovery(_):
            barrier.wait(timeout=5)
            return _retry(api, path, op_id).status_code

        with ThreadPoolExecutor(max_workers=2) as workers:
            assert sorted(workers.map(request_recovery, range(2))) == [202, 409]

        set_step = runner.journal.set_step

        def crash_before_commit(conn, op_id, number, step, status, **kwargs):
            if step == "label" and status == "succeeded":
                raise WorkerExited
            return set_step(conn, op_id, number, step, status, **kwargs)

        injected.setattr(runner.journal, "set_step", crash_before_commit)
        with pytest.raises(WorkerExited):
            runner.run(op_id)

    with api.hub.store._conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE event_type='backlog.remote_outcome_observed'"
        ).fetchone()[0] == 1
        conn.execute("UPDATE backlog_operations SET lease_expires_at=0 WHERE id=?", (op_id,))
    api.hub._forge_jobs.shutdown(wait=True)
    restarted = start()
    receipt = _ok(restarted.browser.post(f"/api/backlog/operations/{op_id}/resume", headers=OPERATOR), 202)
    result = _wait(restarted, receipt)
    assert result["readback_only"] == 1
    assert _steps(result)["label"]["result"]["intent"]["before"] == original["before"]
    assert _steps(result)["comment"]["last_error_code"] == "remote_new_approval_required"
    assert _actions(state) == ["label"]
    with restarted.hub.store._conn() as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE event_type='backlog.remote_outcome_observed'"
        ).fetchone()[0] == 2
        assert conn.execute(
            "SELECT 1 FROM activity_events WHERE id=?", (original["observation"]["event_id"],)
        ).fetchone()

    # The verified partial effect can be undone, but only with a new approval.
    action = _ok(restarted.agent.post(f"{path}/items/{NUMBER}/reopen"))["action"]
    assert _actions(state) == ["label"]
    state.issue["title"] = "Edited after the recovery preview"
    assert _approve_remote(restarted, action).json()["detail"] == "recovery_source_changed"
    assert _actions(state) == ["label"]


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize("status", [
    GITHUB_IN_REVIEW,
    {"category": "completed", "id": 5, "name": "Done"},
    {"category": "duplicate", "id": 7, "name": "Duplicate"},
    {"category": "backlog", "id": 20, "name": "Backlog"},
    {"category": "started", "id": 4.0, "name": "In progress"},
    GITHUB_NOT_PLANNED,
    "Backlog",
    ["Backlog"],
])
def test_github_unsupported_status_blocks_preview_and_submit_after_local_apply(
    sandbox, monkeypatch, status,
):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=status)
    assert state.local_op_id
    for endpoint in ("preview", "submit"):
        result = api.agent.post(f"{path}/{endpoint}", json=SELECTION)
        assert (result.status_code, result.json().get("detail")) == (
            409, "github_issue_status_unsupported",
        )
    assert not state.writes


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize(("status", "error"), [
    (GITHUB_IN_REVIEW, "github_issue_status_unsupported"),
    (None, "github_issue_status_null"),
    (_MISSING_STATUS, "github_issue_status_missing"),
])
def test_github_live_unsupported_status_blocks_approval_and_queued_worker(
    sandbox, monkeypatch, status, error,
):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=GITHUB_BACKLOG)

    def drift():
        if status is _MISSING_STATUS:
            del state.issue["status"]
        else:
            state.issue["status"] = status

    action = _pending(api, path)
    drift()
    preview = api.agent.post(f"{path}/preview", json=SELECTION)
    assert preview.json().get("detail") == error
    assert _approve_remote(api, action).json().get("detail") == error
    state.issue["status"] = GITHUB_BACKLOG

    runner = api.hub.backlog.migration
    monkeypatch.setattr(runner, "_enqueue", lambda _: {})
    op_id = _ok(_approve_remote(api, action))["operation_id"]
    drift()
    runner.run(op_id)
    operation = _ok(api.agent.get(f"/api/backlog/operations/{op_id}"))
    assert _steps(operation)["precheck"]["last_error_code"] == error
    assert not state.writes


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
def test_identical_readbacks_append_attempt_and_outcome_bound_audit_events(sandbox, monkeypatch):
    from adhd_hub.backlog import reconciliation
    from adhd_hub.backlog.snapshots import load_snapshot

    api, state, path, _ = _prepare_remote(sandbox, monkeypatch)
    # Simulate upgrading a matcher that could not verify the already-captured provider evidence.
    matcher = reconciliation.matches_write
    monkeypatch.setattr(reconciliation, "matches_write", lambda *_, **__: False)
    first = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    op_id = first["id"]
    second = _wait(api, _ok(_retry(api, path, op_id), 202))
    monkeypatch.setattr(reconciliation, "matches_write", matcher)
    third = _wait(api, _ok(_retry(api, path, op_id), 202))
    steps = [_steps(operation)["label"] for operation in (first, second, third)]
    observations = [row["result"]["observation"] for row in steps]

    assert _actions(state) == ["label"]
    assert [row["attempts"] for row in steps] == [1, 2, 3]
    assert len({obs["snapshot_id"] for obs in observations}) == 1
    assert len({obs["event_id"] for obs in observations}) == 3
    assert [obs["outcome"] for obs in observations] == ["ambiguous", "ambiguous", "verified_applied"]
    intent = steps[-1]["result"]["intent"]
    assert intent == {key: steps[0]["result"][key] for key in ("before", "delivery")}

    runner = api.hub.backlog.migration
    op = runner.journal.read(op_id)
    with runner.journal.write() as conn:
        for obs in observations:
            row = conn.execute("SELECT metadata FROM activity_events WHERE id=?", (obs["event_id"],))
            assert json.loads(row.fetchone()["metadata"])["status"] == obs["outcome"]
        final = observations[-1]
        snapshot = load_snapshot(conn, final["snapshot_id"])
        replay = runner.remote._record_observation(
            conn, op, NUMBER, "label", snapshot, intent, "verified_applied",
        )
        assert replay == final
        assert conn.execute(
            "SELECT COUNT(*) FROM activity_events WHERE event_type='backlog.remote_outcome_observed'",
        ).fetchone()[0] == 3


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize(("status", "error"), [
    (None, "github_issue_status_null"),
    (_MISSING_STATUS, "github_issue_status_missing"),
])
def test_github_statusless_issues_allow_local_only_migration(sandbox, monkeypatch, status, error):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=status)
    assert state.local_op_id
    for endpoint in ("preview", "submit"):
        result = api.agent.post(f"{path}/{endpoint}", json=SELECTION)
        assert (result.status_code, result.json().get("detail")) == (409, error)
    assert not state.writes


@pytest.mark.parametrize("write_step", ["label", "comment"])
def test_unexpected_label_or_comment_is_reported_as_externally_modified(remote, write_step):
    api, state, path, _ = remote

    def add_outside_change(boundary, _):
        if boundary == "after" and write_step == "label":
            state.issue["labels"].append({"id": 72, "name": "outside"})
        if boundary == "after" and write_step == "comment":
            state.comments.append({"id": 999, "body": "Concurrent comment", "user": {"login": "other"}})
            state.issue["comments"] = len(state.comments)

    state.hooks[write_step] = add_outside_change
    operation = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    result = _steps(operation)[write_step]
    assert result["last_error_code"] == "remote_outcome_unresolved"
    assert result["result"]["observation"]["outcome"] == "externally_modified"
    assert "close" not in _actions(state)


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
def test_github_malformed_status_at_immediate_prewrite_check_sends_zero_writes(
    sandbox, monkeypatch,
):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=GITHUB_IN_PROGRESS)
    remote = api.hub.backlog.migration.remote
    write = remote._write

    def drift(*args, **kwargs):
        # Python considers 4.0 equal to 4 in a raw dict comparison.
        state.issue["status"] = GITHUB_IN_PROGRESS | {"id": 4.0}
        return write(*args, **kwargs)

    monkeypatch.setattr(remote, "_write", drift)
    operation = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert _steps(operation)["label"]["last_error_code"] == "github_issue_status_unsupported"
    assert not state.writes


@pytest.mark.parametrize("sandbox", ["gitea"], indirect=True)
def test_gitea_reconciliation_keeps_its_own_status_contract(sandbox, monkeypatch):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=GITHUB_TODO)
    operation = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert operation["status"] == "completed"
    assert state.issue["status"] == GITHUB_TODO


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize(("status", "error"), [
    (GITHUB_BACKLOG, "github_issue_status_unsupported"),
    ({"category": "completed", "id": 5, "name": "Done"}, "github_issue_status_unsupported"),
    ({"category": "duplicate", "id": 7, "name": "Duplicate"}, "github_issue_status_unsupported"),
    (None, "github_issue_status_null"),
    (_MISSING_STATUS, "github_issue_status_missing"),
])
def test_github_reopen_preview_blocks_unverified_closed_status(sandbox, monkeypatch, status, error):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch)
    assert _wait(api, _ok(_approve_remote(api, _pending(api, path))))["status"] == "completed"
    if status is _MISSING_STATUS:
        del state.issue["status"]
    else:
        state.issue["status"] = status
    recovery = f"{path}/items/{NUMBER}/reopen"
    result = api.agent.post(recovery, params={"preview_only": True})
    assert (result.status_code, result.json().get("detail")) == (409, error)
    assert _actions(state) == ["label", "comment", "close"]


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
@pytest.mark.parametrize("wrong_status", [GITHUB_TODO, None])
def test_github_reopen_does_not_verify_unobserved_result(sandbox, monkeypatch, wrong_status):
    api, state, path, _ = _prepare_remote(sandbox, monkeypatch, initial_status=GITHUB_TODO)
    action = _start_recovery(api, path)

    def reopen(boundary, _):
        if boundary == "after":
            state.issue["status"] = wrong_status

    state.hooks["reopen"] = reopen
    recovery = _wait(api, _ok(_approve_remote(api, action)))
    assert _steps(recovery)["reopen"]["last_error_code"] == "remote_outcome_unresolved"
    assert _actions(state) == ["label", "comment", "close", "reopen"]


@pytest.mark.parametrize("sandbox", ["github"], indirect=True)
def test_github_legacy_consent_cannot_dispatch_without_status_disclosure(sandbox, monkeypatch):
    from adhd_hub.backlog import reconciliation

    api, state, path, _ = _prepare_remote(sandbox, monkeypatch)
    runner = api.hub.backlog.migration
    monkeypatch.setattr(runner, "_enqueue", lambda _: {})
    with monkeypatch.context() as legacy:
        legacy.setattr(reconciliation, "_github_status_notice", lambda entry: None)
        queued = _ok(_approve_remote(api, _pending(api, path)))["operation_id"]

    runner.run(queued)
    operation = _ok(api.agent.get(f"/api/backlog/operations/{queued}"))
    assert _steps(operation)["precheck"]["last_error_code"] == "remote_new_approval_required"
    assert not state.writes
