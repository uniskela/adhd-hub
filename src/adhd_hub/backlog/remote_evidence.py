"""Compare a fresh forge read with the exact delta approved for a single write."""

from __future__ import annotations

from collections import Counter

from adhd_hub.backlog.scanner import _login, _remote_id, digest
from adhd_hub.backlog.snapshots import Snapshot, _event_name

# Fields a forge derives from an approved mutation. All other issue fields must be stable.
_CHANGED_FIELDS = {
    "label": {"labels"},
    "unlabel": {"labels"},
    "comment": {"comments"},
    "undo_comment": {"comments"},
    "close": {"state", "state_reason", "closed_at", "closed_by"},
    "reopen": {"state", "state_reason", "closed_at", "closed_by"},
}
_EVENT_NAMES = {
    "label": {"label", "labeled"},
    "unlabel": {"label", "unlabeled"},
    "close": {"close", "closed"},
    "reopen": {"reopen", "reopened"},
}
# Exact planning statuses verified with FBM's close and reopen payloads.
_GITHUB_STATUS = {
    2: {"category": "backlog", "id": 2, "name": "Backlog"},
    3: {"category": "planned", "id": 3, "name": "Todo"},
    4: {"category": "started", "id": 4, "name": "In progress"},
    6: {"category": "not_planned", "id": 6, "name": "Not planned"},
}
_GITHUB_OPEN = {"backlog", "planned", "started"}


def _attributed(row, account, *, require_id):
    user = row.get("actor") or row.get("user")
    if not isinstance(user, dict) or _login({"user": user}) != account["login"]:
        return False
    account_id = _remote_id(user.get("id"))
    return account_id == account["id"] or (not require_id and account_id is None)


def _stable_issue(snapshot, ignored, step):
    fields = {key: value for key, value in snapshot.raw.items() if key not in ignored}
    milestone = fields.get("milestone")
    if step in {"close", "reopen"} and isinstance(milestone, dict):
        # Closing or reopening can update aggregate milestone counters on the forge.
        fields["milestone"] = {
            key: value
            for key, value in milestone.items()
            if key not in {"open_issues", "closed_issues", "updated_at"}
        }
    return fields


def _github_state_step(before, step):
    return before.issue.identity.provider == "github" and step in {"close", "reopen"}


def github_status(raw):
    if "status" not in raw:
        return "absent"
    value = raw["status"]
    if value is None:
        return "null"
    if isinstance(value, dict) and type(value.get("id")) is int:
        expected = _GITHUB_STATUS.get(value["id"])
        if expected == value:
            return expected["category"]
    return "unsupported"


def github_status_allows(status, state):
    allowed = _GITHUB_OPEN if state == "open" else {"not_planned"}
    return status in allowed


def _github_status_changed(before, after):
    return ("status" in before.raw) != ("status" in after.raw) or (
        digest(before.raw.get("status")) != digest(after.raw.get("status"))
    )


def _github_status_matches(before, after, step):
    left, right = github_status(before.raw), github_status(after.raw)
    if left == "absent":
        # Retain readback of legacy writes with exact absence on both sides.
        return left == right
    if step == "close":
        return left in _GITHUB_OPEN and right == "not_planned"
    return left == "not_planned" and right == "backlog"


def _other_issue_changes(before, after, step):
    ignored = {"updated_at"} | _CHANGED_FIELDS[step]
    if _github_state_step(before, step):
        ignored.add("status")
    elif before.issue.identity.provider == "github" and _github_status_changed(before, after):
        return True
    return _stable_issue(before, ignored, step) != _stable_issue(after, ignored, step)


