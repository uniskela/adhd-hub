from datetime import UTC, datetime
from sqlite3 import OperationalError

import pytest

from adhd_hub.backlog import local_apply, snapshots
from adhd_hub.backlog.models import (
    Continuity,
    DraftFields,
    DraftItem,
    DraftPlan,
    ScanItem,
    SourceIdentity,
)
from adhd_hub.models import ThreadUpsert
from adhd_hub.store import Store
from adhd_hub.work_identity import normalize_external_identity


@pytest.fixture
def source():
    return ScanItem(
        identity=SourceIdentity(
            provider="github", host="github.com", owner="org", repo="repo", number=7
        ),
        canonical_url="https://github.com/org/repo/issues/7",
        title="Original checkpoint",
        state="open",
        body_hash="body",
        source_revision="revision",
        labels=["source:codex"],
        author_role="trusted",
        comment_count=0,
        structured=Continuity(goal="Ship feature", next_steps=["Review patch"]),
    )


@pytest.fixture
def store(tmp_path):
    store = Store(tmp_path / "hub.sqlite3")
    store.ensure_project_for_slug("project", title="Project")
    return store


def apply(store, source, disposition, *, destination="thread", create=True, project="project"):
    item = DraftItem(
        issue_number=source.identity.number,
        source_revision=source.source_revision,
        disposition=disposition,
        protection_flags=[],
        proposed_fields=DraftFields(title="Approved title", blocked_reason="Waiting on review"),
    )
    plan = DraftPlan(
        plan_id="plan", project_slug=project, scan_id="scan", policy_hash="policy", items=[item]
    )
    fields = {
        "issue": source.model_dump(mode="json"),
        "repository_id": "53",
        "raw": {
            "id": 101,
            "number": source.identity.number,
            "title": source.title,
            "body": "Full snapshot body",
            "state": source.state,
        },
        "comments": [],
        "timeline": [],
        "complete": True,
        "fetched_at": datetime(2026, 11, 28, tzinfo=UTC),
        "api_host": "api.github.com",
        "hub_version": "fixture",
    }
    snapshot_hash = snapshots._snapshot_digest(fields)
    snapshot = snapshots.Snapshot(snapshot_id=snapshot_hash, snapshot_hash=snapshot_hash, **fields)
    with store._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        result = local_apply.apply_local(
            conn,
            plan=plan,
            item=item,
            source=source,
            snapshot=snapshot,
            destination=destination,
            create=create,
            operation_id=f"{disposition}:{destination}",
        )
    return plan, item, result


def test_new_migration_uses_approved_fields_and_preserves_snapshot_history(store, source):
    plan, item, result = apply(store, source, "migrate")
    thread = store.get_thread("thread")
    assert (thread.summary, thread.blocked_reason, thread.status) == (
        "Approved title",
        "Waiting on review",
        "blocked",
    )
    assert thread.work_source == "local"
    assert thread.source_tool == "codex"
    assert thread.external_provider is None
    notes = store.list_progress_notes("project", thread_id="thread")
    assert "Goal: Ship feature" in notes[0]["content"]
    assert "Full snapshot body" not in notes[0]["content"]
    with store._conn() as conn:
        assert local_apply.verify_local(conn, plan=plan, item=item, result=result).complete
        preview = local_apply.preview_detach(conn, plan=plan, item=item, result=result)
    with store._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        local_apply.detach_local(
            conn, plan=plan, item=item, result=result, expected=preview, operation_id="detach"
        )
    assert store.get_thread("thread").status == "dismissed"
    assert len(store.list_progress_notes("project", thread_id="thread")) == 2
    with store._conn() as conn:
        assert conn.execute("SELECT removed_at FROM thread_source_links").fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM forge_issue_snapshots").fetchone()[0] == 1


def test_mirror_handoff_and_detach_restore_authority_on_same_thread(store, source):
    apply(store, source, "mirror")
    before = store.get_thread("thread")
    store.pause_thread("thread", "Follow up")
    store.add_progress_note("project", "Existing continuity history", thread_id="thread")
    plan, item, result = apply(store, source, "migrate", create=False)
    handed_off = store.get_thread("thread")
    assert handed_off.source_snapshot == {}
    assert handed_off.external_issue_number is None
    assert handed_off.resume_step == "Follow up"
    assert handed_off.paused_at
    assert store.get_meta("forge_issue:thread") is None
    with store._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        preview = local_apply.preview_detach(conn, plan=plan, item=item, result=result)
        local_apply.detach_local(
            conn, plan=plan, item=item, result=result, expected=preview, operation_id="detach"
        )
    restored = store.get_thread("thread")
    assert restored.external_issue_number == 7
    assert restored.source_snapshot == before.source_snapshot
    assert restored.resume_step == "Follow up"
    assert store.get_meta("forge_issue:thread") == "7"
    assert "Existing continuity history" in {
        note["content"] for note in store.list_progress_notes("project", thread_id="thread")
    }


def test_detach_rejects_progress_added_after_preview(store, source):
    plan, item, result = apply(store, source, "migrate")
    with store._conn() as conn:
        preview = local_apply.preview_detach(conn, plan=plan, item=item, result=result)
    store.add_progress_note("project", "New progress", thread_id="thread")
    with (
        pytest.raises(local_apply.LocalApplyError, match="detach_destination_changed"),
        store._conn() as conn,
    ):
        conn.execute("BEGIN IMMEDIATE")
        local_apply.detach_local(
            conn, plan=plan, item=item, result=result, expected=preview, operation_id="detach"
        )
    assert store.get_thread("thread").status == "blocked"
    with store._conn() as conn:
        assert conn.execute("SELECT removed_at FROM thread_source_links").fetchone()[0] is None


