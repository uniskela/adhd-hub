from __future__ import annotations

from contextlib import closing
from sqlite3 import IntegrityError, connect

import httpx
import pytest
from test_backlog import config, issue, response, summary

from adhd_hub.backlog import snapshots
from adhd_hub.backlog.scanner import ForgeReader, ScanReadError, issue_data


def capture(
    provider="github", *, count=0, pages=None, change=None, after=None, repo_id="53", **issue_fields
):
    cfg = config(provider)
    scan = summary(cfg).model_copy(update={"repository_id": "53"})
    raw_issue = issue(1, comments=count, **issue_fields)
    approved = issue_data(raw_issue, cfg, scan.repository)[0]
    requests = []
    issue_reads = 0
    size, size_param = (100, "per_page") if provider == "github" else (50, "limit")

    def transport(req):
        nonlocal issue_reads
        assert req.method == "GET"
        assert req.url.host == ("api.github.com" if provider == "github" else "git.test")
        path = req.url.path
        if path.endswith("/Board"):
            return response({"id": repo_id, "full_name": "demo/board", "private": False})
        if path.endswith("/issues/1"):
            issue_reads += 1
            return response(
                {**raw_issue, **(change or {}), **((after or {}) if issue_reads > 1 else {})}
            )
        page = int(req.url.params["page"])
        assert req.url.params[size_param] == str(size)
        requests.append((path.rsplit("/", 1)[-1], page))
        if path.endswith("/timeline"):
            return response(
                [
                    {"event": "commented", "id": 1, "body": "already captured by comments"},
                    {"event": "labeled", "label": {"name": "reviewed"}},
                ]
            )
        assert path.endswith("/comments")
        if pages and page in pages:
            return pages[page]
        rows = [
            {
                "id": n,
                "body": f"Comment {n}",
                "user": {"login": "someone"},
                "author_association": "CONTRIBUTOR",
                "created_at": "2026-06-01T00:00:00Z",
                "updated_at": "2026-06-01T00:00:00Z",
                "html_url": f"https://example.test/issue/1#comment-{n}",
            }
            for n in range((page - 1) * size + 1, min(page * size, count) + 1)
        ]
        headers = (
            {"Link": '<https://foreign.invalid/ignored>; rel="next"'} if page * size < count else {}
        )
        return response(rows, headers=headers)

    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        reader = ForgeReader(cfg, client, lambda: False)
        reader.detail_requests = 100
        result = snapshots.capture_snapshot(reader, scan, 1, approved.source_revision)
    return result, requests


@pytest.mark.parametrize("provider", ["github", "gitea"])
def test_snapshot_captures_full_body_and_comments_beyond_scan_budget(provider):
    body = "<p>Issue body</p>\n" * 3000
    snapshot, requests = capture(provider, count=351, body=body, author_association="OWNER")
    assert snapshot.complete
    assert snapshot.raw["body"] == body
    assert snapshot.raw["author_association"] == "OWNER"
    assert snapshot.issue.comment_count == 351
    assert [entry["id"] for entry in snapshot.comments] == list(range(1, 352))
    assert snapshot.comments[-1]["body"] == "Comment 351"
    assert snapshot.comments[-1]["author_association"] == "CONTRIBUTOR"
    assert snapshot.timeline == [{"event": "labeled", "label": {"name": "reviewed"}}]
    assert ("comments", 4) in requests


def test_snapshot_records_incomplete_read_on_failed_page():
    snapshot, requests = capture(count=120, pages={2: httpx.Response(500, text="private error")})
    assert not snapshot.complete
    assert len(snapshot.comments) == 100
    assert snapshot.issue.comment_count == 120
    assert ("comments", 2) in requests
    assert "private error" not in snapshot.model_dump_json()


