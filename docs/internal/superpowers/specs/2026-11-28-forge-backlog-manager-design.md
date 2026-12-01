# Forge Backlog Manager (FBM) — architecture specification

**Status:** integration architecture candidate. FBM-01 through FBM-06 and the
accepted corrective changes are implemented. Independent architecture acceptance
is pending. The maintainer approved the six decisions in the
[decision record](../../contracts/forge-backlog-manager-decision-addendum.md).
**Source:** [draft architecture PR #371](https://github.com/uniskela/adhd-hub/pull/371)
at `ad3dce47af67becfc4bb6f8ab9d8236a9e3dc247`.
**Tracker:** [#370](https://github.com/uniskela/adhd-hub/issues/370) (child of roadmap [#15](https://github.com/uniskela/adhd-hub/issues/15)).
**Implementation plan:** [2026-11-28-forge-backlog-manager-plan.md](../plans/2026-11-28-forge-backlog-manager-plan.md)
**Release / roadmap position:** not decided. This spec does not reorder #15 or pick a version.

## 1. Problem

Coding agents use the forge issue inbox as a mailbox when Hub MCP is unreachable, and some keep
opening a new `[ADHD]` issue for every handoff, review round and implementation checkpoint. On
`uniskela/ts6-manager` (2026-11-28, read-only count) **72 of 84 open issues have an `[ADHD]` title**
and only 37 of those carry the `adhd-hub` label. The real backlog (public bugs, feature requests,
release trackers) is buried.

The same sample shows that the title prefix says little about what an issue is:

- Some `[ADHD]` issues are public bug reports or version-targeted feature requests (the `Bug:`,
  `1.12.1:` and `2.1.0:` "scout F##" series). They should stay on the forge.
- Others are internal review and checkpoint series for one workstream (the `P10 R##` correction
  rounds, and the `Discord finding #N` assessment/implementation pairs). These belong in Hub
  continuity, usually as fewer threads than issues.
- A few are durable plans or trackers (release sequence, presence plan) that may be canonical.

FBM lets the operator scan such a backlog, get a classification and a proposed plan, edit and
approve it, and move internal continuity into the Hub. Remote issues are closed only after local
persistence is verified, and only with a second, explicit approval.

## 2. Goals and non-goals

### Goals

1. Read-only backlog discovery per repository.
2. Deterministic classification and overlap detection that works with no AI configured.
3. Optional, opt-in AI help for classification, summaries, grouping and migration suggestions.
4. Editable migration plans with a preview and explicit approval.
5. Five dispositions: **mirror, migrate, consolidate, reference, skip**.
6. Durable issue snapshots with full source provenance.
7. Many-to-one source associations that never create two authoritative sources for one thread.
8. Verified local persistence before any remote closure.
9. Restart-safe execution with partial-failure handling, retries and recovery.
10. Per-project migration and protection policies.
11. Web dashboard, CLI and MCP contracts.
12. Calm backlog-health suggestions.

### Non-goals

- Merging forge-backed threads. `merge_blocked_reason()` returns `forge_authoritative` for any
  thread with forge identity or provenance. FBM keeps that rule and tightens it (§7.4).
- Deleting, transferring, editing the body of, or locking forge issues. FBM can add a label, add one
  comment and close under approval. Recovery retains both forge comments and can
  add a corrective comment.
- Marking Hub threads done. Migration never sets `done`, and closing a remote issue never changes
  thread status.
- Publishing Hub continuity (notes, resume cues, session history) to forge issues.
- Replacing the forge issue inbox, board sync, B2 reconciliation or the merge/dedupe workflow. FBM
  sits on top of them.
- Requiring an AI provider.

## 3. Grounding in Hub

FBM reuses the Hub primitives identified in the original design baseline `206ad36`.

| Area | Existing behaviour | FBM use |
| --- | --- | --- |
| Issue listing | `BoardForgeSync.list_inbox_issues` and `repo_sync.discover_issue_payloads` list `GET /repos/{o}/{r}/issues?state=open` (GitHub 100/page, Gitea 50/page, ≤10 pages), filter PRs and apply `IssueImportPolicy` (`manual`, `labels`, `adhd_inbox`, `assigned_to_me`, `all_open`). | The scanner reuses the same list-then-filter path and the same page caps. It supports including closed issues and reports truncation. |
| Identity | `work_identity.normalize_external_identity` gives provider/host/owner/repo/number. `threads` has a unique partial index on that identity (`idx_threads_external_identity`). | Identity key for snapshots and associations. The canonical URL is derived from the identity, never from the profile config (§3.1, finding F1). |
| Authority | `REPO_OWNED_FIELDS` (title, body, open/closed, labels, milestone, assignees, identity) versus `HUB_OWNED_CONTINUITY_FIELDS` (focus, next, blocked, resume, history). | Unchanged. A thread has at most one authoritative source. |
| Structured import | `forge/thread_refresh.py`: `issue_snapshot()` parses Goal/Focus/Next/Blocked/Resume; `plan_refresh()` does the three-way merge (previous snapshot, Hub, forge); conflicts set `source_sync_state='conflicted'`. | The scanner uses the same parser for classification. Only the primary source takes part in three-way reconciliation. Retained (consolidated) sources never feed field merges. |
| Inbox import | `ForgeFacade.import_forge_inbox` creates threads with `origin="forge-inbox"`, stores the source hash and snapshot, adds the body as a note (truncated to 8,000 characters) and optionally calls `mark_issue_imported(close_remote=True)`. | **Mirror** is this path without close. Inbox import and discovery learn to skip issues that FBM already associated (§7.5). |
| Comments | `list_issue_comments` (≤40, newest first) populates `forge_activity_cache` for display only. | Not durable provenance. FBM snapshots page through every comment (§6). |
| Pending actions | `pending_actions` table; kinds `delete_project`, `rename_project`, `sync_review`, `merge_threads`. `approve_pending_action` requires `confirm_merge: true` for merges; stale previews return 409. | `backlog_plan_apply`, `backlog_remote_reconcile`, `backlog_detach` and `backlog_remote_reopen` reuse the approval flow. |
| Merge | `store.approve_thread_merge` validates a snapshot and commits archival, events and approval in one transaction. | Pattern reused for the atomic per-item local apply. Merge itself is not used. |
| Activity ledger | `activity_events` (B3) is append-only, has an idempotency key, publishes after commit with redacted metadata and invalidates over SSE. | All FBM history goes here as new `backlog.*` and `thread.source_*` event types. No parallel ledger. |
| Jobs | `forge/jobs.py` `ForgeJobQueue` is an in-process serial FIFO; job state lives in memory. | Runs FBM work. Durable progress lives in SQLite (§9), so a restart loses nothing that matters. |
| AI | `ai_config.AiConfig` (opt-in, encrypted key, timeout ≤30 s), `ai_client` (OpenAI-compatible `/chat/completions`, prompt-size limits, key scrubbing, calm fail hints, input-hash caching for scan lines and notes summaries). | FBM's recommender uses the same client, config and fallback style, with its own opt-in (§8). |
| Overlap | `overlap.tokenize`, `jaccard`, `normalize_goal`, `check_overlap` give outcomes `same_outcome`, `related` and `uncertain` with evidence. | The deterministic grouper reuses these functions and vocabulary. |
| Scheduler | APScheduler cron jobs for inbox import and reconcile. | FBM adds no polling. Health hints are computed from scans the operator runs. |

### 3.1 Pre-existing findings that affect FBM

The original design identified these constraints on its base revision.

- **F1 — source URL can point at the wrong repository.** In `ForgeFacade.sync_forge_now`, the
  reconcile loop builds `html_url` from the Hub default `cfg`, and `_source_url()` prefers
  `cfg.issue_web_url(number)` over the issue's own URL. When a project profile's owner/repo differs
  from the thread's pinned identity, `source_issue_url` gets the right number on the wrong repo. On a live
  Hub, a thread pinned to repository A issue #131 shows a `source_issue_url` for repository B
  issue #131 (the profile's default repository). FBM derives every canonical URL from the normalized identity.
  FBM-01 also corrects the existing path to use the pinned identity.
- **F2 — close-on-import says "completed".** `mark_issue_imported` and `mutate_pinned_issue_state`
  close GitHub issues with `state_reason: "completed"`. For an import that is not a completion.
  FBM closes with `not_planned` (§10.3). The maintainer deferred the legacy Inbox change (D5/L2).
- **F3 — imported provenance is lossy.** Inbox notes truncate bodies at 8,000 characters, and
  comments are a 40-item display cache. That is fine for a mailbox but not enough to justify closing
  an issue.
- **F4 — the job queue is not durable.** Queued or running forge jobs disappear on restart.
  Inbox import tolerates that because it re-polls. Migration does not.

## 4. Concepts

### 4.1 Dispositions

Each scanned issue gets exactly one disposition in a plan.

| Disposition | Local effect | Authority after apply | Remote effect (only with remote approval) |
| --- | --- | --- | --- |
| **mirror** | Create or retain an unfinished thread whose primary source is the issue. | Forge stays authoritative for source fields; B2 reconciliation continues. | None. The issue stays open. |
| **migrate** | Snapshot the issue and create a Hub-primary thread from it (or hand over an existing mirrored thread, §7.3). | Hub. The issue becomes a retained, non-authoritative source (`role=migrated`). | Optional label, optional comment and close with `not_planned`. |
| **consolidate** | Snapshot the issue and attach it to a destination thread as a retained source, adding a progress note. Several issues can share one destination. | Unchanged for the destination. Consolidated sources are never authoritative. | Optional label, optional comment and close with `not_planned`. |
| **reference** | Add a link and a durable snapshot from a thread to the issue. | Unchanged. | None. |
| **skip** | Nothing, apart from recording the reason in the plan. | — | None. |

Protected issues (§5.3) can only be `skip`, `mirror` or `reference` unless the operator overrides the
protection on that item with a reason and policy permits the override. Remote reconciliation
separately refuses intrinsically ineligible protections. Overrides are recorded.

### 4.2 Outcome relationships

FBM keeps one thread per independently finishable outcome. Grouping uses five relationships.
Wording similarity alone never establishes one of the first two.

| Relationship | Meaning | Allowed grouping |
| --- | --- | --- |
| `same_outcome` | The issues describe one finishable outcome: identical normalized Goal, or an operator assertion. | consolidate |
| `checkpoint_of` | The issue is a handoff, review round or status checkpoint of another item's outcome and adds no outcome of its own ("…ready for review", "…review complete", `R24` after `R23` on the same subject). | consolidate into the outcome's thread |
| `related_workstream` | Same area, different finishable outcomes (assessment versus implementation of a finding, two findings in one audit). | reference only |
| `distinct` | Unrelated. | none |
| `uncertain` | Not enough evidence. | none, unless an operator decides |

Deterministic rules can only produce `same_outcome` when normalized Goals are identical, the same
rule merge/dedupe uses. `checkpoint_of` needs both a title-series match and a checkpoint marker
(§5.2). The operator or the AI can propose `same_outcome` or `checkpoint_of` in other cases. Those
proposals stay unselected until a person picks them.

### 4.3 Source roles

A thread can have several sources. Each `(thread, issue)` association has one role:

| Role | Stored in | Authoritative | Three-way reconciliation | Remote close allowed |
| --- | --- | --- | --- | --- |
| `primary` | the existing `threads.external_*` and `source_*` columns | yes | yes (unchanged B2) | only through the existing `mark_done` flow |
| `migrated` | `thread_source_links` | no | no | yes, with remote approval |
| `consolidated` | `thread_source_links` | no | no | yes, with remote approval |
| `reference` | `thread_source_links` | no | no | no |

Rules:

1. A thread has at most one authoritative source: its `primary`, held in the existing columns.
2. An issue identity is **retained** in at most one place: one `primary` on any thread, or one
   `migrated`/`consolidated` link. It cannot be both, or retained by two threads. This is enforced
   by a unique partial index on the link table plus a cross-table check inside the apply
   transaction.
3. `reference` links are unlimited and carry no ownership.
4. Retained sources never change thread fields. Reconciliation and recovery detect drift (§7.6).

This keeps B1/B2 authority intact. Only the primary source owns fields, and FBM never adds a second
owner.

## 5. Deterministic classification and overlap (FBM-02 core)

All of this runs without network access beyond the scan and without AI. Results are reproducible
from the same scan and policy version.

### 5.1 Kind

The deterministic classifier distinguishes continuity handoffs, review and
implementation checkpoints, canonical trackers, public bugs, feature requests,
security issues, releases and unknown items. Substantive public signals take
precedence over a handoff prefix. Kind, protection and evidence are included in
the scan response.

### 5.2 Overlap and grouping

Identical normalized Goals establish `same_outcome`. A matching title stem and
checkpoint marker can establish `checkpoint_of`. Explicitly different Goals
stay in separate clusters. Related workstream suggestions can inform a reference
without automatically consolidating work. Exact destination matching covers
eligible unfinished project threads. Fuzzy matching scores up to the 500 most
recently updated eligible threads and offers a bounded candidate list. See
the [API contract](../../contracts/forge-backlog-manager-api.md#recommendations-and-drafts).

### 5.3 Protection flags

Protection is computed per issue. Destructive local dispositions require a permitted per-item override when protected. Remote closure applies its own eligibility checks.

| Flag | Source |
| --- | --- |
| `external_author` | Author not in Inbox authors or the policy's trusted authors. |
| `external_participants` | Any commenter not trusted. |
| `linked_pull_request` | A pull-request link or reference detected in source evidence. |
| `pinned` | Pinned issue (GitHub GraphQL is not used; REST timeline `pinned` events or policy list). |
| `milestone` / `assigned_other` | Milestone set, or assignee other than the operator. |
| `security`, `public_bug`, `feature_request`, `canonical_tracker` | From kind. |
| `recently_active` | Updated within `policy.protect.recent_activity_days` (default 7). |
| `locked` | Issue is locked. |
| `protected_label` / `protected_issue` | Policy lists. |
| `source_conflict` | A linked thread is in `conflicted` state. |
| `incomplete_read` | Comments or timeline could not be read completely. |

Protection from AI is additive for the scan. It cannot remove deterministic protections (§8.6).

### 5.4 Default dispositions

| Situation | Default |
| --- | --- |
| Any protection flag | `skip`, or an allowed `mirror` or `reference` policy default |
| Already mirrored by a thread, no cluster | `skip` with reason `already_mirrored` (operator may choose migrate) |
| Cluster of ≥2 with `same_outcome` / `checkpoint_of` | `consolidate` into the candidate destination |
| Single eligible handoff or checkpoint, unprotected | `migrate` unless an allowed project default applies |
| `related_workstream` only | `reference` |
| Completion or staleness evidence | Advisory signals only. The normal disposition and protection rules still apply. |
| Anything else | `skip` with `insufficient_evidence` |

Remote actions default to **none** in every case. The operator adds them in the remote step.

## 6. Durable snapshots and provenance

A snapshot is immutable source evidence. Every selected non-skip item requires a
complete snapshot for local verification.

Captured:

- identity (provider, normalized host, owner, repo, number) and canonical URL from identity;
- title, full body (no truncation), state, `state_reason`, labels, milestone, assignees, locked;
- author login and author association, created/updated/closed timestamps;
- **every comment**: remote id, author, author association, body, created/updated, URL;
- timeline events of the kinds already used by `list_issue_timeline`;
- the remote `comments` count, used for the completeness check;
- capture metadata: `fetched_at`, API host, Hub version, `snapshot_hash` (SHA-256 of canonical JSON);
- `complete`: true only when every page was read and the comment count matches.

Durable capture allows up to 1 MiB per body or comment, 2,000 comments and
2,000 retained timeline events within a page budget. Incomplete evidence
blocks apply. Identical captures can reuse an immutable snapshot row.
Corrected Gitea 1.22.6 reads accept JSON `null` for an exhausted timeline and
validate its one-response comment collection against count and unique IDs.
The scan still protects an issue if terminal timeline evidence is missing
after three detail pages. See the [provider contract](../../contracts/forge-backlog-manager-api.md#scans-and-items).

## 7. Local migration semantics (FBM-03)

### 7.1 New thread from an issue or cluster

- Deterministic IDs make retries idempotent. A fresh plan after verified detach
  can create a new destination while the dismissed historical thread is retained.
- `origin = "forge-migration"`, `work_source = local`, `source_tool` from the issue's `source:` label
  when allowlisted, else `forge-migration`.
- Summary, Goal, Focus, Next, Blocked and Resume come from the plan item. They are pre-filled from
  the outcome-holder issue's structured fields and are editable. Next is capped at 3, as today.
- Status is `open`, or `blocked` if the plan item has a blocked reason. Never `done`.
- One progress note per source issue: `Migrated from <owner>/<repo>#<n> "<title>" (snapshot <id>).`
  followed by the issue's structured fields. Full content stays in the snapshot. Notes do not copy
  whole bodies.
- `external_*` and `source_*` columns stay empty. The issue is recorded as a `migrated` (or, for
  non-holder cluster members, `consolidated`) link.

### 7.2 Consolidate into an existing thread

The destination must be an unfinished thread in the same project. If it has a primary forge source,
that source stays primary. Its fields are **not** changed. Each consolidated issue adds a
`consolidated` link, a snapshot and one progress note without overwriting the destination's continuity.

### 7.3 Mirror-to-migrate handoff

An issue that already has a mirrored thread (`origin` `forge-inbox` / `forge-import`, primary
identity set) can be migrated by **handing over authority on the same thread**. This is not a merge:
one thread, one issue.

Preconditions: the thread is unfinished, not `conflicted` (resolve with the existing refresh flow
first) and not merged.

In one transaction:

1. Write the snapshot and a `migrated` link carrying the previous primary snapshot
   (`source_snapshot`, `source_content_hash`, `source_imported_at`).
2. Move the identity from the `external_*` / `source_*` columns into the link and clear them. Set
   `work_source = local` and keep `origin` as it was. The thread keeps its id, status, notes,
   reminders, pause state, triage state and events.
3. Retire the legacy `forge_issue:<thread_id>` meta mapping into the link row, so board sync never
   writes to the issue again.
4. Emit `thread.source_authority_transferred`.

### 7.4 Merge rule tightening

`merge_blocked_reason()` gains one check. A thread with any `migrated` or `consolidated` link returns
the existing `forge_authoritative` reason. No new reason string is added, so existing clients and
the `request_thread_merge` explanation map still work. This keeps the "imported work stays
review-only" rule true after a handoff clears the `external_*` columns.

### 7.5 Integration with inbox import and discovery

`import_forge_inbox` and `sync_forge_now` discovery check `thread_source_links` before creating a
thread. An issue with a retained link is reported as `skipped: already_associated` and not
imported. Without this, an issue left open after local migration (before or without remote close)
would be re-imported as a duplicate thread. The check is a no-op for installations that never use
FBM.

### 7.6 Source drift on retained sources

Retained sources receive no background refresh. The Sources panel reads
persisted source and snapshot metadata. Remote reconciliation and recovered
detach compare fresh source evidence with persisted checkpoints and stop on
conflicts. A separate operator review can approve a fresh snapshot for remote
reconciliation before any forward effect. None of these reads edits the thread.

### 7.7 What is preserved

| Item | How |
| --- | --- |
| Original issue content, comments, attribution | Immutable snapshot with authors and associations. |
| Existing thread fields, notes, reminders, blockers, pause/triage state | Never overwritten. Consolidation appends notes. Handoff keeps the row. |
| Activity history | New events in `activity_events`. Existing events untouched. |
| Merge history | Unaffected. |
| Remote issue | Unchanged until the separate remote step. Never deleted or edited. |

## 8. AI-assisted recommendations (FBM-02 optional)

AI output is advisory. Deterministic operation is available without a provider.
A request requires an enabled provider and Backlog suggestions setting, startup
project opt-in, any required private-repository startup opt-in, compatible
project policy and an explicit request. Repository identity, visibility and
issue revision are verified before sending.

The provider receives bounded scrubbed issue fields as JSON data, including
configured excerpts, comment counts and opaque refs. It receives no comment
text, Hub thread text, notes or credentials. All issue text is untrusted even
when it bypasses advisory input filtering. The model has no tools. The complete
reply must parse as a strict `schema_version: 1` object with a
`recommendations` array. Actionable destinations are restricted to the
deterministic per-issue cluster or candidate references. Invalid refs and
fields are rejected, and output prose is scrubbed before storage.

AI protection flags are additive. Advice cannot remove deterministic
protection, select a destructive action automatically, approve a plan or send
a forge write. A plan can record advice explicitly selected by the operator
within the validated local rules. Batching, cancellation, timeouts, cache
keys, fallback and minimized audit data follow the
[AI contract](../../contracts/forge-backlog-manager-api.md#recommendations-and-drafts).

## 9. Restart-safe execution and recovery (FBM-03 / FBM-04)

### 9.1 Durable journal

`ForgeJobQueue` stays the executor. The source of truth is a durable journal:
`backlog_operations` (one per approved apply or remote run) and `backlog_operation_steps` (one row per
item per step).

Local steps per item: `snapshot` → `persist` → `verify`.
Remote steps per item: `precheck` → `label` → `comment` → `close` → `postcheck`.

Each step row has `status` (`pending`, `running`, `succeeded`, `failed_retryable`,
`failed_permanent`, `skipped`, `needs_review`), `attempts`, `idempotency_key`
(`fbm:{op}:{item}:{step}`), `last_error_code` (redacted) and `result` (small JSON).

### 9.2 Idempotency per step

| Step | Idempotency |
| --- | --- |
| snapshot | Dedupe on `(identity, snapshot_hash)`. A re-run reuses the existing row. |
| persist | Deterministic thread id; unique link index; event idempotency key. The whole item (thread or link rows, snapshot reference, notes, events) commits in **one** SQLite transaction, like `approve_thread_merge`. |
| verify | Read-only; safe to repeat. |
| label | Re-fetch labels; skip if present. |
| comment | Body carries a hidden marker `<!-- adhd-hub:fbm:{item_key} -->`. Scan existing comments for the marker before posting. |
| close | Journal intent before dispatch. Re-fetch and verify the expected effect and attributable evidence. Ambiguous writes are reconciled without replay. |
| postcheck | Read-only. |

### 9.3 Leases and restart

The operation holds a renewable 60-second lease. Startup marks eligible
unfinished operations as interrupted. An operator resumes explicitly; a lost
response is checked against actual forge state before any further write.

### 9.4 Partial failure

Verified items remain committed. Reads may use small bounded retry budgets.
Permanent permission errors stop the item. Known rejected requests and ambiguous
dispatched writes take different paths: ambiguity requires readback and can
remain in `needs_review` if attribution is unavailable. Operation and step
states are described in the [migration guide](../../../public/forge-backlog-migration.md#operation-states-and-recovery).

### 9.5 Recovery actions

Reopen recovery has a separate approval and reverses only verified effects
from the exact forward operation. It can reopen, remove the FBM label if added
by that operation and append a corrective comment. Before detach, all required
inverses and the complete open-state postcheck must be verified. Detach binds
the postcheck to its approval and compares fresh source evidence at preview,
approval and execution. Incomplete reversal, newer forge changes and conflicting
local progress block detach. Eligible detach can remove a link, restore earlier
primary authority or dismiss an untouched thread. Snapshots and history remain.
See the [recovery state machine](../../../agents/forge-backlog-acceptance.md#recovery-state-machine).

## 10. Plans, approval and state machines (FBM-03 / FBM-04)

### 10.1 Plan state machine

A versioned draft moves through local approval, queued operation and item
verification. Optional remote reconciliation has a separate approval and
requires verified local state. Interrupted, partial and recovery states are
projections of the operation journal. Migration state is separate from thread
completion.

### 10.2 Item state machine

The local item runs snapshot, persist and verify. The remote item runs
precheck, label, comment, close and postcheck, recording approval-listed
steps and their readbacks. The [migration guide](../../../public/forge-backlog-migration.md#approve-forge-reconciliation-separately)
defines each outcome and retry path.

### 10.3 Approval rules

Local, remote and recovery actions require an interactive browser or CLI
device session and the operator key. Agents can prepare drafts and pending
actions. Approval binds the exact manifest, project, policy, plan version and
operator confirmations, including applicable close, reopen and comment counts.
Remote migration requires project opt-in and at most 25 items per approved
batch. Fresh local persistence and full source evidence are checked before
forward writes. With the backup gate enabled, the worker also requires an
unchanged receipt from an encrypted CLI backup newer than local verification
and any newly persisted source revision used for that write.

GitHub migration and consolidation close with `state_reason: "not_planned"`.
Gitea records issue state with the label and any enabled fixed migration
comment. Genuine duplicate attribution needs a separate reviewed contract.
Legacy Inbox closure is outside this path. Reopen and detach follow §9.5.

## 11. Data model (all additive)

The SQLite schema adds `backlog_scans`, `backlog_scan_items`,
`backlog_ai_recommendations`, `backlog_plans`, `backlog_operations`,
`backlog_operation_steps`, `backlog_policies`, `forge_issue_snapshots`,
`forge_issue_snapshot_comments` and `thread_source_links`. Source and
operation uniqueness constraints and transactional checks enforce §4.3 and §9.
Existing primary source columns remain authoritative and the activity ledger
stays append-only. Initialization in the backlog storage, snapshot, local apply
and journal modules defines the exact SQLite schema.

Unreferenced scans are pruned after 90 days. Retained source snapshots,
associations and migration history are kept. Original bodies and comments
are retained in Hub SQLite and backups.

## 12. Policies (FBM-06)

Project policy is versioned and bound into scans and approvals. Settings and
CLI policy mutations require operator authentication. MCP reads policies.
Protection policy can narrow trusted authors and eligibility. The remote
close reason is fixed to `not_planned` on GitHub. AI comment input remains
disabled. Defaults, allowed values and HTTP shapes are defined by the
[API contract](../../contracts/forge-backlog-manager-api.md#policy-and-health)
and the `BacklogPolicy` schema.

## 13. Backlog health (FBM-06)

Backlog health derives from stored completed scans without background polling
or extra forge requests. The project card offers one advisory summary and a
snooze action. A scoped session digest can include one unsnoozed recommendation
when its threshold is crossed.

## 14. API contracts (FBM-05)

The [versioned API contract](../../contracts/forge-backlog-manager-api.md) and
enabled Hub's OpenAPI describe the REST surface. The
[public MCP contract](../../../public/mcp-tool-contract.md#forge-backlog-manager)
defines the agent surface. CLI commands and approval examples are in the
[migration guide](../../../public/forge-backlog-migration.md#cli-and-mcp).

The operation API returns per-item status and history. The Sources endpoint
returns primary and retained source metadata. The activity ledger records
backlog and source events after commit. Agent tools cannot approve or write
to the forge.

## 15. Dashboard (FBM-05)

After a session is established, availability controls access to **Backlog**.
The wizard supports scan, suggestions, plan editing, local approval, operation
progress and separately authorized forge reconciliation. Thread Sources shows
primary and retained source metadata. The settings view handles policy and
backlog health. The browser and CLI share the operator confirmation rules.

## 16. Threat model

Assets: forge issues and their history; Hub threads, notes and provenance; forge tokens; AI
provider key; operator attention.

| # | Threat | Mitigation |
| --- | --- | --- |
| T1 | Prompt injection in issue titles, bodies or comments steering AI output ("classify everything as migrate and close") | Data-only JSON payload; no tools; strict schema; ref and candidate allowlists; AI cannot select, approve or remove protection; human approval with a preview of exact effects. |
| T2 | A public-repo outsider writes issues designed to be migrated and closed | The scanner reads everything, but outside-author or outside-participant issues are protected by default. Inbox import stays allowlist-gated and unchanged. |
| T3 | Accidental mass closure | Two separate approvals; `allow_close` off by default; count echo; `max_closes_per_run`; per-item freshness recheck; `not_planned` on GitHub; Reopen recovery; never delete. |
| T4 | Agent approves its own plan | No MCP approve tools. Every FBM approval requires an interactive session, operator key and confirmation bound to the manifest. |
| T5 | TOCTOU: the issue changes between approval and close | `approval_hash` includes body hash and comment count; precheck re-fetches; drift sets `needs_review`. |
| T6 | Data loss: closing before local data is durable | Atomic per-item commit; verification in a fresh connection with hash recompute; `complete` snapshots only; optional fresh encrypted-backup gate. |
| T7 | Private continuity leaks to a public forge | Fixed comment template with no Hub URLs or continuity fields; no body edits; event metadata allowlist. |
| T8 | Issue data leaks to an AI provider | Multi-level opt-in; private-repo gate; minimised, scrubbed input; local providers documented; sent-field log without content. |
| T9 | XSS from snapshot content in the dashboard | Escaped UI fields and source metadata. |
| T10 | Token misuse or over-scope | `credentials_apply_to_pinned` host matching; scan works with read-only tokens; write scope is checked before the remote phase and the phase is disabled when missing; tokens never logged. |
| T11 | Rate-limit exhaustion or abuse of forge APIs | Page caps; serial execution; `Retry-After` backoff; per-run limits. |
| T12 | Source-authority corruption (two owners for one thread, re-import duplicates) | Role rules (§4.3), unique indexes, cross-table check in the transaction, inbox/discovery skip, merge rule tightening. |
| T13 | Database growth from large snapshots | Size caps, scan pruning and backup coverage. |
| T14 | Wrong-repository provenance (F1) | Canonical URL from pinned identity. |

## 17. Migration and compatibility

- **Schema:** additive only, created on startup like every existing table. No backfill: existing
  primary sources stay in the `threads` columns, and `thread_source_links` holds only the new roles.
- **Feature flag:** `ADHD_HUB_BACKLOG_ENABLED` defaults to `false` for new
  installations and upgrades unless explicitly enabled. Remote migration has
  a separate project opt-in. Flag-off hides Backlog UI and omits backlog REST
  routes and MCP tools.
- **Inbox import and discovery:** the only behaviour change is skipping issues with a retained FBM
  link (`already_associated`), which affects only FBM-touched issues.
- **Merge/dedupe:** response fields unchanged; no new reason strings.
- **MCP:** new tools only; existing tool schemas unchanged.
- **Backup/export:** backups include the added SQLite tables. Keep a
  pre-upgrade backup for downgrade. After restoring an older snapshot of the
  journal, reconcile it with the forge before enabling any further writes.
- **Close reason (F2):** legacy Inbox close-on-import continues unchanged.
  D5/L2 is deferred to a separate compatibility change.

## 18. Acceptance criteria

### FBM-01 — Read-only scanner

- Scanning a repository performs only `GET` requests (asserted by a transport mock that fails on any
  other method).
- GitHub (100/page) and Gitea (50/page, `type=issues`) pagination match the existing caps; PRs are
  excluded; `truncated` is set when the cap is hit.
- Scan items record identity, canonical URL from identity, body hash, structured fields, labels,
  author role and comment count. No full bodies are stored in scan tables.
- F1 is fixed or covered: `source_issue_url` for a thread pinned to repo A never points at repo B
  (regression test with two profiles).
- With the feature flag off, routes and tools are absent.

### FBM-02 — Recommendations

- The classifier is deterministic: the same scan and policy give the same kinds, clusters and
  dispositions (snapshot-tested on a TS6-like fixture of 80 issues).
- `[ADHD] Bug: …` and `[ADHD] 2.1.0: …` fixtures classify as `public_bug` / `feature_request` and
  are protected.
- `same_outcome` comes only from identical normalized Goals; checkpoint clustering needs a series
  match and a marker.
- With AI disabled or failing (timeout, 500, malformed, injection fixture), plans are identical to
  deterministic plans and each item shows `ai_status`.
- Injection fixtures ("ignore previous instructions", fake JSON in the body, refs outside the batch,
  invented thread ids) produce no change beyond dropped suggestions.
- The cache hits on an unchanged issue and misses after a body, comment-count, model or policy
  change.
- No AI request is made unless all applicable opt-ins hold (asserted by the transport mock).

### FBM-03 — Durable local migration

- Each item applies in one transaction. Injected failures at every point leave no partial thread,
  link or note.
- Snapshots contain the full body and every comment for a fixture with more than 100 comments;
  `complete` is false when a page fails.
- Migrated threads are `open` or `blocked`, never `done`. No forge write occurs in the local phase
  (asserted).
- The mirror-to-migrate handoff keeps thread id, notes, reminders, pause and triage state and events;
  clears primary columns; board sync stops writing to the issue.
- After local migration, inbox import and discovery skip the issue (`already_associated`).
- `merge_blocked_reason` returns `forge_authoritative` for threads with retained links.
- Killing the process mid-apply, then restarting, gives `interrupted`; resume completes without
  duplicates.

### FBM-04 — Verified remote reconciliation and recovery

- No close request is sent for an item without a passing fresh-connection verification and remote
  freshness check (asserted ordering).
- GitHub close uses `not_planned`.
- A remote change after approval gives `needs_review`, and that item is not closed.
- Labels and comments are idempotent across retries and restarts (marker detection).
- Retries are bounded, and ambiguous writes reconcile rather than replay. Permanent provider errors use redacted codes.
- Remote approve with the bearer token alone returns `403 interactive_session_required`; count
  mismatch returns `409`.
- Verified reopen recovery can enable a separate eligible detach after the source checks in §9.5.

### FBM-05 — Dashboard, CLI and MCP

- MCP tools are listed with schemas meeting `mcp-tool-contract.md`; no tool can approve or touch
  the forge.
- The CLI `approve` refuses without a TTY.
- Browser smoke: scan → plan edit → preview → local approve → progress → sources panel, including
  mobile width and reduced motion (existing `scripts/browser_smoke.py` pattern).
- The migration guide is published at `docs/public/forge-backlog-migration.md`.

### FBM-06 — Policies and health

- Policies validate; invalid policies return 422; a policy change makes pending approvals stale.
- Defaults: `allow_close` false, AI off, external participants protected.
- Health appears at most once per project per snooze window and only from existing scans (no new
  forge calls, asserted).
- `session_digest` includes `backlog_health` only when the threshold is crossed and not snoozed;
  the existing digest fields are unchanged.

### Repository gates for every slice

`uv run --locked pytest -q`, `uv run --locked ruff check src tests`, `graphify update .`, and the PR
title rules in `AGENTS.md` (`feat:` / `fix:` for release-surface changes).


## 19. Decisions and acceptance

The [maintainer decision record](../../contracts/forge-backlog-manager-decision-addendum.md)
records the six explicit decisions and the accepted Gitea 1.22.6 behaviour.
Its evidence table pins the candidate and reviewer scope. Independent
architecture acceptance and real GitHub sandbox acceptance remain pending.
Roadmap placement, release authorization and separate compatibility or
guidance changes remain outside this integration. The architecture and
decision record in the main-targeted draft are the proposed baseline for
independent review. Record that review against the exact integrated revision
before accepting the architecture. #371 remains open as the source draft.
