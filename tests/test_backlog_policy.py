from __future__ import annotations

import pytest
from test_backlog import enabled_ai, issue, items, start_scan
from test_backlog_migration import (
    NUMBER,
    OPERATOR_KEY,
    _approve,
    _draft,
    _ok,
    _steps,
    _submit,
    _wait,
)
from test_backlog_reconciliation import _approve_remote, _pending

from adhd_hub.backlog.models import BacklogPolicy

pytest_plugins = ["test_backlog", "test_backlog_migration", "test_backlog_reconciliation"]
POLICY = "/api/projects/demo/backlog-policy"


def test_policy_edit_requires_operator_and_invalid_input_does_not_persist(sandbox):
    api, _, restart = sandbox
    body = {"health": {"snooze_days": 14}}
    assert api.agent.get(POLICY).json()["health"]["snooze_days"] == 30
    assert api.agent.put(POLICY, json=body).status_code == 403
    assert api.browser.put(POLICY, json=body).status_code == 403
    headers = {"x-hub-backlog-approval": OPERATOR_KEY}
    assert api.browser.put(POLICY, headers=headers, json=body).status_code == 200
    assert (
        api.browser.put(POLICY, headers=headers, json={"health": {"snooze_days": 0}}).status_code
        == 422
    )
    rejected = api.browser.put(POLICY, headers=headers, json={"trusted_authors": ["outsider"]})
    assert (rejected.status_code, rejected.json()["detail"]) == (
        422,
        "trusted_authors_outside_inbox_allowlist",
    )
    assert restart().agent.get(POLICY).json()["health"]["snooze_days"] == 14


def test_policy_drives_scan_and_deterministic_defaults(api):
    client, hub, state = api
    state.rows = [
        issue(1, title="Handoff: Ship"),
        issue(2, title="Handoff: Keep", labels=["keep-open"]),
        issue(3, title="Handoff: Untrusted", author="outsider"),
        issue(4, title="Plain item", labels=["handoff"]),
        issue(5),
    ]
    hub.backlog.put_policy(
        "demo",
        BacklogPolicy.model_validate(
            {
                "scan": {
                    "selector": "adhd_inbox",
                    "eligible_title_prefixes": ["Handoff:"],
                    "eligible_labels": ["handoff"],
                },
                "trusted_authors": ["AGENT"],
                "protect": {"labels": ["keep-open"], "stale_days": 1},
                "default_disposition": "mirror",
            }
        ),
    )
    scan_id = start_scan(client, hub)
    summaries = items(client, scan_id)
    assert [row["issue"]["identity"]["number"] for row in summaries] == [1, 2, 4]
    assert [row["deterministic"]["disposition"] for row in summaries] == [
        "mirror",
        "skip",
        "mirror",
    ]
    assert "protected_label" in summaries[1]["issue"]["protection_flags"]
    assert summaries[0]["issue"]["stale"]


def test_pending_approval_stays_stale_after_policy_changes_back(sandbox):
    api, _, _ = sandbox
    old_policy = api.hub.backlog.put_policy("demo", BacklogPolicy())
    path, _ = _draft(api)
    action = _submit(api, path)
    api.hub.backlog.put_policy("demo", old_policy)
    assert _submit(api, path)["id"] == action["id"]
    api.hub.backlog.put_policy("demo", BacklogPolicy(health={"snooze_days": 14}))
    api.hub.backlog.put_policy("demo", old_policy)
    approval = _approve(api, action)
    assert (approval.status_code, approval.json()["detail"]) == (409, "plan_stale")


def test_project_can_forbid_protection_overrides_without_weakening_builtin_protection(api):
    client, hub, state = api
    state.rows = [issue(1, title="Bug: Public problem"), issue(2, title="[ADHD] Bug: Public issue")]
    hub.backlog.put_policy(
        "demo",
        BacklogPolicy(
            scan={"eligible_title_prefixes": ["Bug:"]},
            protect={"allow_overrides": False, "labels": []},
        ),
    )
    scan_id = start_scan(client, hub)
    assert [row["issue"]["kind"] for row in items(client, scan_id)] == ["public_bug", "public_bug"]
    plan = _ok(client.post("/api/backlog/plans", json={"scan_id": scan_id}), 201)
    edit = client.patch(
        f"/api/backlog/plans/{plan['plan_id']}",
        json={
            "expected_version": plan["version"],
            "items": [
                {
                    "issue_number": 1,
                    "disposition": "migrate",
                    "protection_override": {"reason": "Review complete"},
                }
            ],
        },
    )
    assert (edit.status_code, edit.json()["detail"]) == (422, "protection_overrides_disabled")


