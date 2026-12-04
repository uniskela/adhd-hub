from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from adhd_hub.app import create_app
from adhd_hub.auth import COOKIE_NAME
from adhd_hub.backlog import migration, service
from adhd_hub.config import Settings
from adhd_hub.forge.config import ForgeConfig, ForgeConnectionProfile, save_forge_config
from adhd_hub.models import ProjectUpsert

AUTH = "fixture-hub-agent-token"
OPERATOR_KEY = "fixture-backlog-operator-only-secret"
BOARD = "/api/backlog"
NUMBER = 7
ORIGINAL_BODY = "## Goal\nShip checkpoint\n\n## Next\n- Validate independently\n"


@pytest.fixture(params=["github", "gitea"])
def sandbox(request, tmp_path, monkeypatch):
    provider = request.param
    api_root = "https://api.github.com" if provider == "github" else "https://git.test/api/v1"
    api_url = httpx.URL(api_root)
    root = f"{api_url.path.rstrip('/')}/repos/demo/board"
    cfg = ForgeConfig(
        board_inbox_enabled=True,
        board_inbox_authors=["Agent"],
        connection_profiles=[
            ForgeConnectionProfile(
                id="project-target",
                provider=provider,
                base_url=api_root,
                token="fixture-read-token",
                owner="demo",
                repo="board",
            )
        ],
    )
    settings = Settings(
        data_dir=tmp_path,
        auth_token=AUTH,
        backlog_enabled=True,
        backlog_operator_key=OPERATOR_KEY,
    )
    save_forge_config(tmp_path, cfg)
    state = SimpleNamespace(
        provider=provider,
        calls=[],
        comment_requests=0,
        drift_at=None,
        issue={
            "id": 107,
            "number": NUMBER,
            "title": "[ADHD] Check deployment",
            "body": ORIGINAL_BODY,
            "user": {"login": "agent"},
            "author_association": "MEMBER",
            "state": "open",
            "created_at": "2025-01-26T07:00:00Z",
            "updated_at": "2025-01-27T07:00:00Z",
            "comments": 1,
            "labels": [],
        },
    )

    def transport(req):
        state.calls.append((req.method, req.url.host, req.url.path))
        assert req.method == "GET"
        assert req.url.host == api_url.host
        assert req.headers["Authorization"] == "Bearer fixture-read-token"
        endpoint = req.url.path
        if endpoint == root:
            payload = {"full_name": "demo/board", "private": False, "id": 123}
        elif endpoint == f"{root}/issues":
            payload = [state.issue]
        elif endpoint == f"{root}/issues/{NUMBER}":
            payload = state.issue
        elif endpoint == f"{root}/issues/{NUMBER}/comments":
            state.comment_requests += 1
            edited = state.drift_at is not None and state.comment_requests >= state.drift_at
            payload = [
                {
                    "id": 501,
                    "user": {"login": "agent"},
                    "author_association": "MEMBER",
                    "body": "Edited after snapshot" if edited else "Original checkpoint comment",
                    "created_at": "2025-01-26T08:00:00Z",
                    "updated_at": "2025-01-27T08:00:00Z",
                }
            ]
        elif endpoint == f"{root}/issues/{NUMBER}/timeline":
            payload = [{"id": 701, "event": "commented"}]
        else:
            raise AssertionError(f"unexpected mock forge endpoint: {endpoint}")
        return httpx.Response(200, json=payload)

    def forge_client(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(transport), **kwargs)

    monkeypatch.setattr(service, "httpx", SimpleNamespace(Client=forge_client))
    monkeypatch.setattr(migration, "httpx", SimpleNamespace(Client=forge_client))
    apps = []

    def start():
        app = create_app(settings)
        hub = app.state.service
        agent = TestClient(app, headers={"Authorization": f"Bearer {AUTH}"})
        browser = TestClient(app, headers={"x-hub-request": "1"})
        browser.cookies.set(COOKIE_NAME, app.state.sessions.create())
        apps.append((agent, browser, hub))
        return SimpleNamespace(agent=agent, browser=browser, hub=hub)

    api = start()
    api.hub.store.upsert_project(
        ProjectUpsert(slug="demo", title="Demo", forge_connection_profile_id="project-target")
    )
    yield api, state, start
    for agent, browser, hub in reversed(apps):
        hub._forge_jobs.shutdown(wait=True)
        browser.close()
        agent.close()