def has_conflicting_changes(before, after, step, entry, actor):
    """Identify independent changes in complete evidence without inferring delivery."""
    if not after.complete or before.issue.identity != after.issue.identity:
        return False
    if _other_issue_changes(before, after, step):
        return True
    comments = {row["id"]: row for row in after.comments}
    if any(comments.get(row["id"]) != row for row in before.comments):
        return True
    if step in {"close", "reopen", "label", "unlabel"} and before.comments != after.comments:
        return True
    if step in {"comment", "undo_comment"}:
        old_ids = {row["id"] for row in before.comments}
        added = [row for key, row in comments.items() if key not in old_ids]
        if len(added) > 1 or any(
            row.get("body") != entry["comment"]
            or (_login(row) and not _attributed(row, actor, require_id=False))
            for row in added
        ):
            return True
    if step in {"label", "unlabel"}:
        def unrelated_labels(snapshot):
            rows = snapshot.raw.get("labels", [])
            if not isinstance(rows, list):
                return None
            return Counter(
                digest(row)
                for row in rows
                if not isinstance(row, dict)
                or (row.get("name"), row.get("id")) != (entry["label"], entry["label_id"])
            )

        if unrelated_labels(before) != unrelated_labels(after):
            return True
    old = Counter(digest(row) for row in before.timeline)
    for event in after.timeline:
        key = digest(event)
        if old[key]:
            old[key] -= 1
            continue
        user = event.get("actor") or event.get("user")
        if (
            _event_name(event) not in _EVENT_NAMES.get(step, set())
            or isinstance(user, dict)
            and _login({"user": user}) not in (None, "", actor["login"])
        ):
            return True
    return bool(+old)


def same_source(before: Snapshot, after: Snapshot) -> bool:
    # The version and fetch timestamp belong to Hub, not the remote issue.
    return (
        before.complete
        and after.complete
        and before.repository_id == after.repository_id
        and before.issue.identity == after.issue.identity
        and before.raw == after.raw
        and (before.issue.identity.provider != "github" or not _github_status_changed(before, after))
        and before.comments == after.comments
        and before.timeline == after.timeline
    )


def matches_write(before, after, step, entry, actor, *, acknowledged):
    if not after.complete or (before.repository_id, before.issue.identity) != (
        after.repository_id,
        after.issue.identity,
    ):
        return False
    if _other_issue_changes(before, after, step):
        return False
    if _github_state_step(before, step) and not _github_status_matches(before, after, step):
        return False

    if step in {"close", "reopen"}:
        state = "closed" if step == "close" else "open"
        if after.issue.state != state or before.issue.state == state:
            return False
        if (
            step == "close"
            and entry["close_reason"]
            and (after.raw.get("state_reason") != entry["close_reason"])
        ):
            return False

    if step in {"label", "unlabel"}:
        left, right = before.raw.get("labels", []), after.raw.get("labels", [])
        label = entry["label"]
        target = right if step == "label" else left
        matching = [row for row in target if isinstance(row, dict) and row.get("name") == label]
        if len(matching) != 1 or matching[0].get("id") != entry["label_id"]:
            return False
        if step == "unlabel":
            left, right = right, left
        if Counter(digest(row) for row in [*left, matching[0]]) != Counter(
            digest(row) for row in right
        ):
            return False

    added = []
    if step in {"comment", "undo_comment"}:
        old = {str(row["id"]): row for row in before.comments}
        new = {str(row["id"]): row for row in after.comments}
        if any(new.get(key) != row for key, row in old.items()):
            return False
        added = [row for key, row in new.items() if key not in old]
        if (
            len(added) != 1
            or added[0].get("body") != entry["comment"]
            or not _attributed(added[0], actor, require_id=not acknowledged)
        ):
            return False
    elif before.comments != after.comments:
        return False

    # Compare complete recorded timeline entries. Some providers omit mutation events.
    old_timeline = Counter(digest(row) for row in before.timeline)
    new_timeline = Counter(digest(row) for row in after.timeline)
    if old_timeline - new_timeline:
        return False
    supplied = new_timeline - old_timeline
    additions = [row for row in after.timeline if supplied[digest(row)]]
    if len(additions) > 1:
        return False
    if additions:
        event = additions[0]
        if _event_name(event) not in _EVENT_NAMES.get(step, set()) or not _attributed(
            event,
            actor,
            require_id=not acknowledged,
        ):
            return False
        detail = event.get("label")
        if (
            step in {"label", "unlabel"}
            and isinstance(detail, dict)
            and (detail.get("name") != entry["label"])
        ):
            return False
    # A lost state-write response needs a forge event attributable to this account.
    # A matching target state alone may have been set by someone else.
    return bool(acknowledged or added or additions)