def test_consolidation_preserves_other_primary_source_and_continuity(store, source):
    store.upsert_thread(ThreadUpsert(id="thread", summary="Existing", project_slug="project"))
    store.attach_external_identity(
        "thread",
        normalize_external_identity("github", "github.com", "org", "repo", 99),
    )
    _, _, result = apply(store, source, "consolidate", create=False)
    assert result["role"] == "consolidated"
    thread = store.get_thread("thread")
    assert thread.external_issue_number == 99
    assert thread.summary == "Existing"
    assert thread.blocked_reason is None
    assert len(store.list_progress_notes("project", thread_id="thread")) == 1


def test_consolidation_cannot_retire_primary_from_another_thread(store, source):
    apply(store, source, "mirror")
    store.upsert_thread(ThreadUpsert(id="other", summary="Existing", project_slug="project"))
    with pytest.raises(local_apply.LocalApplyError, match="source_already_primary"):
        apply(store, source, "consolidate", destination="other", create=False)
    assert store.get_thread("thread").external_issue_number == 7
    assert store.list_progress_notes("project", thread_id="other") == []


@pytest.mark.parametrize(
    "table", ["threads", "thread_source_links", "progress_notes", "activity_events"]
)
def test_persist_failure_rolls_back_new_work(store, source, table):
    with store._conn() as conn:
        conn.execute(
            f"CREATE TRIGGER fail_persist BEFORE INSERT ON {table} "
            "BEGIN SELECT injected_failure(); END"
        )
    with pytest.raises(OperationalError, match="injected_failure"):
        apply(store, source, "migrate")
    with store._conn() as conn:
        for persisted in (
            "threads",
            "thread_source_links",
            "progress_notes",
            "forge_issue_snapshots",
            "activity_events",
        ):
            assert conn.execute(f"SELECT COUNT(*) FROM {persisted}").fetchone()[0] == 0


def test_reference_has_no_authority_over_another_threads_primary(store, source):
    apply(store, source, "mirror")
    store.upsert_thread(ThreadUpsert(id="other", summary="Existing", project_slug="project"))
    plan, item, result = apply(store, source, "reference", destination="other", create=False)
    assert result["role"] == "reference"
    assert store.get_thread("thread").external_issue_number == 7
    assert store.get_thread("other").external_issue_number is None
    assert store.list_progress_notes("project", thread_id="other") == []
    with store._conn() as conn:
        assert local_apply.verify_local(conn, plan=plan, item=item, result=result).complete


def test_mirror_reapply_returns_existing_primary_without_rewriting_continuity(store, source):
    apply(store, source, "mirror")
    before = store.pause_thread("thread", "Local pause cue")
    plan, item, result = apply(store, source, "mirror", destination="unused")
    assert result["thread_id"] == "thread"
    assert not result["changed"]
    assert store.get_thread("thread") == before
    assert store.get_thread("unused") is None
    with store._conn() as conn:
        assert local_apply.verify_local(conn, plan=plan, item=item, result=result).complete


def test_verify_rejects_removed_snapshot_note(store, source):
    plan, item, result = apply(store, source, "migrate")
    with store._conn() as conn:
        conn.execute("DELETE FROM progress_notes WHERE id = ?", (result["note_id"],))
    with (
        pytest.raises(local_apply.LocalApplyError, match="source_note_not_verified"),
        store._conn() as conn,
    ):
        local_apply.verify_local(conn, plan=plan, item=item, result=result)


@pytest.mark.parametrize("first", ["mirror", "migrate"])
def test_reference_cannot_bypass_foreign_project_ownership(store, source, first):
    store.ensure_project_for_slug("foreign", title="Foreign Project")
    apply(store, source, first, destination="foreign-thread", project="foreign")
    with pytest.raises(local_apply.LocalApplyError, match="source_project_conflict"):
        apply(store, source, "reference")
    assert store.get_thread("thread") is None


def test_consolidation_holder_uses_migrated_role_and_preserves_member_history(store, source):
    plan, holder, own = apply(store, source, "consolidate")
    member_source = source.model_copy(
        update={
            "identity": source.identity.model_copy(update={"number": 8}),
            "canonical_url": "https://github.com/org/repo/issues/8",
        }
    )
    _, member, member_result = apply(store, member_source, "consolidate", create=False)
    assert own["role"] == "migrated"
    assert member_result["role"] == "consolidated"
    with (
        pytest.raises(local_apply.LocalApplyError, match="detach_other_sources"),
        store._conn() as conn,
    ):
        local_apply.preview_detach(conn, plan=plan, item=holder, result=own)
    with store._conn() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for item, result in ((member, member_result), (holder, own)):
            preview = local_apply.preview_detach(conn, plan=plan, item=item, result=result)
            local_apply.detach_local(
                conn,
                plan=plan,
                item=item,
                result=result,
                expected=preview,
                operation_id=f"detach-{item.issue_number}",
            )
    assert store.get_thread("thread").status == "dismissed"
    assert len(store.list_progress_notes("project", thread_id="thread")) == 3


def test_failed_handoff_preserves_primary_and_legacy_mapping(store, source):
    apply(store, source, "mirror")
    before = store.get_thread("thread")
    with store._conn() as conn:
        conn.execute(
            "CREATE TRIGGER fail_handoff BEFORE INSERT ON thread_source_links "
            "BEGIN SELECT injected_failure(); END"
        )
    with pytest.raises(OperationalError, match="injected_failure"):
        apply(store, source, "migrate", create=False)
    assert store.get_thread("thread") == before
    assert store.get_meta("forge_issue:thread") == "7"
