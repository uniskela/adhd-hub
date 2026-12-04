"""Operator CLI for the Forge Backlog Manager REST API."""

from __future__ import annotations

import argparse
import getpass
import json
import re
import sys
import time
import warnings
from pathlib import Path
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from adhd_hub.backlog.models import BacklogPolicy, Disposition, IssueKind
from adhd_hub.connect import resolve_hub_url
from adhd_hub.connect_login import load_saved_token
from adhd_hub.mcp_probe import validate_mcp_url
from adhd_hub.models import PendingActionKind
from adhd_hub.ssl_trust import ensure_os_truststore

_ACTION_PHASES = {
    PendingActionKind.backlog_plan_apply: "local",
    PendingActionKind.backlog_detach: "detach",
    PendingActionKind.backlog_remote_reconcile: "remote",
    PendingActionKind.backlog_remote_reopen: "reopen",
}
_REMOTE_COUNTS = ("expected_close_count", "expected_comment_count", "expected_reopen_count")


class BacklogCliError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _request(client, method, path, *, data=None, params=None, approval=None):
    headers = {"X-Hub-Backlog-Approval": approval} if approval else None
    try:
        response = client.request(method, path, json=data, params=params, headers=headers)
    except httpx.RequestError:
        raise BacklogCliError("Could not reach the Hub securely. Check the Hub URL.") from None
    if response.status_code == 401:
        raise BacklogCliError("The Hub session expired. Sign in again with adhd-hub login.", 401)
    if not response.is_success:
        detail = None
        if approval is None:
            try:
                detail = response.json().get("detail")
            except (ValueError, AttributeError):
                pass
        error = f"Hub returned HTTP {response.status_code}"
        if isinstance(detail, str) and re.fullmatch(r"[a-z][a-z_]{2,60}", detail):
            error += f" ({detail})"
        if detail == "github_issue_status_unsupported":
            error += (
                ". Hub cannot verify remote changes for this GitHub issue status. "
                "This restriction applies only to remote writes."
            )
        if detail == "github_issue_status_null":
            error += ". Remote writes are paused for GitHub issues with a null status pending provider verification."
        if detail == "github_issue_status_missing":
            error += ". GitHub omitted the status field. Hub cannot verify remote changes for this issue."
        if approval and response.status_code == 403:
            error += ". Check the operator key and sign in again if needed."
        raise BacklogCliError(error, response.status_code)
    try:
        return response.json()
    except ValueError:
        raise BacklogCliError("The Hub returned an invalid JSON response.") from None


def _id(value):
    if not value or value in {".", ".."} or any(c in value for c in "/\\%"):
        raise BacklogCliError("Use an identifier without path separators.")
    return quote(value, safe="")


def _print(data, *, compact=False, stream=None):
    print(
        json.dumps(data, indent=None if compact else 2, separators=(",", ":") if compact else None),
        file=stream,
    )


