from __future__ import annotations

import pytest
from test_backlog import enabled_ai, issue, items, start_scan
from test_backlog_migration import NUMBER, OPERATOR_KEY, _approve, _draft, _ok, _submit, _wait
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
