"""Replay the issue-detail shapes observed on a disposable Gitea 1.22.6."""

import json
from pathlib import Path

import httpx
import pytest
from test_backlog import config, issue, summary

from adhd_hub.backlog.scanner import ForgeReader, issue_data, scan_repository
from adhd_hub.backlog.snapshots import capture_snapshot

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/backlog/gitea-1.22.6-detail.json").read_text()
)


def _json(payload, *, headers=None):
    return httpx.Response(
        200,
        content=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
    )


def _read(count, *, comment_pages=None, timeline_pages=None, provider="gitea"):
    cfg = config(provider)
    original = issue(1, comments=count)
    scan = summary(cfg).model_copy(update={"repository_id": "53"})
    items = []
    comment = FIXTURE["comment"]
    comments = [
        {**comment, "id": number, "body": f"Synthetic comment {number}"}
        for number in range(1, count + 1)
    ]
    timeline = [{**entry, "type": "comment"} for entry in comments]

    def handle(request):
        assert request.method == "GET"
        path = request.url.path
        if path.endswith("/repos/Demo/Board"):
            return _json({"id": 53, "full_name": "demo/board", "private": False})
        if path.endswith("/issues"):
            return _json([original])
        if path.endswith("/issues/1"):
            return _json(original)
        resource = path.rsplit("/", 1)[-1]
        page = int(request.url.params["page"])
        items.append((resource, page))
        if resource == "comments":
            return comment_pages[page] if comment_pages is not None else _json(comments)
        assert resource == "timeline"
        if timeline_pages is not None:
            return timeline_pages[page]
        return _json(timeline[(page - 1) * 50 : page * 50] or FIXTURE["empty_timeline"])

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        reader = ForgeReader(cfg, client, lambda: False)
        approved, _ = issue_data(original, cfg, scan.repository)
        snapshot = capture_snapshot(reader, scan, 1, approved.source_revision)
        scan_result = scan_repository(ForgeReader(cfg, client, lambda: False), scan, lambda _: None)
    return snapshot, items, scan_result.items[0]


@pytest.mark.parametrize("count", [0, 49, 50, 51, 149, 150, 151, 225])
def test_gitea_full_comment_collection_and_nullable_timeline(count):
    snapshot, requests, row = _read(count)
    assert snapshot.complete
    assert [comment["id"] for comment in snapshot.comments] == list(range(1, count + 1))
    assert snapshot.timeline == []
    assert ("comments", 2) not in requests
    # A full third page without a next link still needs a terminal probe.
    assert ("incomplete_read" in row.protection_flags) == (count >= 150)


@pytest.mark.parametrize(
    ("provider", "malformed"),
    [("github", None), ("gitea", "null"), ("gitea", {}), ("gitea", [None])],
)
def test_only_gitea_timeline_accepts_json_null(provider, malformed):
    snapshot, _, row = _read(0, provider=provider, timeline_pages={1: _json(malformed)})
    assert not snapshot.complete
    assert "incomplete_read" in row.protection_flags


def test_gitea_null_timeline_cannot_advertise_more_pages():
    snapshot, _, row = _read(
        0,
        timeline_pages={1: _json(None, headers={"Link": '<https://ignored.test>; rel="next"'})},
    )
    assert not snapshot.complete
    assert "incomplete_read" in row.protection_flags


@pytest.mark.parametrize("malformed", [None, {"comments": []}, [None]])
def test_gitea_comments_still_require_a_valid_array(malformed):
    snapshot, _, row = _read(
        1,
        comment_pages={1: _json(malformed)},
        timeline_pages={1: _json([])},
    )
    assert not snapshot.complete
    assert "incomplete_read" in row.protection_flags


def test_full_unpaginated_page_needs_independent_count_confirmation():
    comments = [{"id": number, "body": "text"} for number in range(1, 52)]
    snapshot, _, row = _read(
        52,
        comment_pages={1: _json(comments), 2: _json(comments)},
        timeline_pages={1: _json([])},
    )
    assert not snapshot.complete
    assert "incomplete_read" in row.protection_flags


@pytest.mark.parametrize("repeat_id", [1, "1", 50])
def test_repeated_or_inconsistent_pages_do_not_prove_completeness(repeat_id):
    comments = [{"id": number, "body": "text"} for number in range(1, 51)]
    snapshot, _, row = _read(
        51,
        comment_pages={1: _json(comments), 2: _json([{"id": repeat_id, "body": "different"}])},
        timeline_pages={1: _json([])},
    )
    assert not snapshot.complete
    assert len(snapshot.comments) == 50
    assert "incomplete_read" in row.protection_flags


def test_gitea_paginated_comment_collections_remain_supported():
    comments = [
        {"id": number, "body": "text", "user": {"login": "agent"}} for number in range(1, 52)
    ]
    snapshot, requests, row = _read(
        51,
        comment_pages={1: _json(comments[:50]), 2: _json(comments[50:])},
        timeline_pages={1: _json([])},
    )
    assert snapshot.complete
    assert snapshot.comments == comments
    assert ("comments", 2) in requests
    assert "incomplete_read" not in row.protection_flags


def test_unpaginated_gitea_collection_cannot_exceed_snapshot_limit():
    snapshot, requests, row = _read(2001, timeline_pages={1: _json([])})
    assert not snapshot.complete
    assert len(snapshot.comments) <= 2000
    assert ("comments", 2) not in requests
    assert "incomplete_read" in row.protection_flags


def test_gitea_repeated_full_page_cannot_replace_a_missing_page():
    comments = [{"id": number, "body": "text"} for number in range(1, 51)]
    snapshot, requests, row = _read(
        100,
        comment_pages={1: _json(comments), 2: _json(comments)},
        timeline_pages={1: _json([])},
    )
    assert not snapshot.complete
    assert snapshot.comments == comments
    assert ("comments", 2) in requests
    assert "incomplete_read" in row.protection_flags


def test_gitea_full_collection_with_next_link_fails_closed():
    comments = [{"id": number, "body": "text"} for number in range(1, 52)]
    snapshot, _, row = _read(
        51,
        comment_pages={1: _json(comments, headers={"Link": '<https://ignored.test>; rel="next"'})},
        timeline_pages={1: _json([])},
    )
    assert not snapshot.complete
    assert "incomplete_read" in row.protection_flags
