from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator

VERSION = 1
IssueNumber = Annotated[int, Field(strict=True, gt=0, le=2**63 - 1)]
ShortText = Annotated[str, Field(max_length=160)]
ContinuityText = Annotated[str, Field(max_length=300)]
NextStep = Annotated[str, Field(max_length=200)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class IssueKind(StrEnum):
    security = "security"
    public_bug = "public_bug"
    feature_request = "feature_request"
    release = "release"
    canonical_tracker = "canonical_tracker"
    review_checkpoint = "review_checkpoint"
    implementation_checkpoint = "implementation_checkpoint"
    continuity_handoff = "continuity_handoff"
    unknown = "unknown"


class ProtectionFlag(StrEnum):
    external_author = "external_author"
    external_participants = "external_participants"
    linked_pull_request = "linked_pull_request"
    pinned = "pinned"
    milestone = "milestone"
    assigned_other = "assigned_other"
    security = "security"
    public_bug = "public_bug"
    feature_request = "feature_request"
    release = "release"
    canonical_tracker = "canonical_tracker"
    recently_active = "recently_active"
    locked = "locked"
    protected_label = "protected_label"
    protected_issue = "protected_issue"
    source_conflict = "source_conflict"
    incomplete_read = "incomplete_read"


class Disposition(StrEnum):
    mirror = "mirror"
    migrate = "migrate"
    consolidate = "consolidate"
    reference = "reference"
    skip = "skip"


class Relationship(StrEnum):
    same_outcome = "same_outcome"
    checkpoint_of = "checkpoint_of"
    related_workstream = "related_workstream"
    distinct = "distinct"
    uncertain = "uncertain"


ScanSelector = Literal["all_open", "adhd_inbox", "labels", "assigned_to_me"]
MAX_SCAN_PAGES = 10
MAX_REMOTE_ITEMS = 25
MIGRATION_LABEL = "adhd-hub-migrated"
PROTECTED_LABELS = ("bug", "security", "enhancement", "pinned", "tracker", "release")


def _policy_entry(value: str) -> str:
    value = value.strip()
    if not value or not value.isprintable():
        raise ValueError("must be nonempty printable text")
    return value


PolicyEntry = Annotated[str, Field(max_length=120), AfterValidator(_policy_entry)]
PolicyEntries = Annotated[list[PolicyEntry], Field(max_length=100)]
PolicyDays = Annotated[int, Field(strict=True, ge=1, le=3650)]


class ScanPolicy(Contract):
    selector: ScanSelector = "all_open"
    labels: PolicyEntries | None = None
    include_closed: StrictBool = False
    max_pages: Annotated[int, Field(strict=True, ge=1, le=MAX_SCAN_PAGES)] = MAX_SCAN_PAGES
    eligible_title_prefixes: PolicyEntries = Field(default_factory=lambda: ["[ADHD]"])
    eligible_labels: PolicyEntries | None = None


class ProtectionPolicy(Contract):
    labels: PolicyEntries = Field(default_factory=lambda: list(PROTECTED_LABELS))
    issues: Annotated[list[IssueNumber], Field(max_length=1000)] = Field(default_factory=list)
    external_participants: Literal[True] = True
    linked_pull_requests: Literal[True] = True
    milestones: Literal[True] = True
    allow_overrides: StrictBool = True
    recent_activity_days: PolicyDays = 7
    stale_days: PolicyDays = 90
    protected_default: Literal[Disposition.skip, Disposition.mirror, Disposition.reference] = (
        Disposition.skip
    )


class RemotePolicy(Contract):
    allow_close: StrictBool = False
    allowed_labels: PolicyEntries = Field(default_factory=lambda: [MIGRATION_LABEL])
    label: PolicyEntry = MIGRATION_LABEL
    comment: StrictBool = True
    comment_template: Literal["default"] = "default"
    close_reason: Literal["not_planned"] = "not_planned"
    max_closes_per_run: Annotated[int, Field(strict=True, ge=1, le=MAX_REMOTE_ITEMS)] = (
        MAX_REMOTE_ITEMS
    )
    require_backup: StrictBool = False

    @model_validator(mode="after")
    def label_is_allowed(self):
        if self.label not in self.allowed_labels:
            raise ValueError("remote label must be in allowed_labels")
        return self


class BacklogAiPolicy(Contract):
    allowed: StrictBool = False
    private_repo_content: StrictBool = False
    include_comments: Literal[False] = False


class HealthPolicy(Contract):
    enabled: StrictBool = True
    open_adhd_issue_threshold: Annotated[int, Field(strict=True, ge=1, le=1000)] = 20
    adhd_ratio_threshold: Annotated[float, Field(strict=True, ge=0, le=1)] = 0.5
    mirrored_inactive_days: PolicyDays = 30
    snooze_days: PolicyDays = 30


class BacklogPolicy(Contract):
    version: Literal[1] = 1
    scan: ScanPolicy = Field(default_factory=ScanPolicy)
    trusted_authors: PolicyEntries | None = None
    protect: ProtectionPolicy = Field(default_factory=ProtectionPolicy)
    modes_allowed: Annotated[set[Disposition], Field(min_length=1, max_length=5)] = Field(
        default_factory=lambda: set(Disposition)
    )
    default_disposition: (
        Literal[Disposition.skip, Disposition.mirror, Disposition.migrate] | None
    ) = None
    remote: RemotePolicy = Field(default_factory=RemotePolicy)
    ai: BacklogAiPolicy = Field(default_factory=BacklogAiPolicy)
    health: HealthPolicy = Field(default_factory=HealthPolicy)

    @model_validator(mode="after")
    def defaults_are_allowed(self):
        selected = {Disposition.skip, self.protect.protected_default}
        if self.default_disposition is not None:
            selected.add(self.default_disposition)
        if not selected.issubset(self.modes_allowed):
            raise ValueError("modes_allowed must permit skip and all default dispositions")
        return self


class ScanRequest(Contract):
    project_slug: Annotated[str, Field(min_length=1, max_length=128)]
    selector: ScanSelector = "all_open"
    include_closed: bool = False


class Repository(Contract):
    provider: Literal["github", "gitea"]
    host: str
    owner: str
    repo: str


class SourceIdentity(Repository):
    number: IssueNumber


class Continuity(Contract):
    goal: ContinuityText | None = None
    focus: ContinuityText | None = None
    next_steps: Annotated[list[NextStep], Field(max_length=3)] = Field(default_factory=list)
    blocked_reason: ContinuityText | None = None
    resume_step: ContinuityText | None = None


class ScanItem(Contract):
    identity: SourceIdentity
    canonical_url: str
    title: str
    state: Literal["open", "closed"]
    updated_at: datetime | None = None
    body_hash: str
    source_revision: str
    labels: list[str]
    milestone: str | None = None
    author_role: Literal["trusted", "external"]
    comment_count: int
    structured: Continuity
    goal_key: str | None = None
    security_mention: bool = False
    linked_thread_id: str | None = None
    linked_role: Literal["primary"] | None = None
    linked_import: bool = False
    source_conflict: bool = False
    inbox_match: bool = False
    references: list[int] = Field(default_factory=list)
    tracked_tasks: bool = False
    protection_flags: list[ProtectionFlag] = Field(default_factory=list)
    kind: IssueKind = IssueKind.unknown
    completed: bool = False
    stale: bool = False


class ScanSummary(Contract):
    schema_version: Literal[1] = VERSION
    scan_id: str
    project_slug: str
    repository: Repository
    private: bool = True
    repository_id: str | None = None
    selector: str
    include_closed: bool
    status: Literal["queued", "running", "completed", "partial", "failed", "cancelled"]
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    issue_count: int = 0
    pages_read: int = 0
    listing_complete: bool | None = None
    detail_limited_count: int = 0
    truncated: bool = False
    error_code: str | None = None
    retry_after_seconds: int | None = None
    counts_by_kind: dict[IssueKind, int] = Field(default_factory=dict)
    protected_count: int = 0
    cluster_count: int = 0
    policy_hash: str
    policy_revision: str | None = None
    policy: BacklogPolicy | None = None


class NewThread(Contract):
    kind: Literal["new_thread"]


class ExistingThread(Contract):
    kind: Literal["existing_thread"]
    thread_id: Annotated[str, Field(min_length=1, max_length=64)]


class ClusterDestination(Contract):
    kind: Literal["cluster"]
    issue_number: IssueNumber


Destination = Annotated[
    NewThread | ExistingThread | ClusterDestination, Field(discriminator="kind")
]


class Recommendation(Contract):
    disposition: Disposition = Disposition.skip
    destination: Destination | None = None
    relationship: Relationship = Relationship.uncertain
    evidence: list[str] = Field(default_factory=list)
    cluster_key: IssueNumber | None = None
    workstream_key: IssueNumber | None = None
    candidate_thread_ids: list[str] = Field(default_factory=list)


class AiRequest(Contract):
    issue_numbers: Annotated[list[IssueNumber], Field(max_length=1000)] | None = None


class CandidateThreadRef(Contract):
    kind: Literal["candidate_thread"]
    ref: ShortText


class ClusterRef(Contract):
    kind: Literal["cluster"]
    ref: ShortText


AiDestination = Annotated[NewThread | CandidateThreadRef | ClusterRef, Field(discriminator="kind")]


class AiSuggestion(Contract):
    ref: ShortText
    disposition: Disposition
    destination: AiDestination | None = None
    outcome_relationship: Relationship
    related_refs: Annotated[list[ShortText], Field(max_length=10)] = Field(default_factory=list)
    evidence: Annotated[list[ShortText], Field(max_length=5)] = Field(default_factory=list)
    reasoning_summary: ContinuityText = ""
    proposed_labels: Annotated[list[ShortText], Field(max_length=5)] = Field(default_factory=list)
    suggested_title: Annotated[str, Field(max_length=120)] | None = None
    suggested_continuity: Continuity | None = None
    uncertainty: Literal["low", "medium", "high"]
    missing_prerequisites: Annotated[list[ShortText], Field(max_length=5)] = Field(
        default_factory=list
    )
    protection_flags: Annotated[list[ProtectionFlag], Field(max_length=len(ProtectionFlag))] = (
        Field(default_factory=list)
    )
    workstream: ShortText | None = None
    source_status: Literal["possibly_stale", "possibly_superseded", "current", "unknown"] = (
        "unknown"
    )


class Advisory(Contract):
    suggestion: AiSuggestion
    destination: Destination | None
    related_issues: list[IssueNumber]
    conflicts_with_protection: bool


class RecommendationItem(Contract):
    issue: ScanItem
    deterministic: Recommendation
    ai_status: str = "skipped"
    ai: Advisory | None = None
    ai_protection_flags: list[ProtectionFlag] = Field(default_factory=list)


class ScanPage(Contract):
    schema_version: Literal[1] = VERSION
    items: list[RecommendationItem]
    next_cursor: str | None


class JobReceipt(Contract):
    schema_version: Literal[1] = VERSION
    job_id: str


class ScanReceipt(JobReceipt):
    scan_id: str


class CancelReceipt(Contract):
    schema_version: Literal[1] = VERSION
    cancel_requested: Literal[True] = True


class DraftFields(Continuity):
    title: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    labels: Annotated[list[ShortText], Field(max_length=5)] = Field(default_factory=list)
    workstream: ShortText | None = None


class DraftItem(Contract):
    issue_number: IssueNumber
    source_revision: str
    disposition: Disposition
    disposition_source: Literal["deterministic", "ai_accepted", "operator"] = "deterministic"
    destination: Destination | None = None
    proposed_fields: DraftFields = Field(default_factory=DraftFields)
    protection_flags: list[ProtectionFlag]
    protection_override: str | None = None
    ai_status: str = "skipped"
    ai: Advisory | None = None


class DraftPlan(Contract):
    schema_version: Literal[1] = VERSION
    plan_id: str
    scan_id: str
    project_slug: str
    policy_hash: str
    state: Literal[
        "draft",
        "awaiting_local_approval",
        "applying_local",
        "interrupted",
        "local_applied",
        "local_partial",
        "awaiting_remote_approval",
        "reconciling_remote",
        "reconciled",
        "remote_recovered",
        "remote_partial",
    ] = "draft"
    version: int = 1
    items: list[DraftItem]


class DraftRequest(Contract):
    scan_id: Annotated[str, Field(min_length=1, max_length=64)]


class Override(Contract):
    reason: Annotated[str, Field(min_length=1, max_length=300)]


class DraftEdit(Contract):
    issue_number: IssueNumber
    disposition: Disposition | None = None
    destination: Destination | None = None
    proposed_fields: DraftFields | None = None
    protection_override: Override | None = None
    accept_ai: bool = False


class DraftPatch(Contract):
    expected_version: Annotated[int, Field(ge=1)]
    items: Annotated[list[DraftEdit], Field(min_length=1, max_length=1000)]


class PhaseSelection(Contract):
    phase: Literal["local", "remote"] = "local"
    issue_numbers: Annotated[list[IssueNumber], Field(max_length=MAX_REMOTE_ITEMS)] = Field(
        default_factory=list
    )
    refresh_source: Override | None = None


class OperationSummary(Contract):
    id: str
    plan_id: str
    project_slug: str
    phase: Literal["local", "remote", "detach", "reopen"]
    status: Literal["queued", "running", "interrupted", "cancelled", "completed", "completed_with_failures"]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class HistoryPage(Contract):
    schema_version: Literal[1] = VERSION
    operations: list[OperationSummary]
