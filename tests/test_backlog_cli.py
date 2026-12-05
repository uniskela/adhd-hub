import json
from urllib.parse import parse_qs

import httpx
import pytest

from adhd_hub.cli import main
from adhd_hub.connect_login import save_credentials

HUB = "https://hub.invalid"
SESSION = "cli-device-test-session"
KEY = "operator-test-key".ljust(32, "x")
HASH = "a" * 64
MANIFEST = {
    "phase": "reopen",
    "plan_id": "plan",
    "project_slug": "demo",
    "items": [{"number": 7, "writes": ["reopen", "comment"]}],
    "expected_close_count": 0,
    "expected_comment_count": 1,
    "expected_reopen_count": 1,
}
ACTION = {
    "id": "action",
    "kind": "backlog_remote_reopen",
    "status": "pending",
    "payload": {"approval_hash": HASH, "manifest": MANIFEST},
}


def run(*args):
    with pytest.raises(SystemExit) as exc:
        main(["backlog", "--hub", HUB, *args])
    return exc.value.code


@pytest.fixture
def mock_hub(monkeypatch, tmp_path):
    monkeypatch.setenv("ADHD_HUB_CREDENTIALS", str(tmp_path / "credentials.json"))
    monkeypatch.setenv("ADHD_HUB_AUTH_TOKEN", "ignored-static-bearer")
    save_credentials(HUB, SESSION)
    client = httpx.Client

    def connect(handle):
        def checked(request):
            assert request.headers["authorization"] == f"Bearer {SESSION}"
            return handle(request)

        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kwargs: client(transport=httpx.MockTransport(checked), **kwargs),
        )

    return connect


@pytest.mark.parametrize(
    "command",
    [
        ("approve", "action"),
        ("apply", "plan", "--apply"),
        ("retry", "plan", "7", "--apply"),
        ("undo", "plan", "7", "--apply"),
        ("resume", "operation", "--apply"),
        ("cancel", "operation", "--apply"),
    ],
)
def test_execution_requires_terminal(command, mock_hub, capsys):
    mock_hub(lambda request: pytest.fail(f"Unexpected HTTP request: {request.method}"))
    assert run(*command) == 1
    assert "terminal" in capsys.readouterr().err


def test_apply_without_flag_only_previews(mock_hub, capsys):
    def handle(request):
        assert request.method == "POST"
        assert request.url.path == "/api/backlog/plans/plan/preview"
        assert json.loads(request.content) == {"phase": "local"}
        assert "x-hub-backlog-approval" not in request.headers
        return httpx.Response(200, json={"phase": "local", "items": []})

    mock_hub(handle)
    assert run("apply", "plan", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"phase": "local", "items": []}


def confirm(monkeypatch, *, slug="demo"):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stderr.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: slug)
    monkeypatch.setattr("getpass.getpass", lambda *args, **kwargs: KEY)


def test_approve_sends_reviewed_remote_counts(mock_hub, monkeypatch, capsys):
    from adhd_hub.backlog.reconciliation import GITHUB_REOPEN_NOTICE

    confirm(monkeypatch)

    def handle(request):
        if request.method == "GET":
            assert request.url.path == "/api/pending-actions"
            payload = ACTION["payload"] | {
                "manifest": MANIFEST | {"github_status_notice": GITHUB_REOPEN_NOTICE},
            }
            return httpx.Response(200, json=[ACTION | {"payload": payload}])
        assert request.url.path == "/api/pending-actions/action/approve"
        assert request.headers["x-hub-backlog-approval"] == KEY
        assert json.loads(request.content) == {
            "approval_hash": HASH,
            "confirm_remote_changes": True,
            "expected_close_count": 0,
            "expected_comment_count": 1,
            "expected_reopen_count": 1,
        }
        return httpx.Response(200, json={"approved": True, "operation_id": "operation"})

    mock_hub(handle)
    assert run("approve", "action", "--json") == 0
    result = capsys.readouterr()
    assert json.loads(result.out)["operation_id"] == "operation"
    assert '"expected_reopen_count": 1' in result.err
    assert GITHUB_REOPEN_NOTICE in result.err
    assert KEY not in result.out + result.err


def test_apply_rejects_a_changed_preview(mock_hub, monkeypatch, capsys):
    confirm(monkeypatch)
    local = {"phase": "local", "project_slug": "demo", "items": [{"number": 7}]}

    def handle(request):
        if request.url.path.endswith("/preview"):
            return httpx.Response(200, json={"approval_hash": HASH, **local})
        assert request.url.path == "/api/backlog/plans/plan/submit"
        return httpx.Response(
            200,
            json={
                "action": {
                    "id": "changed",
                    "payload": {"approval_hash": "b" * 64, "manifest": local},
                }
            },
        )

    mock_hub(handle)
    assert run("apply", "plan", "--apply") == 1
    assert "changed" in capsys.readouterr().err


