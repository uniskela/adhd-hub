from __future__ import annotations

import hashlib
import json
from pathlib import Path
from random import Random

import pytest
from test_backlog import NOW, config, issue

from adhd_hub.backlog.classify import classify
from adhd_hub.backlog.models import BacklogPolicy
from adhd_hub.backlog.scanner import issue_data, repository_for
from adhd_hub.models import Thread
from adhd_hub.overlap import check_overlap

# SHA-256 of the complete serialized results from a1ab560cd8f7cbb679abe74ff47f16c232801eb0.
REFERENCE = Path(__file__).with_name("fixtures") / "backlog" / "classifier-baseline.json"
WORDS = ["alpha", "beta", "gamma", "delta", "epsilon", "zeta", "theta", "kappa", "lambda", "sigma",
         "review", "audit"]


def candidates():
    return [
        Thread(
            id=f"thread-{i:02}",
            summary="Alpha beta gamma review",
            goal="Inspect café report." if i < 2 else None,
            focus="Audit source revisions and approval history",
            project_slug="demo",
            workspace_path=path,
            created_at=NOW,
            updated_at=NOW,
        )
        for i, path in enumerate(("alpha/review", "alpha/review", r"C:\Source\gamma", "", None, "beta"))
    ]


def fixture_rows(case):
    if case in {"edges", "edges-reversed"}:
        data = [
            ("P18 alpha beta", "Inspect café report.", ""),
            ("P18 alpha beta review package", "Inspect cafe\u0301 report.", ""),
            ("P18 alpha beta ready for review", "Ship a distinct outcome.", ""),
            ("P18 xml celery notices", "Preserve another workstream.", ""),
            ("Archive ledger stage 1", "Replay the journal.", ""),
            ("Archive ledger review package", "", "See #5 and #4."),
            ("Quartz cobalt copper", "Read the first snapshot.", ""),
            ("Quartz cobalt copper brass silver", "Read the second snapshot.", ""),
            ("Birch alder spruce maple fir cedar", "Report the third snapshot.", ""),
            ("Birch alder spruce", "Report the fourth snapshot.", ""),
            ("X Y", "", "Compare #12."),
            ("Z U", "", ""),
            ("T Q", "", ""),
            ("Bug: reconciliation alpha beta", "Keep public issue open.", ""),
            ("Alpha beta gamma review", "", ""),
            ("Path demo alpha review", "No matching goal.", ""),
        ]
    elif case == "dense":
        common = "operator recovery journal approval pipeline snapshot replay evidence"
        data = [(f"{common} bundle {n + 100}", f"Verify independent outcome {n}.", "") for n in range(100)]
    else:
        rng = Random(int(case.removeprefix("seed-")))
        data = []
        for n in range(64):
            series = rng.choice(("", "P12 ", "P19 "))
            goal = rng.choice(("", "Exact shared objective.", f"Distinct outcome {n}."))
            title = series + " ".join(rng.choices(WORDS, k=rng.randrange(0, 9)))
            if rng.randrange(4) == 0:
                title += " ready for review"
            refs = f"Relates to #{rng.randrange(1, 65)}." if rng.randrange(3) == 0 else ""
            data.append((title, goal, refs))
    rows = [
        issue(n, title=f"[ADHD] {title}", body=f"## Goal\n{goal}\n\n## Focus\nVerify evidence. {refs}")
        for n, (title, goal, refs) in enumerate(data, 1)
    ]
    rows[-3]["labels"] = [{"name": "pinned"}]
    rows[-2]["state"] = "closed"
    rows[-1]["user"] = {"login": "other"}
    if case == "edges-reversed":
        rows.reverse()
    elif case.startswith("seed-"):
        rng.shuffle(rows)
    return rows


def serialize(case, classifier=classify, overlap=check_overlap):
    threads = candidates()
    if case == "shared-overlap":
        return [
            overlap(query, threads, **options).model_dump(mode="json")
            for query in ("alpha beta gamma review demo", "inspect cafe\u0301 report.", "unrelated")
            for options in ({}, {"limit": 2}, {"limit": -1, "min_score": 0.0}, {"min_score": 0.65})
        ]
    cfg = config()
    repo = repository_for(cfg)
    issues = [issue_data(row, cfg, repo)[0] for row in fixture_rows(case)]
    next(item for item in issues if item.identity.number == 3).linked_thread_id = "already-linked"
    if case == "edges-reversed":
        threads.reverse()
    policy = BacklogPolicy(protect={"protected_default": "reference", "issues": [2, 19]})
    return [
        rec.model_dump(mode="json")
        for rec in classifier(issues, now=NOW, local_threads=threads, policy=policy)
    ]


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.mark.parametrize("case", ["edges", "edges-reversed", "dense", "shared-overlap", *(
    f"seed-{n}" for n in range(20)
)])
def test_classification_matches_accepted_serialization(case):
    assert fingerprint(serialize(case)) == json.loads(REFERENCE.read_text())[case]