def _ok(response, expected=200):
    assert response.status_code == expected, response.text
    return response.json()


def _scan(api):
    scan = _ok(api.agent.post(f"{BOARD}/scans", json={"project_slug": "demo"}), 202)
    assert api.hub.wait_forge_job(scan["job_id"], timeout=5)["status"] == "done"
    assert _ok(api.agent.get(f"{BOARD}/scans/{scan['scan_id']}"))["status"] == "completed"
    return scan["scan_id"]


def _draft(api):
    plan = _ok(api.agent.post(f"{BOARD}/plans", json={"scan_id": _scan(api)}), 201)
    plan = _ok(
        api.agent.patch(
            f"{BOARD}/plans/{plan['plan_id']}",
            json={
                "expected_version": plan["version"],
                "items": [
                    {
                        "issue_number": NUMBER,
                        "disposition": "migrate",
                        "proposed_fields": {
                            "title": "Operator-approved title",
                            "goal": "Ship checkpoint",
                            "next_steps": ["Validate independently"],
                        },
                    }
                ],
            },
        )
    )
    return f"{BOARD}/plans/{plan['plan_id']}", plan


def _submit(api, path):
    return _ok(api.agent.post(f"{path}/submit", json={"phase": "local"}))["action"]


def _approval(action):
    return {
        "confirm_backlog_plan": True,
        "approval_hash": action["payload"]["approval_hash"],
    }


def _approval_url(action):
    return f"/api/pending-actions/{action['id']}/approve"


def _approve(api, action):
    return api.browser.post(
        _approval_url(action),
        json=_approval(action),
        headers={"x-hub-backlog-approval": OPERATOR_KEY},
    )


def _status(api, op_id):
    return _ok(api.agent.get(f"{BOARD}/operations/{op_id}"))


def _steps(operation):
    return {step["step"]: step for step in operation["steps"]}


def _wait(api, receipt):
    assert api.hub.wait_forge_job(receipt["job_id"], timeout=5)["status"] == "done"
    return _status(api, receipt["operation_id"])


def _counts(api):
    tables = (
        "threads",
        "progress_notes",
        "activity_events",
        "pending_actions",
        "forge_issue_snapshots",
        "thread_source_links",
        "backlog_operations",
    )
    with api.hub.store._conn() as conn:
        return {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] for table in tables
        }


def test_preview_approval_persist_verify_and_completion(sandbox):
    api, state, _ = sandbox
    path, _ = _draft(api)
    baseline, reads = _counts(api), len(state.calls)
    preview = _ok(api.agent.post(f"{path}/preview", json={"phase": "local"}))
    assert preview == _ok(api.agent.post(f"{path}/preview", json={"phase": "local"}))
    assert _counts(api) == baseline
    assert len(state.calls) == reads
    [entry] = preview["items"]
    action = _submit(api, path)
    assert action["payload"]["approval_hash"] == preview["approval_hash"]

    approval = _approval(action)
    approve_url = _approval_url(action)
    headers = {"x-hub-backlog-approval": OPERATOR_KEY}
    agent = api.agent.post(approve_url, json=approval, headers=headers)
    assert (agent.status_code, agent.json()["detail"]) == (403, "interactive_session_required")
    browser = api.browser.post(approve_url, json=approval)
    assert (browser.status_code, browser.json()["detail"]) == (
        403,
        "operator_confirmation_required",
    )
    csrf = api.browser.post(approve_url, json=approval, headers=headers | {"x-hub-request": "0"})
    assert csrf.status_code == 403
    confirmation = api.browser.post(
        approve_url, json={"approval_hash": preview["approval_hash"]}, headers=headers
    )
    assert (confirmation.status_code, confirmation.json()["detail"]) == (
        409,
        "backlog_confirmation_required",
    )
    assert _counts(api)["backlog_operations"] == 0

    operation = _wait(api, _ok(_approve(api, action)))
    assert operation["status"] == "completed"
    steps = _steps(operation)
    assert {name: row["status"] for name, row in steps.items()} == {
        "snapshot": "succeeded",
        "persist": "succeeded",
        "verify": "succeeded",
    }
    assert _ok(api.agent.get(path))["state"] == "local_applied"
    thread = api.hub.store.get_thread(entry["thread_id"])
    assert (thread.status, thread.summary, thread.work_source) == (
        "open",
        "Operator-approved title",
        "local",
    )
    assert thread.external_issue_number is None
    assert thread.next_steps == ["Validate independently"]
    snapshot_id = steps["snapshot"]["result"]["snapshot_id"]
    snap = _ok(api.agent.get(f"{BOARD}/snapshots/{snapshot_id}?include_comments=true"))
    assert snap["raw"]["body"] == ORIGINAL_BODY
    assert snap["complete"] is True
    assert snap["comments"][0]["body"] == "Original checkpoint comment"

    done = _ok(api.agent.post("/api/threads/mark-done", json={"id": thread.id}))
    assert done["status"] == "done"
    assert _ok(api.agent.get(path))["state"] == "local_applied"
    assert state.issue["state"] == "open"
    assert all(method == "GET" for method, _, _ in state.calls)


