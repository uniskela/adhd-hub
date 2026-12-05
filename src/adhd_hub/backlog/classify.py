from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from heapq import nsmallest
from itertools import combinations

from adhd_hub.backlog.models import (
    PROTECTED_LABELS,
    BacklogPolicy,
    ClusterDestination,
    Disposition,
    ExistingThread,
    IssueKind,
    NewThread,
    ProtectionFlag,
    Recommendation,
    RecommendationItem,
    Relationship,
    ScanItem,
)
from adhd_hub.backlog.scanner import digest, handoff_prefix
from adhd_hub.models import Thread
from adhd_hub.overlap import OverlapScorer, jaccard, normalize_goal, tokenize

SAFE_DISPOSITIONS = {Disposition.skip, Disposition.mirror, Disposition.reference}
HANDOFF = {
    IssueKind.review_checkpoint,
    IssueKind.implementation_checkpoint,
    IssueKind.continuity_handoff,
}
CHECKPOINTS = HANDOFF - {IssueKind.continuity_handoff}
_FUZZY_THREAD_LIMIT = 500
_VERSION = re.compile(r"^v?\d+\.\d+(?:\.\d+)?:\s*", re.IGNORECASE)
_REVIEW = re.compile(
    r"\b(?:ready for review|review (?:package|complete|checkpoint|round)|corrections?|r\d+)\b",
    re.IGNORECASE,
)
_IMPLEMENTATION = re.compile(
    r"\b(?:implementation|stage \d+|step \d+[a-z]?|poc ready)\b", re.IGNORECASE
)
_TRACKER = re.compile(r"\b(?:tracker|roadmap|umbrella)\b|^track\b|\b(?:migration|rollout) plan\b")
_SECURITY = re.compile(r"\b(?:cve|disclosure|vulnerabilit\w*|auth hardening|security)\b")
_RELEASE_VERSION = re.compile(r"\bv?\d+\.\d+")
_FINISHED = re.compile(r"\b(?:shipped|resolved|completed|implementation complete)\b")
_SERIES = re.compile(r"^(p\d+|(?:[\w-]+ )?finding #?\d+|isolated coordinator)\b")
_TAIL = re.compile(r"\s*\([^()]*\)\s*$")
_PUBLIC_KINDS = {
    IssueKind.security,
    IssueKind.public_bug,
    IssueKind.feature_request,
    IssueKind.canonical_tracker,
    IssueKind.release,
}


def _kind(item: ScanItem, title: str, labels: set[str], cited: int) -> IssueKind:
    if "security" in labels or _SECURITY.search(title) or item.security_mention:
        return IssueKind.security
    if "bug" in labels or re.match(r"^bug\s*:", title):
        return IssueKind.public_bug
    release_title = bool(re.search(r"\brelease\b", title))
    if (
        {"feature", "enhancement", "feature request"} & labels
        or (_VERSION.match(title) and not release_title)
        or re.match(r"^(?:feature(?: request)?|enhancement)\s*:", title)
    ):
        return IssueKind.feature_request
    if {"release", "release-please"} & labels or (release_title and _RELEASE_VERSION.search(title)):
        return IssueKind.release
    if (
        "tracker" in labels
        or _TRACKER.search(title)
        or item.tracked_tasks
        or cited >= 3
        or (ProtectionFlag.pinned in item.protection_flags)
    ):
        return IssueKind.canonical_tracker
    if (
        item.inbox_match
        and item.structured.model_dump(exclude_defaults=True)
        and item.author_role == "trusted"
        and (ProtectionFlag.external_participants not in item.protection_flags)
    ):
        if _REVIEW.search(title):
            return IssueKind.review_checkpoint
        if _IMPLEMENTATION.search(title):
            return IssueKind.implementation_checkpoint
        return IssueKind.continuity_handoff
    return IssueKind.unknown


def _stem(title: str, policy: BacklogPolicy | None) -> str:
    prefix = handoff_prefix(title, policy) or handoff_prefix(title, None)
    normalized = _TAIL.sub("", _VERSION.sub("", title.removeprefix(prefix).casefold().strip()))
    normalized = _REVIEW.sub("", normalized)
    normalized = re.sub(
        r"\b(?:implementation (?=stage|step)|stage \d+|step \d+[a-z]?|poc ready)\b", "", normalized
    )
    return re.sub(r"[^\w#]+", " ", normalized).strip()