def _confirm(preview, project_slug, *, action):
    if not isinstance(project_slug, str) or not project_slug.strip():
        raise BacklogCliError("The Hub response is missing a project slug.")
    print(f"Review before you {action}.", file=sys.stderr)
    _print(preview, stream=sys.stderr)
    print("Type the project slug to confirm: ", end="", flush=True, file=sys.stderr)
    try:
        if input().strip() != project_slug:
            raise BacklogCliError("Project slug did not match. Action cancelled.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = getpass.getpass("Operator approval key: ", stream=sys.stderr)
    except (EOFError, getpass.GetPassWarning, OSError):
        raise BacklogCliError("Confirmation needs a terminal with hidden input.") from None
    if not key or any(not " " <= char <= "~" for char in key):
        raise BacklogCliError("Enter a valid operator approval key.")
    return key


def _scan(client, args):
    data = {"project_slug": args.project}
    if args.selector is not None:
        data["selector"] = args.selector
    if args.closed is not None:
        data["include_closed"] = args.closed
    return _request(client, "POST", "backlog/scans", data=data)


def _show(client, args):
    ident = _id(args.id)
    path = f"backlog/scans/{ident}"
    try:
        summary = _request(client, "GET", path)
    except BacklogCliError as exc:
        if exc.status != 404 or any((args.cluster, args.kind, args.cursor, args.limit)):
            raise
        return _request(client, "GET", f"backlog/plans/{ident}")
    params = {"limit": args.limit or 50}
    params.update(
        (key, getattr(args, key)) for key in ("cluster", "cursor", "kind") if getattr(args, key)
    )
    page = _request(client, "GET", f"{path}/items", params=params)
    return {**summary, "items": page["items"], "next_cursor": page["next_cursor"]}


def _plan(client, args):
    if args.ai:
        job = _request(client, "POST", f"backlog/scans/{_id(args.scan_id)}/ai-suggestions")
        job_id = _id(job["job_id"])
        print("Waiting for AI suggestions before drafting the plan.", file=sys.stderr)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            job = _request(client, "GET", f"forge/jobs/{job_id}")
            if job["status"] == "done" and not job.get("result", {}).get("status"):
                break
            if job["status"] not in {"queued", "running"}:
                raise BacklogCliError("AI suggestions did not finish. Use plan without --ai.")
            time.sleep(1)
        else:
            raise BacklogCliError(
                "The AI job is still running. Run plan without --ai after the job finishes."
            )
    return _request(client, "POST", "backlog/plans", data={"scan_id": args.scan_id})


def _destination(value):
    if value == "new":
        return {"kind": "new_thread"}
    if value.startswith("cluster:"):
        return {"kind": "cluster", "issue_number": _positive(value.removeprefix("cluster:"))}
    if not value:
        raise argparse.ArgumentTypeError("Use a thread ID, new, or cluster:ISSUE_NUMBER")
    return {"kind": "existing_thread", "thread_id": value}


def _set(client, args):
    path = f"backlog/plans/{_id(args.plan_id)}"
    version = args.version or _request(client, "GET", path)["version"]
    edit = {"issue_number": args.issue_number}
    if args.disposition:
        edit["disposition"] = args.disposition
    if args.accept_ai:
        edit["accept_ai"] = True
    if args.into is not None:
        edit["destination"] = args.into
    if args.override_reason:
        edit["protection_override"] = {"reason": args.override_reason}
    return _request(client, "PATCH", path, data={"expected_version": version, "items": [edit]})


def _phase(args):
    data = {"phase": "remote" if args.remote else "local"}
    if args.remote:
        if not args.issue or len(args.issue) > 25 or len(set(args.issue)) != len(args.issue):
            raise BacklogCliError(
                "Select 1 to 25 distinct issues with --issue for the remote phase."
            )
        data["issue_numbers"] = args.issue
        if args.refresh_source:
            if len(args.issue) != 1:
                raise BacklogCliError("--refresh-source requires exactly one --issue.")
            data["refresh_source"] = {"reason": args.refresh_source}
    elif args.issue or args.refresh_source:
        raise BacklogCliError("--issue and --refresh-source require --remote.")
    return data


def _phase_request(client, args):
    path = f"backlog/plans/{_id(args.plan_id)}"
    data = _phase(args)
    if args.backlog_command == "submit":
        return _request(client, "POST", f"{path}/submit", data=data)
    preview = _request(client, "POST", f"{path}/preview", data=data)
    if not getattr(args, "apply", False):
        return preview
    key = _confirm(preview, preview["project_slug"], action="submit and approve this plan")
    receipt = _request(client, "POST", f"{path}/submit", data=data)
    action = receipt["action"]
    if action["payload"]["approval_hash"] != preview["approval_hash"]:
        raise BacklogCliError(
            "The plan changed. Find the new review with adhd-hub backlog pending."
        )
    return _approve_action(client, action, key)


def _approve_action(client, action, key):
    payload = action["payload"]
    manifest = payload["manifest"]
    phase = _ACTION_PHASES.get(action["kind"])
    if action["status"] != "pending" or phase is None or manifest["phase"] != phase:
        raise BacklogCliError("Choose a pending backlog action.")
    data = {"approval_hash": payload["approval_hash"]}
    if phase in {"remote", "reopen"}:
        data.update(
            {"confirm_remote_changes": True, **{name: manifest[name] for name in _REMOTE_COUNTS}}
        )
    else:
        data["confirm_backlog_plan"] = True
    return _request(
        client, "POST", f"pending-actions/{_id(action['id'])}/approve", data=data, approval=key
    )


def _pending(client, _args):
    return [
        action
        for action in _request(client, "GET", "pending-actions")
        if action["kind"] in _ACTION_PHASES and action["status"] == "pending"
    ]


def _approve(client, args):
    action = next((row for row in _pending(client, args) if row["id"] == args.action_id), None)
    if not action:
        raise BacklogCliError("Pending backlog action not found. Use adhd-hub backlog pending.")
    manifest = action["payload"]["manifest"]
    key = _confirm(manifest, manifest["project_slug"], action="approve this action")
    return _approve_action(client, action, key)


def _history(client, args):
    if args.limit > 100:
        raise BacklogCliError("Enter a history limit between 1 and 100.")
    params = {"limit": args.limit}
    if args.project:
        params["project_slug"] = args.project
    if args.plan:
        params["plan_id"] = args.plan
    return _request(client, "GET", "backlog/history", params=params)


def _operation(client, args):
    path = f"backlog/operations/{_id(args.operation_id)}"
    status = _request(client, "GET", path)
    command = args.backlog_command
    if command == "status":
        return status
    if command == "resume":
        status["readback_only"] = _readback_only(status)
    preview = {"dry_run": True, "action": command, "operation": status}
    if not args.apply:
        return preview
    action = f"{command} this operation"
    if command == "resume" and status["readback_only"]:
        action = "resume evidence-only reconciliation"
    key = _confirm(preview["operation"], status["project_slug"], action=action)
    return _request(client, "POST", f"{path}/{command}", approval=key)


def _retry(client, args):
    path = f"backlog/plans/{_id(args.plan_id)}"
    plan = _request(client, "GET", path)
    if not any(item["issue_number"] == args.issue_number for item in plan["items"]):
        raise BacklogCliError("Issue is missing from this plan.")
    params = {}
    preview = {
        "project_slug": plan["project_slug"],
        "plan_id": plan["plan_id"],
        "phase": "local",
        "issue_number": args.issue_number,
    }
    if args.operation:
        op = _request(client, "GET", f"backlog/operations/{_id(args.operation)}")
        steps = [step for step in op["steps"] if step["issue_number"] == args.issue_number]
        if op["plan_id"] != args.plan_id or not steps:
            raise BacklogCliError("This operation does not include the selected plan item.")
        params["operation_id"] = args.operation
        preview.update(
            operation_id=op["id"], phase=op["phase"], status=op["status"], steps=steps,
            readback_only=_readback_only(op),
        )
    if not args.apply:
        return {"dry_run": True, "action": "retry", **preview}
    action = (
        "reconcile provider evidence without sending writes"
        if preview.get("readback_only") else "retry this plan item"
    )
    key = _confirm(preview, plan["project_slug"], action=action)
    return _request(
        client,
        "POST",
        f"{path}/items/{args.issue_number}/retry",
        params=params,
        approval=key,
    )


def _readback_only(operation):
    return bool(operation.get("readback_only")) or any(
        step.get("last_error_code") == "remote_outcome_unresolved"
        for step in operation.get("steps", ())
    )


def _undo(client, args):
    recovery = "reopen" if args.reopen else "detach"
    path = f"backlog/plans/{_id(args.plan_id)}/items/{args.issue_number}/{recovery}"
    preview = _request(client, "POST", path, params={"preview_only": "true"})
    if not args.apply:
        return preview
    key = _confirm(preview, preview["project_slug"], action=f"submit this {recovery} request")
    return _request(client, "POST", path, approval=key)


def _sources(client, args):
    return _request(client, "GET", f"threads/{_id(args.thread_id)}/sources")


def _policy(client, args):
    path = f"projects/{_id(args.project)}/backlog-policy"
    if args.policy_command == "show":
        return _request(client, "GET", path)
    try:
        with args.file.open(encoding="utf-8") as stream:
            raw = stream.read(131_073)
        if len(raw) > 131_072:
            raise BacklogCliError("The policy file must be at most 128 KiB.")
        updated = BacklogPolicy.model_validate_json(raw).model_dump(mode="json")
    except OSError:
        raise BacklogCliError("Could not read the policy file.") from None
    except (ValidationError, UnicodeError):
        raise BacklogCliError("Enter a valid backlog policy JSON file.") from None
    current = _request(client, "GET", path)
    preview = {"project_slug": args.project, "current": current, "proposed": updated}
    if not args.apply:
        return {"dry_run": True, **preview}
    key = _confirm(preview, args.project, action="save this backlog policy")
    return _request(client, "PUT", path, data=updated, approval=key)


def _run(args):
    try:
        if (args.backlog_command == "approve" or getattr(args, "apply", False)) and not (
            sys.stdin.isatty() and sys.stderr.isatty()
        ):
            raise BacklogCliError("This action requires an interactive terminal.")
        hub = resolve_hub_url(args.hub)
        validate_mcp_url(hub)
        token = load_saved_token(hub)
        if not token:
            raise BacklogCliError("A saved device session is required. Run adhd-hub login.")
        ensure_os_truststore()
        with httpx.Client(
            base_url=f"{hub}/api/",
            headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
            follow_redirects=False,
            trust_env=False,
            timeout=30,
        ) as client:
            result = args.backlog_handler(client, args)
        _print(result, compact=args.json)
    except BacklogCliError as exc:
        print(f"backlog: {exc}", file=sys.stderr)
        return 1
    except (AttributeError, IndexError, KeyError, TypeError):
        print("backlog: The Hub returned an unexpected response.", file=sys.stderr)
        return 1
    except (ValueError, OSError):
        print("backlog: Check the Hub URL and the saved device session.", file=sys.stderr)
        return 1
    return 0


def _positive(value):
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("Enter a positive integer.") from None
    if not 1 <= number < 2**63:
        raise argparse.ArgumentTypeError("Enter a positive integer less than 2^63.")
    return number


def _limit(value):
    number = _positive(value)
    if number > 200:
        raise argparse.ArgumentTypeError("Enter a limit between 1 and 200.")
    return number


def register_backlog_cli(subparsers):
    backlog = subparsers.add_parser("backlog", help="Review and migrate forge issue backlogs")
    backlog.add_argument("--hub", help="Hub base URL")
    commands = backlog.add_subparsers(dest="backlog_command", required=True)

    def command(name, handler, help_text):
        parser = commands.add_parser(name, help=help_text)
        parser.add_argument("--hub", default=argparse.SUPPRESS, help="Hub base URL")
        parser.add_argument("--json", action="store_true", help="Emit compact JSON")
        parser.set_defaults(func=_run, backlog_handler=handler)
        return parser

    scan = command("scan", _scan, "Queue a read-only forge scan")
    scan.add_argument("project", help="Project slug")
    scan.add_argument(
        "--selector",
        choices=("all_open", "adhd_inbox", "labels", "assigned_to_me"),
    )
    scan.add_argument(
        "--closed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Include closed issues (default: project policy)",
    )

    show = command("show", _show, "Show a draft plan or one page of scan results")
    show.add_argument("id", help="Scan or plan ID")
    show.add_argument("--cluster", type=_positive, help="Filter the scan to a cluster key")
    show.add_argument("--kind", choices=[value.value for value in IssueKind], help="Filter scan")
    show.add_argument("--cursor", help="Continue a scan from its next_cursor")
    show.add_argument("--limit", type=_limit, help="Scan page size (default: 50)")

    plan = command("plan", _plan, "Draft a plan from a completed scan")
    plan.add_argument("scan_id")
    plan.add_argument("--ai", action="store_true", help="Generate opt-in AI advice before drafting")

    edit = command("set", _set, "Edit a draft plan item")
    edit.add_argument("plan_id")
    edit.add_argument("issue_number", type=_positive)
    disposition = edit.add_mutually_exclusive_group(required=True)
    disposition.add_argument("--disposition", choices=[value.value for value in Disposition])
    disposition.add_argument("--accept-ai", action="store_true", help="Accept saved AI advice")
    edit.add_argument("--into", type=_destination, metavar="THREAD|new|cluster:ISSUE")
    edit.add_argument("--version", type=_positive, help="Require this plan version")
    edit.add_argument("--override-reason", help="Record a reason to override item protection")

    for name, help_text in (
        ("preview", "Preview local or remote changes"),
        ("submit", "Queue a plan for separate human approval"),
        ("apply", "Preview a plan, with optional interactive execution"),
    ):
        phase = command(name, _phase_request, help_text)
        phase.add_argument("plan_id")
        phase.add_argument("--remote", action="store_true", help="Select the remote phase")
        phase.add_argument(
            "--issue", action="append", type=_positive, help="Remote issue to include; repeatable"
        )
        phase.add_argument(
            "--refresh-source",
            metavar="REASON",
            help="Record a refresh reason for one remote issue",
        )
        if name == "apply":
            phase.add_argument(
                "--apply", action="store_true", help="Submit and approve after review"
            )

    command(
        "approve", _approve, "Review and approve a pending backlog action in a terminal"
    ).add_argument("action_id")
    command("pending", _pending, "List pending backlog actions")

    history = command("history", _history, "List migration operations")
    history.add_argument("--project", help="Filter by project slug")
    history.add_argument("--plan", help="Filter by plan ID")
    history.add_argument("--limit", type=_limit, default=50)

    for name, help_text in (
        ("status", "Show operation status and steps"),
        ("resume", "Preview resuming an interrupted operation"),
        ("cancel", "Preview cancelling an operation"),
    ):
        operation = command(name, _operation, help_text)
        operation.add_argument("operation_id")
        if name != "status":
            operation.add_argument("--apply", action="store_true", help=f"Confirm and {name}")

    retry = command("retry", _retry, "Preview retrying one item's failed steps")
    retry.add_argument("plan_id")
    retry.add_argument("issue_number", type=_positive)
    retry.add_argument("--operation", help="Operation ID (default: the plan's local operation)")
    retry.add_argument("--apply", action="store_true", help="Confirm and retry")

    undo = command("undo", _undo, "Preview recovery for one plan item")
    undo.add_argument("plan_id")
    undo.add_argument("issue_number", type=_positive)
    undo.add_argument(
        "--reopen", action="store_true", help="Preview remote reopen instead of local detach"
    )
    undo.add_argument(
        "--apply", action="store_true", help="Confirm and queue recovery for approval"
    )

    command("sources", _sources, "Show a thread's source links and snapshots").add_argument(
        "thread_id"
    )

    policy = command("policy", _policy, "Inspect or edit project backlog policy")
    policy_commands = policy.add_subparsers(dest="policy_command", required=True)
    show_policy = policy_commands.add_parser("show", help="Read the current policy")
    edit_policy = policy_commands.add_parser("edit", help="Preview a policy replacement")
    for leaf in (show_policy, edit_policy):
        leaf.add_argument("project", help="Project slug")
        leaf.add_argument("--hub", default=argparse.SUPPRESS, help="Hub base URL")
        leaf.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    edit_policy.add_argument("--file", type=Path, required=True, help="Proposed policy JSON")
    edit_policy.add_argument("--apply", action="store_true", help="Confirm and save")