@pytest.mark.parametrize(
    ("change", "after", "repo_id"),
    [
        ({"id": 999}, None, "53"),
        ({"number": 2}, None, "53"),
        (None, {"comments": 1}, "53"),
        (None, None, "54"),
    ],
)
def test_snapshot_rejects_repository_or_issue_changes(change, after, repo_id):
    with pytest.raises(ScanReadError):
        capture(change=change, after=after, repo_id=repo_id)


def test_snapshot_rejects_duplicate_comment_id_as_incomplete():
    page = response([{"id": 1, "body": "same"}, {"id": 1, "body": "different"}])
    snapshot, _ = capture(count=2, pages={1: page})
    assert not snapshot.complete
    assert len(snapshot.comments) == 1


@pytest.mark.parametrize("kind", ["issue", "comment", "count"])
def test_snapshot_marks_capped_source_incomplete(kind):
    body = "é" * 524_289
    if kind == "issue":
        snapshot, _ = capture(body=body)
        assert snapshot.raw.get("body") != body
    elif kind == "comment":
        snapshot, _ = capture(count=1, pages={1: response([{"id": 1, "body": body}])})
        assert snapshot.comments == []
    else:
        snapshot, _ = capture(count=2001)
        assert len(snapshot.comments) == 2000
    assert not snapshot.complete


@pytest.mark.parametrize("tamper", ["delete", "identity", "position", "complete", "content"])
def test_snapshot_is_idempotent_and_load_detects_corruption(tmp_path, tamper):
    path = tmp_path / "hub.db"
    snapshot, _ = capture(count=2)
    again, _ = capture(count=2)
    assert again.snapshot_id == snapshot.snapshot_id
    with closing(connect(path)) as conn, conn:
        conn.execute("PRAGMA foreign_keys=ON")
        snapshots.init_snapshots(conn)
        snapshots.save_snapshot(conn, snapshot)
        snapshots.save_snapshot(conn, again)
        assert conn.execute("SELECT COUNT(*) FROM forge_issue_snapshots").fetchone()[0] == 1

    with closing(connect(path)) as conn, conn:
        assert snapshots.load_snapshot(conn, snapshot.snapshot_id) == snapshot
        assert snapshots.load_snapshot(conn, "unknown") is None
        if tamper == "delete":
            conn.execute("DELETE FROM forge_issue_snapshot_comments WHERE remote_id = '1'")
        elif tamper == "identity":
            conn.execute(
                "UPDATE forge_issue_snapshot_comments SET remote_id = '3' WHERE remote_id = '1'"
            )
        elif tamper == "position":
            conn.execute(
                "UPDATE forge_issue_snapshot_comments SET position = 7 WHERE remote_id = '1'"
            )
        elif tamper == "complete":
            conn.execute("UPDATE forge_issue_snapshots SET complete = 0")
        else:
            conn.execute(
                "UPDATE forge_issue_snapshots SET raw = json_set(raw, '$.body', 'changed')"
            )
        with pytest.raises(ScanReadError, match="snapshot_corrupt"):
            snapshots.load_snapshot(conn, snapshot.snapshot_id)


def test_failed_comment_insert_rolls_back_only_the_snapshot():
    snapshot, _ = capture(count=2)
    with closing(connect(":memory:")) as conn, conn:
        snapshots.init_snapshots(conn)
        conn.executescript("""
            CREATE TABLE caller_state (value TEXT);
            CREATE TRIGGER shared_db_error BEFORE INSERT ON forge_issue_snapshot_comments
            WHEN NEW.position = 1 BEGIN SELECT RAISE(ABORT, 'injected'); END;
        """)
        conn.execute("INSERT INTO caller_state VALUES ('unchanged')")
        with pytest.raises(IntegrityError, match="injected"):
            snapshots.save_snapshot(conn, snapshot)
        assert snapshots.load_snapshot(conn, snapshot.snapshot_id) is None
        assert conn.execute("SELECT COUNT(*) FROM forge_issue_snapshot_comments").fetchone()[0] == 0
        assert conn.execute("SELECT value FROM caller_state").fetchone()[0] == "unchanged"
