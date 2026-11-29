"""Agent-safe tools backed by the same backlog service as REST."""

from __future__ import annotations

from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

from adhd_hub.backlog.health import backlog_health as health_recommendations
from adhd_hub.backlog.journal import OperationError
from adhd_hub.backlog.local_apply import LocalApplyError
from adhd_hub.backlog.models import (
    VERSION,
    Destination,
    Disposition,
    DraftEdit,
    DraftFields,
    DraftPatch,
    IssueKind,
    ScanRequest,
)
from adhd_hub.backlog.scanner import ScanReadError
from adhd_hub.backlog.service import BacklogError
from adhd_hub.mcp_results import (
    BacklogHealthResult,
    BacklogHistoryResult,
    BacklogOperationResult,
    BacklogPendingResult,
    BacklogPlanResult,
    BacklogPolicyResult,
    BacklogPreviewResult,
    BacklogScanReceipt,
    BacklogScanResult,
    BacklogSourcesResult,
)

_PROJECT = Annotated[
    str, Field(min_length=1, max_length=128, description="Registered project slug.")
]
_SCAN = Annotated[str, Field(min_length=1, max_length=64, description="Stored backlog scan ID.")]
_PLAN = Annotated[str, Field(min_length=1, max_length=64, description="Stored backlog plan ID.")]
_ISSUE = Annotated[
    int, Field(strict=True, gt=0, lt=2**63, description="Issue number in this plan's repository.")
]
_READ = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
_DRAFT = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)


def _result(operation):
    try:
        return {"schema_version": VERSION, **operation()}
    except (BacklogError, OperationError, LocalApplyError, ScanReadError) as exc:
        return {"schema_version": VERSION, "error": exc.code}
    except KeyError:
        return {"schema_version": VERSION, "error": "backlog_record_not_found"}