def test_policy_moves_with_project_rename(api):
    client, hub, _ = api
    hub.backlog.put_policy("demo", BacklogPolicy(health={"enabled": False}))
    hub.store.rename_project("demo", "renamed")
    assert client.get(POLICY).status_code == 404
    assert hub.backlog.get_policy("renamed").health.enabled is False


def test_policy_edit_stales_pending_detach_but_allows_fresh_approval(sandbox):
    api, _, _ = sandbox
    path, _ = _draft(api)
    _wait(api, _ok(_approve(api, _submit(api, path))))
    endpoint = f"{path}/items/{NUMBER}/detach"
    pending = _ok(api.agent.post(endpoint))["action"]

    api.hub.backlog.put_policy("demo", BacklogPolicy(protect={"allow_overrides": False}))
    stale = _approve(api, pending)
    assert (stale.status_code, stale.json()["detail"]) == (409, "plan_stale")
    fresh = _ok(api.agent.post(endpoint))["action"]
    assert fresh["id"] != pending["id"]
    assert _wait(api, _ok(_approve(api, fresh)))["status"] == "completed"


def test_policy_edit_stales_pending_reopen_but_allows_fresh_approval(remote):
    api, state, path, _ = remote
    reconciled = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert reconciled["status"] == "completed"
    endpoint = f"{path}/items/{NUMBER}/reopen"
    pending = _ok(api.agent.post(endpoint))["action"]

    api.hub.backlog.put_policy("demo", BacklogPolicy())
    stale = _approve_remote(api, pending)
    assert (stale.status_code, stale.json()["detail"]) == (409, "plan_stale")
    fresh = _ok(api.agent.post(endpoint))["action"]
    assert fresh["id"] != pending["id"]
    assert _wait(api, _ok(_approve_remote(api, fresh)))["status"] == "completed"
    assert state.issue["state"] == "open"


def test_saved_policy_cannot_enable_ai_beyond_startup_opt_in(api):
    client, hub, state = api
    enabled_ai(hub)
    hub.settings.backlog_ai_projects = []
    hub.backlog.put_policy("demo", BacklogPolicy(ai={"allowed": True}))
    scan_id = start_scan(client, hub)
    state.calls.clear()
    reply = client.post(f"/api/backlog/scans/{scan_id}/ai-suggestions", json={})
    assert (reply.status_code, reply.json()["detail"]) == (403, "ai_not_opted_in")
    assert state.calls == []


def test_saved_policy_can_disable_startup_ai_opt_in(api):
    client, hub, state = api
    enabled_ai(hub)
    hub.backlog.put_policy("demo", BacklogPolicy())
    scan_id = start_scan(client, hub)
    state.calls.clear()
    reply = client.post(f"/api/backlog/scans/{scan_id}/ai-suggestions", json={})
    assert (reply.status_code, reply.json()["detail"]) == (403, "ai_not_opted_in")
    assert state.calls == []


@pytest.mark.parametrize(
    ("start_opt_in", "policy_opt_in", "start_backup", "policy_backup", "detail"),
    [
        (False, True, False, False, "remote_disabled"),
        (True, False, False, False, "remote_disabled"),
        (True, True, True, False, "backlog_backup_required"),
        (True, True, False, True, "backlog_backup_required"),
    ],
)
def test_project_remote_policy_respects_startup_and_can_strengthen_backup(
    sandbox, start_opt_in, policy_opt_in, start_backup, policy_backup, detail
):
    api, state, _ = sandbox
    if start_opt_in:
        api.hub.settings.backlog_remote_projects = ["demo"]
    if start_backup:
        api.hub.settings.backlog_require_backup_projects = ["demo"]
    api.hub.backlog.put_policy(
        "demo",
        BacklogPolicy(remote={"allow_close": policy_opt_in, "require_backup": policy_backup}),
    )
    path, _ = _draft(api)
    applied = _wait(api, _ok(_approve(api, _submit(api, path))))
    assert applied["status"] == "completed"
    state.calls.clear()

    preview = api.agent.post(f"{path}/preview", json={"phase": "remote", "issue_numbers": [NUMBER]})
    assert (preview.status_code, preview.json()["detail"]) == (409, detail)
    assert state.calls == []