def _protect(item: ScanItem, now: datetime, cited: int, policy: BacklogPolicy | None = None):
    builtin_prefix = handoff_prefix(item.title, None)
    title = item.title.removeprefix(builtin_prefix).strip().casefold()
    labels = {label.casefold() for label in item.labels}
    item.kind = _kind(item, title, labels, cited)
    if policy and item.kind not in _PUBLIC_KINDS:
        prefix = handoff_prefix(item.title, policy)
        if prefix and prefix != builtin_prefix:
            title = item.title.removeprefix(prefix).strip().casefold()
            item.kind = _kind(item, title, labels, cited)
    flags = set(item.protection_flags)
    if item.kind in _PUBLIC_KINDS:
        flags.add(ProtectionFlag(item.kind.value))
    protection = policy.protect if policy else None
    protected_labels = set(PROTECTED_LABELS)
    if protection:
        protected_labels.update(label.casefold() for label in protection.labels)
        if item.identity.number in protection.issues:
            flags.add(ProtectionFlag.protected_issue)
    if labels & protected_labels:
        flags.add(ProtectionFlag.protected_label)
    if item.source_conflict:
        flags.add(ProtectionFlag.source_conflict)
    recent_days = protection.recent_activity_days if protection else 7
    stale_days = protection.stale_days if protection else 90
    if item.updated_at and now - item.updated_at <= timedelta(days=recent_days):
        flags.add(ProtectionFlag.recently_active)
    item.protection_flags = sorted(flags)
    item.stale = bool(item.updated_at and now - item.updated_at >= timedelta(days=stale_days))
    # Review-complete is a checkpoint marker, not evidence the outcome shipped.
    item.completed = item.state == "closed" or bool(_FINISHED.search(title))


def _thread_candidates(
    item: ScanItem,
    scorer: OverlapScorer,
    exact_by_goal: dict[str, str],
) -> tuple[list[str], str | None]:
    query = item.structured.goal or item.title
    if not query.strip():
        return [], None
    result = scorer.check(query)
    exact = exact_by_goal.get(item.goal_key) if item.goal_key else None
    candidates = [hit.thread.id for hit in result.hits if hit.thread.id != exact]
    return (([exact] if exact else []) + candidates)[:5], exact


class _Groups:
    def __init__(self, numbers):
        self.parents = {number: number for number in numbers}

    def root(self, number):
        while self.parents[number] != number:
            self.parents[number] = self.parents[self.parents[number]]
            number = self.parents[number]
        return number

    def union(self, left, right):
        first, second = self.root(left), self.root(right)
        if first > second:
            first, second = second, first
        self.parents[second] = first
        return first


