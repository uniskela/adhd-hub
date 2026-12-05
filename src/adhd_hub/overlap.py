from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path

from adhd_hub.models import OverlapHit, OverlapResult, Project, Thread, ThreadStatus
from adhd_hub.work_identity import WorkSource, resolve_work_source

_STOP = {
    "the",
    "and",
    "for",
    "with",
    "that",
    "this",
    "from",
    "have",
    "will",
    "just",
    "into",
    "about",
    "your",
    "what",
    "when",
    "where",
    "which",
    "while",
    "there",
    "their",
    "then",
    "than",
    "them",
    "they",
    "been",
    "were",
    "was",
    "are",
    "but",
    "not",
    "you",
    "all",
    "can",
    "her",
    "his",
    "she",
    "him",
    "our",
    "out",
    "get",
    "got",
    "has",
    "had",
    "how",
    "who",
    "why",
    "any",
    "few",
    "more",
    "most",
    "other",
    "some",
    "such",
    "only",
    "own",
    "same",
    "too",
    "very",
    "also",
    "like",
    "need",
    "want",
    "make",
    "made",
    "using",
    "use",
    "used",
}


def tokenize(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9\-_/]{2,}", text.lower())
    return {w for w in words if w not in _STOP}


def normalize_goal(text: str | None) -> str:
    """Compare outcome identity without dropping punctuation, order or negation."""
    return " ".join(unicodedata.normalize("NFC", text or "").casefold().split())


def merge_blocked_reason(
    source: Thread,
    target: Thread,
    source_project: Project | None,
    target_project: Project | None,
    *,
    has_source_links: bool = False,
) -> str | None:
    """Shared non-destructive policy for thread merges."""
    if has_source_links:
        return "forge_authoritative"
    if source.id == target.id:
        return "same_thread"
    if source.merged_into or target.merged_into:
        return "already_merged"
    unfinished = {ThreadStatus.open, ThreadStatus.blocked}
    if source.status not in unfinished or target.status not in unfinished:
        return "unfinished_required"
    if not source.project_slug or source.project_slug != target.project_slug:
        return "different_projects"
    source_goal = normalize_goal(source.goal)
    target_goal = normalize_goal(target.goal)
    if not source_goal or not target_goal:
        return "goal_required"
    if source_goal != target_goal:
        return "distinct_outcomes"
    for thread, project in ((source, source_project), (target, target_project)):
        if resolve_work_source(project, thread) != WorkSource.local or any(
            (
                thread.external_provider,
                thread.external_host,
                thread.external_owner,
                thread.external_repo,
                thread.external_issue_number is not None,
                thread.external_updated_at,
                thread.external_fingerprint,
                thread.external_labels,
                thread.source_issue_url,
                thread.source_imported_at,
                thread.source_content_hash,
                thread.source_snapshot,
                thread.source_sync_state,
                thread.source_conflicts,
                thread.source_title_derived,
                thread.origin in {"forge-import", "forge-inbox"},
            )
        ):
            return "forge_authoritative"
    return None