def test_stale_plan_and_scan_cannot_authorize_local_apply(sandbox):
    api, state, _ = sandbox
    path, plan = _draft(api)
    action = _submit(api, path)
    _ok(
        api.agent.patch(
            path,
            json={
                "expected_version": plan["version"],
                "items": [{"issue_number": NUMBER, "proposed_fields": {"title": "Changed"}}],
            },
        )
    )
    stale = _approve(api, action)
    assert (stale.status_code, stale.json()["detail"]) == (409, "plan_stale")
    newer = _submit(api, path)
    state.issue["body"] += "\nSource changed since original scan.\n"
    _scan(api)
    stale_snapshot = _approve(api, newer)
    assert (stale_snapshot.status_code, stale_snapshot.json()["detail"]) == (409, "stale_snapshot")
    assert _counts(api)["backlog_operations"] == _counts(api)["threads"] == 0


def test_changed_comment_after_snapshot_prevents_local_persist(sandbox):
    api, state, _ = sandbox
    path, _ = _draft(api)
    action = _submit(api, path)
    # Leave the issue body, timestamps, and comment count unchanged between reads.
    state.drift_at = state.comment_requests + 2
    operation = _wait(api, _ok(_approve(api, action)))
    assert operation["status"] == "completed_with_failures"
    steps = _steps(operation)
    assert steps["snapshot"]["status"] == "succeeded"
    assert steps["persist"]["status"] == "needs_review"
    assert steps["persist"]["last_error_code"] == "source_changed"
    assert steps["verify"]["status"] == "pending"
    counts = _counts(api)
    assert counts["forge_issue_snapshots"] == 1
    assert counts["threads"] == counts["thread_source_links"] == 0


def test_duplicate_submission_and_concurrent_approval_share_one_operation(sandbox):
    api, _, _ = sandbox
    path, _ = _draft(api)
    action = _submit(api, path)
    assert _submit(api, path) == action
    start = Barrier(2)

    def post(_index):
        start.wait(timeout=5)
        return _ok(_approve(api, action))

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(post, range(2)))
    first, repeat = sorted(results, key=lambda receipt: "job_id" not in receipt)
    assert repeat["already_resolved"] is True
    assert repeat["operation_id"] == first["operation_id"]
    assert _wait(api, first)["status"] == "completed"
    counts = _counts(api)
    assert counts["backlog_operations"] == counts["thread_source_links"] == counts["threads"] == 1


