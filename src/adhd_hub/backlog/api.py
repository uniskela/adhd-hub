from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request

from adhd_hub.auth import require_backlog_operator
from adhd_hub.backlog.journal import OperationError
from adhd_hub.backlog.local_apply import LocalApplyError
from adhd_hub.backlog.models import (
    VERSION,
    AiRequest,
    BacklogPolicy,
    CancelReceipt,
    DraftPatch,
    DraftPlan,
    DraftRequest,
    HistoryPage,
    IssueKind,
    JobReceipt,
    PhaseSelection,
    ScanPage,
    ScanReceipt,
    ScanRequest,
    ScanSummary,
)
from adhd_hub.backlog.scanner import ScanReadError
from adhd_hub.backlog.service import BacklogError, BacklogService

IssuePath = Annotated[int, Path(gt=0, lt=2**63)]


def _call(operation, *args):
    try:
        return operation(*args)
    except BacklogError as exc:
        raise HTTPException(exc.status, exc.code) from None
    except (OperationError, LocalApplyError, ScanReadError) as exc:
        status = 404 if exc.code == "operation_not_found" else 409
        raise HTTPException(status, exc.code) from None
    except KeyError:
        raise HTTPException(404, "backlog_record_not_found") from None


def build_backlog_policy_router(backlog: BacklogService, auth_dep) -> APIRouter:
    router = APIRouter(dependencies=[Depends(auth_dep)])

    def operator(request: Request):
        require_backlog_operator(request, backlog.hub.settings)

    @router.get("/projects/{project_slug}/backlog-policy", response_model=BacklogPolicy)
    def get_policy(project_slug: str):
        return _call(backlog.get_policy, project_slug)

    @router.put(
        "/projects/{project_slug}/backlog-policy",
        dependencies=[Depends(operator)],
        response_model=BacklogPolicy,
    )
    def put_policy(project_slug: str, policy: BacklogPolicy):
        return _call(backlog.put_policy, project_slug, policy)

    return router


def build_backlog_router(backlog: BacklogService, auth_dep) -> APIRouter:
    router = APIRouter(prefix="/backlog", dependencies=[Depends(auth_dep)])

    @router.post("/scans", status_code=202, response_model=ScanReceipt)
    def create_scan(request: ScanRequest):
        return _call(backlog.create_scan, request)

    @router.get("/scans/{scan_id}", response_model=ScanSummary)
    def get_scan(scan_id: str):
        return _call(backlog.get_scan, scan_id)

    @router.get("/scans/{scan_id}/items", response_model=ScanPage)
    def scan_items(
        scan_id: str,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        cursor: Annotated[str | None, Query(max_length=160)] = None,
        kind: IssueKind | None = None,
        cluster: Annotated[int | None, Query(gt=0, lt=2**63)] = None,
    ):
        return _call(backlog.scan_page, scan_id, limit, cursor, kind, cluster)

    @router.post("/scans/{scan_id}/ai-suggestions", status_code=202, response_model=JobReceipt)
    def ai_suggestions(scan_id: str, request: AiRequest | None = None):
        return _call(backlog.create_ai_job, scan_id, request or AiRequest())

    @router.post("/jobs/{job_id}/cancel", status_code=202, response_model=CancelReceipt)
    def cancel(job_id: str):
        if not backlog.hub.cancel_backlog_job(job_id):
            raise HTTPException(404, "backlog_job_not_found")
        return {"schema_version": VERSION, "cancel_requested": True}

    @router.post("/plans", status_code=201, response_model=DraftPlan)
    def create_plan(request: DraftRequest):
        return _call(backlog.create_plan, request.scan_id)

    @router.get("/plans/{plan_id}", response_model=DraftPlan)
    def get_plan(plan_id: str):
        return _call(backlog.get_plan, plan_id)

    @router.patch("/plans/{plan_id}", response_model=DraftPlan)
    def patch_plan(plan_id: str, request: DraftPatch):
        return _call(backlog.patch_plan, plan_id, request)

    migration = backlog.migration

    @router.post("/plans/{plan_id}/preview")
    def preview(plan_id: str, payload: PhaseSelection):
        return _call(migration.preview, plan_id, payload.phase, payload.issue_numbers, payload.refresh_source)

    @router.post("/plans/{plan_id}/submit")
    def submit(plan_id: str, payload: PhaseSelection):
        return _call(migration.submit, plan_id, payload.phase, payload.issue_numbers, payload.refresh_source)

    @router.get("/history", response_model=HistoryPage)
    def history(
        project_slug: Annotated[str | None, Query(max_length=128)] = None,
        plan_id: Annotated[str | None, Query(max_length=64)] = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 30,
    ):
        return _call(migration.history, project_slug, plan_id, limit)

    @router.get("/operations/{operation_id}")
    def operation(operation_id: str):
        return _call(migration.operation, operation_id)

    @router.post("/operations/{operation_id}/cancel", status_code=202)
    def cancel_operation(operation_id: str, request: Request):
        require_backlog_operator(request, backlog.hub.settings)
        return {"cancel_requested": _call(migration.journal.cancel, operation_id)}

    @router.post("/operations/{operation_id}/resume", status_code=202)
    def resume_operation(operation_id: str, request: Request):
        require_backlog_operator(request, backlog.hub.settings)
        return _call(migration.resume, operation_id)

    @router.post("/plans/{plan_id}/items/{number}/retry", status_code=202)
    def retry(plan_id: str, number: IssuePath, request: Request, operation_id: str | None = None):
        require_backlog_operator(request, backlog.hub.settings)
        return _call(migration.retry, plan_id, number, operation_id)

    @router.post("/plans/{plan_id}/items/{number}/detach")
    def detach(plan_id: str, number: IssuePath, preview_only: bool = False):
        return _call(migration.detach, plan_id, number, preview_only)

    @router.post("/plans/{plan_id}/items/{number}/reopen")
    def reopen(plan_id: str, number: IssuePath, preview_only: bool = False):
        return _call(migration.reopen, plan_id, number, preview_only)

    @router.get("/snapshots/{snapshot_id}")
    def snapshot(snapshot_id: str, include_comments: bool = False):
        from adhd_hub.backlog.snapshots import load_snapshot

        with backlog.hub.store._conn() as conn:
            result = _call(load_snapshot, conn, snapshot_id)
        if result is None:
            raise HTTPException(404, "snapshot_not_found")
        return result.model_dump(mode="json", exclude=set() if include_comments else {"comments"})

    return router