def jaccard(a: AbstractSet[str], b: AbstractSet[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def _path_tokens(workspace_path: str | None) -> frozenset[str]:
    if not workspace_path:
        return frozenset()
    normalized = workspace_path.replace("\\", "/")
    return frozenset(tokenize(normalized.split("/")[-1]) | tokenize(normalized))


def path_boost(query: str, workspace_path: str | None) -> float:
    return 0.25 * jaccard(tokenize(query), _path_tokens(workspace_path))


@dataclass(frozen=True, slots=True)
class _ScoringThread:
    thread: Thread
    tokens: frozenset[str]
    goal: str
    title: str
    slug: str
    normalized_goal: str
    workspace_name: str
    path_tokens: frozenset[str]


def _prepare_thread(thread: Thread) -> _ScoringThread:
    blob = " ".join(
        filter(
            None,
            [
                thread.summary,
                thread.goal or "",
                thread.focus or "",
                " ".join(thread.next_steps or []),
                thread.resume_step or "",
                thread.blocked_reason or "",
                thread.project_slug or "",
                thread.workspace_path or "",
                thread.source_tool or "",
            ],
        )
    )
    return _ScoringThread(
        thread=thread,
        tokens=frozenset(tokenize(blob)),
        goal=(thread.goal or "").lower(),
        title=thread.summary.lower(),
        slug=(thread.project_slug or "").lower(),
        normalized_goal=normalize_goal(thread.goal),
        workspace_name=Path(thread.workspace_path).name.lower() if thread.workspace_path else "",
        path_tokens=_path_tokens(thread.workspace_path),
    )


def _score_thread(q_tokens: set[str], q_l: str, thread: _ScoringThread) -> tuple[float, str]:
    score = jaccard(q_tokens, thread.tokens)
    reasons: list[str] = []
    if score > 0:
        reasons.append(f"token_overlap={score:.2f}")

    # Substring / phrase hints — slug helps project routing but should not collapse
    # distinct outcomes inside the same project.
    if thread.goal and thread.goal in q_l:
        score += 0.4
        reasons.append("goal_in_query")
    if thread.title and thread.title in q_l:
        score += 0.25
        reasons.append("title_in_query")
    if thread.slug and thread.slug in q_l:
        score += 0.2
        reasons.append("slug_in_query")
    if thread.workspace_name and thread.workspace_name in q_l:
        score += 0.3
        reasons.append("workspace_name")
    boost = 0.25 * jaccard(q_tokens, thread.path_tokens) if thread.path_tokens else 0.0
    if boost:
        score += boost
        reasons.append(f"path_boost={boost:.2f}")

    # Shared distinctive tokens (length > 4)
    shared = {t for t in (q_tokens & thread.tokens) if len(t) > 4}
    if len(shared) >= 2:
        score += 0.15
        reasons.append(f"shared={','.join(sorted(shared)[:5])}")

    return score, "; ".join(reasons) if reasons else "weak"


def score_thread(query: str, thread: Thread) -> tuple[float, str]:
    return _score_thread(tokenize(query), query.lower(), _prepare_thread(thread))


class OverlapScorer:
    """Reuse scoring inputs for one immutable view of the candidate threads."""

    def __init__(self, threads: list[Thread], check_cancelled: Callable[[], None] | None = None):
        self._threads = []
        self._check_cancelled = check_cancelled
        for thread in threads:
            if check_cancelled:
                check_cancelled()
            self._threads.append(_prepare_thread(thread))

    def check(self, query: str, *, limit: int = 5, min_score: float = 0.08) -> OverlapResult:
        tokens, lower, normalized = tokenize(query), query.lower(), normalize_goal(query)
        scored = []
        for thread in self._threads:
            if self._check_cancelled:
                self._check_cancelled()
            score, reason = _score_thread(tokens, lower, thread)
            if score >= min_score:
                scored.append((round(score, 4), thread, reason))
        scored.sort(key=lambda entry: (-entry[0], entry[1].thread.id))
        hits = []
        for score, thread, reason in scored[:limit]:
            goal = thread.normalized_goal
            if goal and goal == normalized:
                outcome, evidence = "same_outcome", ["goal_exact_match"]
            elif goal:
                outcome, evidence = "related", ["distinct_known_goal"]
            else:
                outcome, evidence = "uncertain", ["no_recorded_goal"]
            hits.append(
                OverlapHit(
                    thread=thread.thread, score=score, reason=reason, outcome=outcome, evidence=evidence
                )
            )
        return OverlapResult(query=query, hits=hits)


def check_overlap(
    query: str,
    threads: list[Thread],
    *,
    limit: int = 5,
    min_score: float = 0.08,
) -> OverlapResult:
    return OverlapScorer(threads).check(query, limit=limit, min_score=min_score)