def test_approve_rejects_wrong_project_before_requesting_key(mock_hub, monkeypatch, capsys):
    confirm(monkeypatch, slug="wrong")
    monkeypatch.setattr("getpass.getpass", lambda *args, **kwargs: pytest.fail("Prompted for key"))

    def handle(request):
        assert request.method == "GET"
        return httpx.Response(200, json=[ACTION])

    mock_hub(handle)
    assert run("approve", "action") == 1
    assert "Project slug did not match" in capsys.readouterr().err


def test_show_scan_can_filter_and_page(mock_hub, capsys):
    def handle(request):
        if request.url.path == "/api/backlog/scans/scan":
            return httpx.Response(200, json={"scan_id": "scan", "status": "completed"})
        assert request.url.path == "/api/backlog/scans/scan/items"
        assert parse_qs(request.url.query.decode()) == {
            "cluster": ["11"],
            "cursor": ["page+one"],
            "limit": ["12"],
        }
        return httpx.Response(200, json={"items": [{"issue": {}}], "next_cursor": None})

    mock_hub(handle)
    assert (
        run("show", "scan", "--cluster", "11", "--cursor", "page+one", "--limit", "12", "--json")
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        "scan_id": "scan",
        "status": "completed",
        "items": [{"issue": {}}],
        "next_cursor": None,
    }


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ((), {"project_slug": "demo"}),
        (
            ("--selector", "adhd_inbox", "--no-closed"),
            {"project_slug": "demo", "selector": "adhd_inbox", "include_closed": False},
        ),
        (("--closed",), {"project_slug": "demo", "include_closed": True}),
    ],
)
def test_scan_preserves_policy_defaults(flags, expected, mock_hub):
    def handle(request):
        assert request.url.path == "/api/backlog/scans"
        assert json.loads(request.content) == expected
        return httpx.Response(202, json={"scan_id": "scan", "job_id": "job"})

    mock_hub(handle)
    assert run("scan", "demo", *flags) == 0