def test_unassigned_reference_stays_advisory_and_does_not_block_other_plan_items(api):
    client, hub, state = api
    state.rows = [
        issue(
            1,
            title="[ADHD] Investigate backup",
            labels=["review-first"],
            body="## Goal\nCheck snapshots",
        ),
        issue(2, title="[ADHD] Update themes", body="## Goal\nUpdate the palette"),
    ]
    hub.backlog.put_policy(
        "demo",
        BacklogPolicy(protect={"labels": ["review-first"], "protected_default": "reference"}),
    )
    scan_id = start_scan(client, hub)
    assert items(client, scan_id)[0]["deterministic"]["disposition"] == "reference"
    plan = _ok(client.post("/api/backlog/plans", json={"scan_id": scan_id}), 201)
    assert [row["disposition"] for row in plan["items"]] == ["skip", "migrate"]
    preview = _ok(
        client.post(f"/api/backlog/plans/{plan['plan_id']}/preview", json={"phase": "local"})
    )
    assert [entry["number"] for entry in preview["items"]] == [2]


def test_cli_records_encrypted_export_required_by_saved_policy(sandbox, tmp_path, monkeypatch):
    from argparse import Namespace

    from adhd_hub import cli
    from adhd_hub.backlog.backup_evidence import policy_needs_export

    api, _, _ = sandbox
    api.hub.backlog.put_policy("demo", BacklogPolicy(remote={"require_backup": True}))
    assert not api.hub.settings.backlog_require_backup_projects
    assert policy_needs_export(api.hub.settings.db_path)
    monkeypatch.setattr(cli, "load_settings", lambda path: api.hub.settings)
    output = tmp_path / "policy-required.enc"
    args = Namespace(config=None, passphrase=None, output=output)
    assert cli.cmd_export(args) == 0
    assert output.is_file()
    assert not api.hub.store.get_meta("backlog_last_durable_export")

    args.passphrase = "disposable archive passphrase"
    assert cli.cmd_export(args) == 0
    assert api.hub.store.get_meta("backlog_last_durable_export")


def test_policy_edit_after_a_write_allows_readback_but_blocks_next_mutation(remote):
    from test_backlog_migration import _steps

    api, forge, path, _ = remote

    def change_policy(boundary, _request):
        if boundary == "after":
            api.hub.backlog.put_policy("demo", BacklogPolicy(health={"snooze_days": 2}))

    forge.hooks["label"] = change_policy
    result = _wait(api, _ok(_approve_remote(api, _pending(api, path))))
    assert result["status"] == "completed_with_failures"
    assert _steps(result)["label"]["status"] == "succeeded"
    assert _steps(result)["comment"]["last_error_code"] == "plan_stale"
    assert [method for method, _ in forge.writes] == ["label"]
    recovery = _ok(api.agent.post(f"{path}/items/{NUMBER}/reopen", params={"preview_only": True}))
    assert recovery["items"][0]["writes"] == ["unlabel"]


def test_policy_edit_after_persist_allows_local_verification_and_detach(sandbox, monkeypatch):
    from test_backlog_migration import _steps

    api, forge, _ = sandbox
    path, _ = _draft(api)
    runner = api.hub.backlog.migration
    execute = runner._execute_step

    def edit_before_verify(op, owner, plan, scan, item, source, entry, step, client):
        if step == "verify":
            api.hub.backlog.put_policy("demo", BacklogPolicy(health={"snooze_days": 2}))
        return execute(op, owner, plan, scan, item, source, entry, step, client)

    monkeypatch.setattr(runner, "_execute_step", edit_before_verify)
    operation = _wait(api, _ok(_approve(api, _submit(api, path))))
    assert operation["status"] == "completed"
    assert _steps(operation)["verify"]["status"] == "succeeded"
    detached = _ok(api.agent.post(f"{path}/items/{NUMBER}/detach", params={"preview_only": True}))
    assert detached["items"][0]["preview"]["action"] == "dismiss"
    assert all(method == "GET" for method, _, _ in forge.calls)


