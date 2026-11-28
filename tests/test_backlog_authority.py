from __future__ import annotations

import sqlite3
from unittest.mock import patch

import httpx
import pytest

from adhd_hub.config import Settings
from adhd_hub.forge.board_sync import BoardForgeSync
from adhd_hub.forge.config import ForgeConfig, ForgeProvider, IssueImportPolicy, save_forge_config
from adhd_hub.forge.repo_sync import issue_snapshot_from_raw
from adhd_hub.models import ThreadStatus, ThreadUpsert
from adhd_hub.service import HubService
from adhd_hub.work_identity import (
    DuplicateExternalIdentityError,
    ExternalIssueState,
    WorkSource,
    normalize_external_identity,
)

IDENTITY = normalize_external_identity("github", None, "owner", "repo", 7)
ISSUE = {"number": 7, "title": "[ADHD] Remote title", "body": "## Goal\nRemote", "state": "open"}


@pytest.fixture
def hub(tmp_path):
    hub = HubService(Settings(data_dir=tmp_path / "data", auth_token="test"))
    save_forge_config(
        hub.settings.data_dir,
        ForgeConfig(
            provider=ForgeProvider.github,
            owner=IDENTITY.owner,
            repo=IDENTITY.repo,
            token="test",
            board_enabled=True,
            board_inbox_enabled=True,
            board_inbox_authors=["owner"],
            issue_import_policy=IssueImportPolicy.all_open,
            publish_hub_status_block=True,
            board_mirror_local=True,
        ),
    )
    return hub


def _thread(hub, title):
    return hub.store.upsert_thread(ThreadUpsert(summary=title, goal="Ship", project_slug="demo"))


