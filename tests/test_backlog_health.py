from datetime import timedelta

from adhd_hub.backlog.models import Relationship
from adhd_hub.models import ProjectUpsert

pytest_plugins = ["test_backlog_migration"]

HEALTH = "/api/backlog/health"


def test_latest_scan_health_signals_digest_and_snooze_are_local(sandbox):
    from test_backlog_migration import _ok, _scan

    api, forge, restart = sandbox
    api.hub.store.upsert_project(
        ProjectUpsert(
            slug="demo",
            title="Demo",
            forge_connection_profile_id="project-target",
            workspace_paths=["/fixtures/demo"],
        )
    )
    assert _ok(api.agent.get(HEALTH))["items"] == []
    original_id = _scan(api)
    backlog = api.hub.backlog
    scan = backlog.get_scan(original_id)
    [item] = backlog.storage.items(original_id)
    # Give three trusted open handoffs a complete stored listing with duplicate evidence.
    latest = scan.model_copy(
        update={
            "scan_id": "health-latest",
            "created_at": scan.created_at + timedelta(seconds=1),
            "issue_count": 3,
            "listing_complete": True,
        }
    )
    assert backlog.storage.add_scan(latest, "health-history")
    rows = []
    for number in (7, 8, 9):
        row = item.model_copy(deep=True)
        row.issue.identity.number = number
        row.deterministic.relationship = Relationship.same_outcome
        rows.append(row)
    backlog.storage.save_scan(latest, rows)
    reads = len(forge.calls)

    [hint] = _ok(api.agent.get(HEALTH, params={"project_slug": "demo"}))["items"]
    assert hint["scan_id"] == "health-latest"
    assert hint["signals"] == ["handoff_accumulation", "possible_duplicates", "stale_issues"]
    assert hint["handoff_count"] == hint["duplicate_count"] == hint["stale_count"] == 3

    def digest(client):
        return _ok(client.get("/api/digest", params={"workspace_path": "/fixtures/demo"}))

    assert digest(api.agent)["backlog_health"] == hint
    assert "backlog_health" not in digest(api.agent)
    assert _ok(api.agent.get(HEALTH))["items"] == [hint]
    assert _ok(api.agent.post(f"{HEALTH}/demo/snooze"))["snoozed_until"]
    assert _ok(api.agent.get(HEALTH))["items"] == []
    resumed = restart()
    assert _ok(resumed.agent.get(HEALTH))["items"] == []
    assert "backlog_health" not in digest(resumed.agent)
    assert len(forge.calls) == reads


def test_health_ignores_old_policy_and_leaves_local_project_digest_unchanged(sandbox):
    from test_backlog_migration import OPERATOR_KEY, _ok, _scan

    api, forge, _ = sandbox
    api.hub.store.upsert_project(
        ProjectUpsert(
            slug="local",
            title="Local",
            workspace_paths=["/fixtures/local"],
        )
    )
    assert "backlog_health" not in _ok(
        api.agent.get("/api/digest", params={"workspace_path": "/fixtures/local"})
    )
    _scan(api)
    reads = len(forge.calls)
    assert len(_ok(api.agent.get(HEALTH))["items"]) == 1
    _ok(
        api.browser.put(
            "/api/projects/demo/backlog-policy",
            json={"health": {"enabled": False}},
            headers={"x-hub-backlog-approval": OPERATOR_KEY},
        )
    )
    assert _ok(api.agent.get(HEALTH))["items"] == []
    assert len(forge.calls) == reads


def test_health_hides_a_completed_scan_invalidated_by_a_newer_partial_read(sandbox):
    from test_backlog_migration import _ok, _scan

    from adhd_hub.backlog.scanner import digest

    api, forge, _ = sandbox
    backlog = api.hub.backlog
    scan = backlog.get_scan(_scan(api))
    assert _ok(api.agent.get(HEALTH))["items"]
    partial = scan.model_copy(
        update={
            "scan_id": "newer-partial",
            "status": "partial",
            "created_at": scan.created_at + timedelta(seconds=1),
        }
    )
    [item] = backlog.storage.items(scan.scan_id)
    item.issue.source_revision = "changed-since-completion"
    assert backlog.storage.add_scan(partial, digest(scan.repository.model_dump()))
    backlog.storage.save_scan(partial, [item])
    reads = len(forge.calls)
    assert _ok(api.agent.get(HEALTH))["items"] == []
    assert len(forge.calls) == reads