def test_restart_resumes_from_durable_persist_boundary(sandbox, monkeypatch):
    api, state, start = sandbox
    path, _ = _draft(api)
    action = _submit(api, path)
    runner = api.hub.backlog.migration

    class WorkerExited(BaseException):
        pass

    execute = runner._execute_step

    def stop_before_verification(*args):
        if args[-2] == "verify":
            raise WorkerExited
        return execute(*args)

    # Simulate process exit without running the worker's cleanup logic.
    with monkeypatch.context() as injected:
        injected.setattr(runner, "_enqueue", lambda op_id: {})
        receipt = _ok(_approve(api, action))
        op_id = receipt["operation_id"]
        injected.setattr(runner, "_execute_step", stop_before_verification)
        with pytest.raises(WorkerExited):
            runner.run(op_id)
    running = _status(api, op_id)
    assert running["status"] == "running"
    persisted = _steps(running)["persist"]
    assert persisted["status"] == "succeeded"
    with api.hub.store._conn() as conn:
        # A dead process cannot renew its lease. Expire it without a wall-clock wait.
        conn.execute("UPDATE backlog_operations SET lease_expires_at=0 WHERE id=?", (op_id,))
    api.hub._forge_jobs.shutdown(wait=True)
    reads = len(state.calls)
    restarted = start()
    assert _status(restarted, op_id)["status"] == "interrupted"

    receipt = _ok(
        restarted.browser.post(
            f"{BOARD}/operations/{op_id}/resume",
            headers={"x-hub-backlog-approval": OPERATOR_KEY},
        ),
        202,
    )
    resumed = _wait(restarted, receipt)
    assert resumed["status"] == "completed"
    assert _steps(resumed)["persist"] == persisted
    assert _steps(resumed)["verify"]["attempts"] == 2
    assert len(state.calls) == reads
    counts = _counts(restarted)
    assert counts["threads"] == counts["thread_source_links"] == counts["progress_notes"] == 1


@pytest.mark.parametrize("changed", [False, True])
def test_detach_requires_a_fresh_preview_and_preserves_snapshot(sandbox, changed):
    api, _, _ = sandbox
    path, _ = _draft(api)
    operation = _wait(api, _ok(_approve(api, _submit(api, path))))
    verify = _steps(operation)["verify"]["result"]
    thread_id = verify["thread_id"]
    endpoint = f"{path}/items/{NUMBER}/detach"
    before = _counts(api)
    preview = _ok(api.agent.post(endpoint, params={"preview_only": "true"}))
    assert preview["items"][0]["preview"]["action"] == "dismiss"
    assert _counts(api) == before
    action = _ok(api.agent.post(endpoint))["action"]
    assert action["payload"]["approval_hash"] == preview["approval_hash"]

    if changed:
        api.hub.store.add_progress_note("demo", "New progress", thread_id=thread_id)
        conflict = _approve(api, action)
        assert (conflict.status_code, conflict.json()["detail"]) == (
            409,
            "detach_destination_changed",
        )
        assert api.hub.store.get_thread(thread_id).status == "open"
        return

    detach = _wait(api, _ok(_approve(api, action)))
    assert detach["status"] == "completed"
    assert _steps(detach)["detach"]["status"] == "succeeded"
    assert api.hub.store.get_thread(thread_id).status == "dismissed"
    assert _counts(api)["forge_issue_snapshots"] == 1
    with api.hub.store._conn() as conn:
        assert conn.execute("SELECT removed_at FROM thread_source_links").fetchone()[0]


def test_additive_database_upgrade_and_backup_round_trip(sandbox, tmp_path):
    from adhd_hub.backup import export_data_dir, import_data_dir
    from adhd_hub.store import Store

    api, _, start = sandbox
    path, plan = _draft(api)
    data_dir = api.hub.settings.data_dir
    api.hub.store.add_progress_note("demo", "Existing continuity")
    with api.hub.store._conn() as conn:
        # Keep the FBM-01/02 scan, plan and existing Hub data; remove the FBM-03 additions.
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
            if "source" in row["name"] or "backlog" in row["name"]:
                name = row["name"].replace('"', '""')
                conn.execute(f'DROP TRIGGER "{name}"')
        for table in (
            "backlog_operation_steps", "backlog_operations", "thread_source_links",
            "forge_issue_snapshot_comments", "forge_issue_snapshots",
        ):
            conn.execute(f"DROP TABLE {table}")
    upgraded = start()
    assert _ok(upgraded.agent.get(path))["version"] == plan["version"]
    applied = _wait(upgraded, _ok(_approve(upgraded, _submit(upgraded, path))))
    assert applied["status"] == "completed"

    destination = tmp_path / "restored"
    import_data_dir(destination, export_data_dir(data_dir))
    restored = Store(destination / "hub.sqlite3")
    with restored._conn() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        assert conn.execute("SELECT status FROM backlog_operations").fetchone()[0] == "completed"
        assert conn.execute("SELECT COUNT(*) FROM thread_source_links").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM forge_issue_snapshot_comments").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM progress_notes").fetchone()[0] == 2