def _retained(hub, thread_id, role="migrated"):
    with hub.store._conn() as conn:
        conn.execute(
            """INSERT INTO thread_source_links
               (id, thread_id, role, provider, host, owner, repo, issue_number, canonical_url, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                f"{thread_id}:{role}",
                thread_id,
                role,
                IDENTITY.provider.value,
                IDENTITY.host,
                IDENTITY.owner,
                IDENTITY.repo,
                IDENTITY.number,
                "https://github.com/owner/repo/issues/7",
                "2026-11-28T00:00:00Z",
            ),
        )


def test_inbox_and_discovery_skip_retained_identity(hub):
    target = _thread(hub, "Existing destination")
    _retained(hub, target.id, "consolidated")
    with (
        patch.object(BoardForgeSync, "list_inbox_issues", return_value=[ISSUE]),
        patch.object(BoardForgeSync, "mark_issue_imported") as mark,
    ):
        result = hub.import_forge_inbox(close_imported=True)
    assert result["skipped_issues"] == [
        {"number": 7, "reason": "already_associated", "thread_id": target.id}
    ]
    assert result["imported"] == []
    mark.assert_not_called()

    snapshot = issue_snapshot_from_raw(
        ISSUE,
        provider=WorkSource.github,
        host=IDENTITY.host,
        owner=IDENTITY.owner,
        repo=IDENTITY.repo,
    )
    with (
        patch("adhd_hub.forge.scaffold.push_primary_scaffold", return_value={}),
        patch("adhd_hub.forge.wiki_sync.WikiForgeSync.push_wiki_tree", return_value={}),
        patch(
            "adhd_hub.forge.repo_sync.discover_issue_payloads",
            return_value=[{"raw": ISSUE, "snapshot": snapshot}],
        ),
    ):
        result = hub.sync_forge_now()
    assert result["discovery"][0]["skipped"] == [
        {"number": 7, "reason": "already_associated", "thread_id": target.id}
    ]
    assert result["discovery"][0]["imported"] == []
    assert hub.store.get_thread(target.id).summary == "Existing destination"


def test_primary_and_retained_identity_cannot_coexist(hub):
    source = _thread(hub, "Source")
    target = _thread(hub, "Target")
    hub.store.attach_external_identity(source.id, IDENTITY)
    with pytest.raises(sqlite3.IntegrityError):
        _retained(hub, target.id)

    with hub.store._conn() as conn:
        conn.execute("UPDATE threads SET external_issue_number = NULL WHERE id = ?", (source.id,))
    _retained(hub, target.id)
    with pytest.raises(sqlite3.IntegrityError), hub.store._conn() as conn:
        conn.execute("UPDATE threads SET external_issue_number = ? WHERE id = ?", (7, source.id))
    with pytest.raises(DuplicateExternalIdentityError):
        hub.store.attach_external_identity(source.id, IDENTITY)
    with pytest.raises(DuplicateExternalIdentityError):
        hub.store.get_or_create_thread_for_external_identity(
            identity=IDENTITY, project_slug="demo", summary="New duplicate"
        )


def test_merge_rechecks_retained_links_at_approval(hub):
    source = _thread(hub, "Source")
    target = _thread(hub, "Target")
    requested = hub.request_thread_merge(source.id, target.id)
    _retained(hub, target.id)
    preview = hub.store.thread_merge_preview(source.id, target.id)
    assert preview["merge_blocked_reason"] == "forge_authoritative"
    with pytest.raises(ValueError, match="merge_refused:forge_authoritative"):
        hub.store.approve_thread_merge(requested["action"]["id"])


def _handoff(hub, thread_id):
    with hub.store._conn() as conn:
        conn.execute(
            """UPDATE threads SET work_source = 'local', external_provider = NULL, external_host = NULL,
               external_owner = NULL, external_repo = NULL, external_issue_number = NULL WHERE id = ?""",
            (thread_id,),
        )
        conn.execute("DELETE FROM meta WHERE key = ?", (f"forge_issue:{thread_id}",))
    _retained(hub, thread_id)


def test_stale_remote_operations_cannot_restore_handed_off_primary(hub):
    thread = _thread(hub, "Hub title")
    stale = hub.store.attach_external_identity(thread.id, IDENTITY)
    _handoff(hub, thread.id)
    cfg = hub._forge.forge_config()
    with patch("httpx.Client") as client:
        assert hub._forge._board(cfg).sync_thread(stale)["skipped"]
        assert not hub._forge.close_external_thread(stale)["ok"]
        assert not hub._forge.reopen_external_thread(stale)["ok"]
    client.assert_not_called()

    projection = hub.store.apply_external_projection(
        thread.id,
        summary="Remote title",
        external_issue_state=ExternalIssueState.open,
        external_updated_at="2026-11-28T00:00:00Z",
        external_fingerprint="stale",
    )
    assert not projection["applied"]
    refresh = hub._forge._apply_issue_refresh(stale, ISSUE, cfg)
    assert not refresh["applied"]
    current = hub.store.get_thread(thread.id)
    assert current.summary == "Hub title"
    assert current.goal == "Ship"
    assert current.source_snapshot == {}
    assert current.external_fingerprint is None


def test_inbox_claim_rechecks_association_in_its_write_transaction(hub):
    target = _thread(hub, "Existing destination")
    upsert = hub.store.upsert_thread

    def retain_before_insert(*args, **kwargs):
        _retained(hub, target.id)
        return upsert(*args, **kwargs)

    with (
        patch.object(BoardForgeSync, "list_inbox_issues", return_value=[ISSUE]),
        patch.object(BoardForgeSync, "mark_issue_imported") as mark,
        patch.object(hub.store, "upsert_thread", side_effect=retain_before_insert),
    ):
        result = hub.import_forge_inbox(close_imported=True)
    assert result["skipped_issues"] == [
        {"number": 7, "reason": "already_associated", "thread_id": target.id}
    ]
    assert [thread.id for thread in hub.store.list_threads()] == [target.id]
    mark.assert_not_called()


def test_board_rechecks_authority_after_read_and_hub_completion_stays_local(hub):
    thread = _thread(hub, "Mirrored thread")
    primary = hub.store.attach_external_identity(thread.id, IDENTITY)
    board = hub._forge._board(hub._forge.forge_config())

    def handoff_while_reading(*args, **kwargs):
        _handoff(hub, thread.id)
        return httpx.Response(200, json={"body": "Source issue"})

    with patch("httpx.Client") as transport:
        client = transport.return_value.__enter__.return_value
        client.get.side_effect = handoff_while_reading
        assert board.sync_thread(primary) == {"skipped": True, "reason": "source_authority_changed"}
        client.get.assert_called_once()
        client.patch.assert_not_called()

    # A stale legacy mapping cannot restore outbound authority on completion.
    hub.store.set_meta(f"forge_issue:{thread.id}", str(IDENTITY.number))
    with patch("httpx.Client") as transport:
        completed = hub.mark_done(thread.id)
    assert completed.status == ThreadStatus.done
    transport.assert_not_called()


def test_reference_and_removed_links_do_not_reserve_the_issue(hub):
    source = _thread(hub, "Source")
    reference = _thread(hub, "Reference destination")
    target = _thread(hub, "Consolidation destination")
    _retained(hub, reference.id, "reference")
    _retained(hub, target.id, "consolidated")
    with hub.store._conn() as conn:
        conn.execute(
            "UPDATE thread_source_links SET removed_at = '2026-11-29' WHERE role = 'consolidated'"
        )
    linked = hub.store.attach_external_identity(source.id, IDENTITY)
    assert linked.external_issue_number == 7