def test_fresh_remote_approval_uses_current_policy_and_original_local_receipt(remote):
    api, forge, path, _ = remote
    api.hub.backlog.put_policy(
        "demo",
        BacklogPolicy(remote={"allow_close": True, "comment": False}),
    )
    selection = {"phase": "remote", "issue_numbers": [NUMBER]}
    old = api.agent.post(f"{path}/preview", json=selection)
    assert (old.status_code, old.json()["detail"]) == (409, "remote_policy_refresh_required")
    selection["refresh_source"] = {"reason": "Reviewed with the current project policy."}
    pending = _ok(api.agent.post(f"{path}/submit", json=selection))["action"]
    manifest = pending["payload"]["manifest"]
    assert manifest["remote_policy_revision"]
    assert manifest["items"][0]["local_operation_id"] == forge.local_op_id
    assert manifest["expected_comment_count"] == 0
    assert ("github_status_notice" in manifest) == (forge.provider == "github")
    result = _wait(api, _ok(_approve_remote(api, pending)))
    assert result["status"] == "completed"
    assert [method for method, _ in forge.writes] == ["label", "close"]
    assert api.hub.store.get_thread(forge.thread_id).status == "open"
    recovery = _ok(api.agent.post(f"{path}/items/{NUMBER}/reopen"))["action"]
    rewind = recovery["payload"]["manifest"]
    assert rewind["expected_comment_count"] == 0
    assert ("github_status_notice" in rewind) == (forge.provider == "github")
    result = _wait(api, _ok(_approve_remote(api, recovery)))
    assert result["status"] == "completed"
    assert _steps(result)["reopen"]["result"].get("github_status_notice") == rewind.get(
        "github_status_notice"
    )
    assert [method for method, _ in forge.writes] == ["label", "close", "reopen", "unlabel"]


def test_fresh_remote_approval_respects_new_protections(remote):
    api, forge, path, _ = remote
    api.hub.backlog.put_policy(
        "demo",
        BacklogPolicy(
            remote={"allow_close": True},
            protect={"labels": ["review-first"], "allow_overrides": False},
        ),
    )
    forge.issue["labels"] = [{"id": 55, "name": "review-first"}]
    response = api.agent.post(
        f"{path}/preview",
        json={
            "phase": "remote",
            "issue_numbers": [NUMBER],
            "refresh_source": {"reason": "The operator checked the revised scope."},
        },
    )
    assert (response.status_code, response.json()["detail"]) == (409, "remote_protected")
    assert not forge.writes


def test_current_policy_refresh_keeps_original_scan_protections(remote):
    from adhd_hub.backlog.journal import OperationError
    from adhd_hub.backlog.reconciliation import _account
    from adhd_hub.backlog.scanner import ForgeReader
    from adhd_hub.backlog.snapshots import load_snapshot

    api, forge, path, _ = remote
    backlog = api.hub.backlog
    migration = backlog.migration
    plan = backlog.get_plan(path.rsplit("/", 1)[1])
    scan = backlog.get_scan(plan.scan_id)
    api.hub.backlog.put_policy(
        "demo",
        BacklogPolicy(remote={"allow_close": True}, protect={"allow_overrides": False}),
    )
    cfg, _, current = migration.remote._policy(plan, scan)
    with api.hub.store._conn() as conn:
        original = load_snapshot(
            conn,
            migration.journal.step(conn, forge.local_op_id, NUMBER, "verify")["result"][
                "snapshot_id"
            ],
        )
    with migration.client() as client:
        reader = ForgeReader(cfg, client, lambda: False)
        with pytest.raises(OperationError, match="remote_protected"):
            migration.remote._refreshed(
                reader,
                current,
                {"number": NUMBER},
                original,
                _account(reader),
                ["canonical_tracker"],
            )
    assert not forge.writes


def test_unchanged_policy_keeps_pending_remote_manifest_wire_compatible(remote):
    api, _, path, _ = remote
    action = _pending(api, path)
    assert "remote_policy_hash" not in action["payload"]["manifest"]
    assert "remote_policy_revision" not in action["payload"]["manifest"]
    assert _wait(api, _ok(_approve_remote(api, action)))["status"] == "completed"