def register_tools(mcp, backlog):
    migration = backlog.migration

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=False,
            openWorldHint=True,
        )
    )
    def scan_backlog(
        project_slug: _PROJECT,
        selector: Annotated[
            Literal["all_open", "adhd_inbox", "labels", "assigned_to_me"] | None,
            Field(description="Issue selector; null uses the project's default."),
        ] = None,
        include_closed: Annotated[
            bool | None, Field(description="Include closed issues; null uses the project setting.")
        ] = None,
    ) -> BacklogScanReceipt:
        """Queue a bounded forge read and store its scan. Poll get_backlog_scan with scan_id."""
        query = {"project_slug": project_slug}
        if selector is not None:
            query["selector"] = selector
        if include_closed is not None:
            query["include_closed"] = include_closed
        return _result(lambda: backlog.create_scan(ScanRequest(**query)))

    @mcp.tool(annotations=_READ)
    def get_backlog_scan(
        scan_id: _SCAN,
        limit: Annotated[int, Field(ge=1, le=200, description="Maximum issues per page.")] = 50,
        cursor: Annotated[
            str | None, Field(max_length=160, description="Next cursor from the previous page.")
        ] = None,
        kind: Annotated[
            IssueKind | None, Field(description="Optional issue classification filter.")
        ] = None,
        cluster: Annotated[
            int | None, Field(gt=0, lt=2**63, description="Optional consolidation cluster key.")
        ] = None,
    ) -> BacklogScanResult:
        """Read scan progress and paginated issues with overlap evidence and draft suggestions."""

        def read():
            scan = backlog.get_scan(scan_id)
            page = backlog.scan_page(scan_id, limit, cursor, kind, cluster)
            return {"scan": scan.model_dump(mode="json"), **page.model_dump(mode="json")}

        return _result(read)

    @mcp.tool(annotations=_DRAFT)
    def draft_backlog_plan(scan_id: _SCAN) -> BacklogPlanResult:
        """Prepare a versioned local draft from a completed backlog scan."""
        return _result(lambda: {"plan": backlog.create_plan(scan_id).model_dump(mode="json")})

    @mcp.tool(annotations=_READ)
    def get_backlog_plan(plan_id: _PLAN) -> BacklogPlanResult:
        """Read the draft, current plan version, source evidence, and approval state."""
        return _result(lambda: {"plan": backlog.get_plan(plan_id).model_dump(mode="json")})

    @mcp.tool(annotations=_DRAFT)
    def update_backlog_plan_item(
        plan_id: _PLAN,
        expected_version: Annotated[int, Field(ge=1, description="The plan version last read.")],
        issue_number: _ISSUE,
        disposition: Annotated[
            Disposition | None, Field(description="Optional proposed migration disposition.")
        ] = None,
        destination: Annotated[
            Destination | None, Field(description="Optional proposed destination.")
        ] = None,
        proposed_fields: Annotated[
            DraftFields | None, Field(description="Optional replacement draft continuity fields.")
        ] = None,
    ) -> BacklogPlanResult:
        """Edit one draft item. Protection overrides and approval require the operator."""
        edit = {"issue_number": issue_number}
        for key, value in (
            ("disposition", disposition),
            ("destination", destination),
            ("proposed_fields", proposed_fields),
        ):
            if value is not None:
                edit[key] = value
        return _result(
            lambda: {
                "plan": backlog.patch_plan(
                    plan_id,
                    DraftPatch(expected_version=expected_version, items=[DraftEdit(**edit)]),
                ).model_dump(mode="json")
            }
        )

    @mcp.tool(annotations=_READ)
    def preview_backlog_plan(plan_id: _PLAN) -> BacklogPreviewResult:
        """Preview the exact local plan changes for human review."""
        return _result(lambda: {"preview": migration.preview(plan_id, "local")})

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    )
    def request_backlog_plan_apply(plan_id: _PLAN) -> BacklogPendingResult:
        """Submit a local plan for human approval. This only creates a pending action."""

        def request():
            action = migration.submit(plan_id, "local")["action"]
            return {
                "pending": True,
                "action_id": action["id"],
                "approval_hash": action["payload"]["approval_hash"],
                "message": "Awaiting human approval.",
            }

        return _result(request)

    @mcp.tool(annotations=_READ)
    def get_backlog_operation(
        operation_id: Annotated[
            str, Field(min_length=1, max_length=64, description="Operation ID.")
        ],
    ) -> BacklogOperationResult:
        """Inspect the stored migration status and per-issue steps."""
        return _result(lambda: {"operation": migration.operation(operation_id, refresh=False)})

    @mcp.tool(annotations=_READ)
    def backlog_history(
        project_slug: Annotated[
            str | None, Field(max_length=128, description="Filter by project slug.")
        ] = None,
        plan_id: Annotated[
            str | None, Field(max_length=64, description="Filter by plan ID.")
        ] = None,
        limit: Annotated[int, Field(ge=1, le=100, description="Maximum recent operations.")] = 30,
    ) -> BacklogHistoryResult:
        """List recent local, remote, and recovery operations without contacting a forge."""
        return _result(
            lambda: migration.history(project_slug, plan_id, limit).model_dump(mode="json")
        )

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=True,
        )
    )
    def preview_backlog_recovery(
        plan_id: _PLAN,
        issue_number: _ISSUE,
        recovery: Annotated[
            Literal["detach", "reopen"],
            Field(description="Preview local detach or forge recovery."),
        ] = "detach",
    ) -> BacklogPreviewResult:
        """Preview recovery for one issue. Reopen reads the current forge state."""
        operation = migration.reopen if recovery == "reopen" else migration.detach
        return _result(lambda: {"preview": operation(plan_id, issue_number, preview_only=True)})

    @mcp.tool(annotations=_READ)
    def thread_sources(
        thread_id: Annotated[
            str, Field(min_length=1, max_length=64, description="Destination Hub thread ID.")
        ],
    ) -> BacklogSourcesResult:
        """Read a Hub thread's primary source and retained source associations."""
        return _result(lambda: migration.sources(thread_id))

    @mcp.tool(annotations=_READ)
    def get_backlog_policy(project_slug: _PROJECT) -> BacklogPolicyResult:
        """Read project backlog defaults and protection settings."""
        return _result(lambda: {"policy": backlog.get_policy(project_slug).model_dump(mode="json")})

    @mcp.tool(annotations=_READ)
    def backlog_health(
        project_slug: Annotated[
            str | None, Field(max_length=128, description="Limit recommendations to one project.")
        ] = None,
    ) -> BacklogHealthResult:
        """Read quiet recommendations from completed scans without contacting a forge."""
        return _result(
            lambda: health_recommendations(backlog, project_slug).model_dump(mode="json")
        )