def classify(
    items: list[ScanItem],
    *,
    now: datetime,
    local_threads: list[Thread] | None = None,
    policy: BacklogPolicy | None = None,
    check_cancelled: Callable[[], None] | None = None,
) -> list[RecommendationItem]:
    by_number = {}
    repositories = set()
    for item in items:
        if check_cancelled:
            check_cancelled()
        identity = item.identity
        by_number[identity.number] = item.model_copy(deep=True)
        repositories.add((identity.provider, identity.host, identity.owner, identity.repo))
    if len(repositories) > 1:
        raise ValueError("mixed_scan_repositories")
    numbers = sorted(by_number)
    cited = Counter()
    for number, item in by_number.items():
        if check_cancelled:
            check_cancelled()
        cited.update(ref for ref in item.references if ref != number)
    stems = {}
    keys = {}
    tokens = {}
    goals = {}
    refs = {}
    token_counts = {}
    size_bounds = {}
    consolidation = _Groups(numbers)
    workstreams = _Groups(numbers)
    relationship = {}
    evidence = {}
    related = set()
    goal_groups = {}
    for n in numbers:
        if check_cancelled:
            check_cancelled()
        item = by_number[n]
        _protect(item, now, cited[n], policy)
        stems[n] = _stem(item.title, policy)
        key = _SERIES.match(stems[n])
        keys[n] = key[0] if key else None
        tokens[n] = tokenize(stems[n])
        count = token_counts[n] = len(tokens[n])
        size_bounds[n] = ((3 * count + 4) // 5, (5 * count) // 3)
        goals[n] = item.goal_key
        refs[n] = set(item.references)
        if goals[n] and by_number[n].kind in HANDOFF:
            first = goal_groups.setdefault(goals[n], n)
            consolidation.union(first, n)
            if n != first:
                for member in (first, n):
                    relationship[member] = Relationship.same_outcome
                    evidence[member] = ["goal_exact_match"]

    cluster_goals = {consolidation.root(n): goals[n] for n in numbers}
    for index, (left, right) in enumerate(combinations(numbers, 2)):
        if check_cancelled and index % 16 == 0:
            check_cancelled()
        a, b = by_number[left], by_number[right]
        reference = right in refs[left] or left in refs[right]
        same_key = keys[left] is not None and keys[left] == keys[right]
        score = 0.0
        if not (reference or same_key):
            lower, upper = size_bounds[left]
            # Even complete containment cannot pass 0.6 outside these bounds.
            if not lower or not lower <= token_counts[right] <= upper:
                continue
            score = jaccard(tokens[left], tokens[right])
            if score < 0.6:
                continue
        left_root, right_root = consolidation.root(left), consolidation.root(right)
        left_goal, right_goal = cluster_goals[left_root], cluster_goals[right_root]
        if (
            a.kind in HANDOFF
            and b.kind in HANDOFF
            and (a.kind in CHECKPOINTS or b.kind in CHECKPOINTS)
            and stems[left]
            and stems[left] == stems[right]
            and (not left_goal or not right_goal or left_goal == right_goal)
        ):
            root = consolidation.union(left, right)
            cluster_goals[root] = left_goal or right_goal
            for number in (left, right):
                if by_number[number].kind in CHECKPOINTS and number not in relationship:
                    relationship[number] = Relationship.checkpoint_of
                    evidence[number] = ["title_series_match", "checkpoint_marker"]
        elif left_root != right_root:
            workstreams.union(left, right)
            related.update((left, right))
            if left not in evidence or right not in evidence:
                reason = (
                    "reference_edge"
                    if reference
                    else f"series:{keys[left]}"
                    if same_key
                    else f"token_overlap={score:.2f}"
                )
                evidence.setdefault(left, [reason])
                evidence.setdefault(right, [reason])

    groups = {}
    for number in numbers:
        if check_cancelled:
            check_cancelled()
        root = consolidation.root(number)
        groups.setdefault(root, []).append(number)
        if root != number:
            workstreams.union(root, number)
    threads = local_threads or []
    exact_by_goal = {}
    for thread in threads:
        if check_cancelled:
            check_cancelled()
        goal = normalize_goal(thread.goal)
        if goal:
            key = digest(goal)
            exact_by_goal[key] = min(exact_by_goal.get(key, thread.id), thread.id)

    def recency(thread):
        if check_cancelled:
            check_cancelled()
        return -thread.updated_at.timestamp(), thread.id

    fuzzy_threads = nsmallest(_FUZZY_THREAD_LIMIT, threads, key=recency)
    scorer = OverlapScorer(fuzzy_threads, check_cancelled)
    recommended = {}
    for group, members in groups.items():
        if check_cancelled:
            check_cancelled()
        holder = max(
            members,
            key=lambda n: (
                not by_number[n].protection_flags and not by_number[n].linked_thread_id,
                by_number[n].kind not in CHECKPOINTS,
                by_number[n].updated_at.timestamp() if by_number[n].updated_at else 0,
                n,
            ),
        )
        goal_member = holder if goals[holder] else next((n for n in members if goals[n]), holder)
        candidates, exact = _thread_candidates(by_number[goal_member], scorer, exact_by_goal)
        cluster_key = holder if len(members) > 1 else None
        group_related = any(n in related for n in members)
        for n in members:
            if check_cancelled:
                check_cancelled()
            item = by_number[n]
            relation = relationship.get(
                n,
                Relationship.related_workstream
                if group_related
                else Relationship.distinct
                if goals[n] and item.kind in HANDOFF
                else Relationship.uncertain,
            )
            reasons = list(evidence.get(n, []))
            disposition = Disposition.skip
            destination = None
            if item.protection_flags:
                if policy:
                    disposition = policy.protect.protected_default
                if disposition == Disposition.reference and exact:
                    destination = ExistingThread(kind="existing_thread", thread_id=exact)
                reasons.append("protected")
            elif item.linked_thread_id:
                reasons.append("already_mirrored")
            elif cluster_key:
                disposition = Disposition.consolidate
                destination = (
                    ExistingThread(kind="existing_thread", thread_id=exact)
                    if exact
                    else NewThread(kind="new_thread")
                    if n == holder
                    else ClusterDestination(kind="cluster", issue_number=holder)
                )
            elif exact and item.kind in HANDOFF:
                disposition = Disposition.consolidate
                destination = ExistingThread(kind="existing_thread", thread_id=exact)
                relation = Relationship.same_outcome
                reasons.append("thread_goal_exact_match")
            elif group_related:
                disposition = Disposition.reference
            elif item.kind in HANDOFF:
                disposition = (
                    policy.default_disposition
                    if policy and policy.default_disposition is not None
                    else Disposition.migrate
                )
                if disposition != Disposition.skip:
                    destination = NewThread(kind="new_thread")
            else:
                reasons.append("insufficient_evidence")
            if policy and disposition not in policy.modes_allowed:
                disposition = Disposition.skip
                destination = None
            if item.completed:
                reasons.append("possibly_completed")
            if item.stale:
                reasons.append("stale_activity")
            recommended[n] = RecommendationItem(
                issue=item,
                deterministic=Recommendation(
                    disposition=disposition,
                    destination=destination,
                    relationship=relation,
                    evidence=reasons,
                    cluster_key=cluster_key,
                    workstream_key=workstreams.root(group) if group_related else None,
                    candidate_thread_ids=candidates,
                ),
            )
    return [recommended[n] for n in numbers]