def test_cli_requires_a_saved_device_session(mock_hub, monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("ADHD_HUB_CREDENTIALS", str(tmp_path / "missing-credentials.json"))
    mock_hub(lambda request: pytest.fail("Static token must not reach Hub"))
    assert run("history") == 1
    assert "saved device session" in capsys.readouterr().err


def test_approve_never_follows_redirect_with_credentials(mock_hub, monkeypatch, capsys):
    confirm(monkeypatch)

    def handle(request):
        assert request.url.host == "hub.invalid"
        if request.method == "GET":
            return httpx.Response(200, json=[ACTION])
        assert request.headers["x-hub-backlog-approval"] == KEY
        return httpx.Response(307, headers={"Location": "https://elsewhere.invalid/approve"})

    mock_hub(handle)
    assert run("approve", "action") == 1
    assert "HTTP 307" in capsys.readouterr().err


def test_approve_rejects_an_echoing_terminal(mock_hub, monkeypatch, capsys):
    import getpass
    import warnings

    confirm(monkeypatch)

    def echoing_getpass(*args, **kwargs):
        warnings.warn("Can not control echo on the terminal.", getpass.GetPassWarning)
        return KEY

    monkeypatch.setattr("getpass.getpass", echoing_getpass)

    def handle(request):
        assert request.method == "GET"
        return httpx.Response(200, json=[ACTION])

    mock_hub(handle)
    assert run("approve", "action") == 1
    assert "terminal with hidden input" in capsys.readouterr().err


def test_edit_uses_reviewed_plan_version_and_valid_cluster_destination(mock_hub):
    def handle(request):
        assert request.url.path == "/api/backlog/plans/plan"
        assert request.method == "PATCH"
        assert json.loads(request.content) == {
            "expected_version": 3,
            "items": [
                {
                    "issue_number": 7,
                    "disposition": "consolidate",
                    "destination": {"kind": "cluster", "issue_number": 11},
                }
            ],
        }
        return httpx.Response(200, json={"plan_id": "plan", "version": 4})

    mock_hub(handle)
    assert (
        run(
            "set",
            "plan",
            "7",
            "--disposition",
            "consolidate",
            "--into",
            "cluster:11",
            "--version",
            "3",
        )
        == 0
    )


def test_resume_defaults_to_reading_operation_status(mock_hub, capsys):
    def handle(request):
        assert request.method == "GET"
        assert request.url.path == "/api/backlog/operations/operation"
        return httpx.Response(200, json={"project_slug": "demo", "status": "interrupted"})

    mock_hub(handle)
    assert run("resume", "operation", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["dry_run"] is True
    assert result["operation"]["status"] == "interrupted"


def test_remote_undo_defaults_to_preview(mock_hub, capsys):
    def handle(request):
        assert request.method == "POST"
        assert request.url.path == "/api/backlog/plans/plan/items/7/reopen"
        assert request.url.params["preview_only"] == "true"
        assert "x-hub-backlog-approval" not in request.headers
        return httpx.Response(200, json=MANIFEST)

    mock_hub(handle)
    assert run("undo", "plan", "7", "--reopen", "--json") == 0
    assert json.loads(capsys.readouterr().out)["phase"] == "reopen"


def test_plan_with_ai_waits_for_advice_before_drafting(mock_hub, monkeypatch, capsys):
    paths = []

    def handle(request):
        paths.append((request.method, request.url.path))
        if request.url.path.endswith("/ai-suggestions"):
            return httpx.Response(202, json={"job_id": "job"})
        if request.url.path == "/api/forge/jobs/job":
            if len(paths) == 2:
                return httpx.Response(200, json={"status": "running"})
            return httpx.Response(200, json={"status": "done", "result": {"statuses": {"ok": 1}}})
        assert json.loads(request.content) == {"scan_id": "scan"}
        return httpx.Response(201, json={"plan_id": "plan"})

    mock_hub(handle)
    monkeypatch.setattr("adhd_hub.backlog.cli.time.sleep", lambda seconds: None)
    assert run("plan", "scan", "--ai", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"plan_id": "plan"}
    assert paths == [
        ("POST", "/api/backlog/scans/scan/ai-suggestions"),
        ("GET", "/api/forge/jobs/job"),
        ("GET", "/api/forge/jobs/job"),
        ("POST", "/api/backlog/plans"),
    ]


@pytest.mark.parametrize("unresolved", [False, True])
def test_retry_sends_operator_key_only_to_selected_operation(
    mock_hub, monkeypatch, capsys, unresolved
):
    confirm(monkeypatch)

    def handle(request):
        if request.url.path == "/api/backlog/plans/plan":
            assert "x-hub-backlog-approval" not in request.headers
            return httpx.Response(
                200,
                json={"plan_id": "plan", "project_slug": "demo", "items": [{"issue_number": 7}]},
            )
        if request.url.path == "/api/backlog/operations/operation":
            assert "x-hub-backlog-approval" not in request.headers
            return httpx.Response(
                200,
                json={
                    "id": "operation",
                    "plan_id": "plan",
                    "phase": "remote",
                    "status": "completed_with_failures",
                    "steps": [{
                        "issue_number": 7,
                        "status": "needs_review" if unresolved else "failed_retryable",
                        "last_error_code": "remote_outcome_unresolved" if unresolved else None,
                    }],
                },
            )
        assert request.method == "POST"
        assert request.url.path == "/api/backlog/plans/plan/items/7/retry"
        assert request.url.params["operation_id"] == "operation"
        assert request.headers["x-hub-backlog-approval"] == KEY
        return httpx.Response(202, json={"operation_id": "operation"})

    mock_hub(handle)
    assert run("retry", "plan", "7", "--operation", "operation", "--json") == 0
    assert json.loads(capsys.readouterr().out)["readback_only"] is unresolved
    assert run("retry", "plan", "7", "--operation", "operation", "--apply", "--json") == 0
    result = capsys.readouterr()
    assert json.loads(result.out) == {"operation_id": "operation"}
    assert ("remote_outcome_unresolved" if unresolved else "failed_retryable") in result.err
    assert ("reconcile provider evidence without sending writes" in result.err) is unresolved
    assert KEY not in result.out + result.err


def test_policy_edit_previews_then_saves_with_operator_confirmation(
    mock_hub, monkeypatch, tmp_path, capsys
):
    path = tmp_path / "policy.json"
    path.write_text('{"health":{"open_adhd_issue_threshold":12}}', encoding="utf-8")
    calls = []

    def handle(request):
        assert request.url.path == "/api/projects/demo/backlog-policy"
        calls.append(request.method)
        if request.method == "GET":
            assert "x-hub-backlog-approval" not in request.headers
            return httpx.Response(
                200, json={"version": 1, "health": {"open_adhd_issue_threshold": 20}}
            )
        assert request.method == "PUT"
        assert request.headers["x-hub-backlog-approval"] == KEY
        payload = json.loads(request.content)
        assert payload["health"]["open_adhd_issue_threshold"] == 12
        return httpx.Response(200, json=payload)

    mock_hub(handle)
    assert run("policy", "show", "demo", "--json") == 0
    assert json.loads(capsys.readouterr().out)["health"]["open_adhd_issue_threshold"] == 20
    command = ("policy", "edit", "demo", "--file", str(path), "--json")
    assert run(*command) == 0
    assert json.loads(capsys.readouterr().out)["dry_run"] is True
    assert run(*command, "--apply") == 1
    assert "terminal" in capsys.readouterr().err
    assert calls == ["GET", "GET"]
    confirm(monkeypatch)
    assert run(*command, "--apply") == 0
    result = capsys.readouterr()
    assert json.loads(result.out)["health"]["open_adhd_issue_threshold"] == 12
    assert KEY not in result.out + result.err
    assert calls == ["GET", "GET", "GET", "PUT"]


def test_remote_preview_explains_unsupported_github_status(mock_hub, capsys):
    def handle(request):
        assert request.url.path == "/api/backlog/plans/plan/preview"
        return httpx.Response(409, json={"detail": "github_issue_status_unsupported"})

    mock_hub(handle)
    assert run("apply", "plan", "--remote", "--issue", "7") == 1
    assert "cannot verify remote changes for this GitHub issue status" in capsys.readouterr().err
