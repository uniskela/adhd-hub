# Forge Backlog Manager API v1

The [integration architecture candidate](../superpowers/specs/2026-11-28-forge-backlog-manager-design.md)
describes the implemented stages and remains pending independent acceptance.
The response envelopes use `schema_version: 1`. The enabled Hub's
`/openapi.json` describes the request and response schemas. The endpoints use
existing Hub bearer or browser-session authentication.

## Configure

Set `ADHD_HUB_BACKLOG_ENABLED=true` and restart the Hub. Bind the project to a
GitHub or Gitea connection with a complete repository target and a token with
repository metadata and issue read access. GitHub scanning uses github.com
because the Hub's existing GitHub identity is scoped to that host. The Gitea
API and browser URLs must share an origin, with the browser at the host root
and the API at `/api/v1`. Mount paths are absent from Hub source identities.
Issue or repository URLs from a request or forge response cannot change the
project binding.

For requested AI recommendations, enable the configured provider and **Backlog
suggestions** under Settings → AI helpers. Set
`ADHD_HUB_BACKLOG_AI_PROJECTS='["project-slug"]'` at startup. Also include the
project in `ADHD_HUB_BACKLOG_AI_PRIVATE_PROJECTS` to permit sending issue
excerpts from its private repository. Both lists are empty by default.
Unknown visibility requires the private opt-in. A saved project policy can
narrow these permissions.

## Scans and items

| Method and path | Input and result |
| --- | --- |
| `POST /api/backlog/scans` | `{project_slug, selector?, include_closed?}` → 202 with `scan_id`, `job_id`. |
| `GET /api/backlog/scans/{id}` | Repository identity, scan status, page count, truncation, kind and protection counts, and a machine-readable error when applicable. |
| `GET /api/backlog/scans/{id}/items` | `limit` 1–200 (default 50), opaque `cursor`, optional `kind` and `cluster`. Returns `items` and `next_cursor`. |
| `GET /api/forge/jobs/{id}` | Existing queue status and compact progress or result. |
| `POST /api/backlog/jobs/{id}/cancel` | 202 acknowledges the request. Cancellation is cooperative between HTTP requests, during scan classification and before its results commit, or between AI batches. |

`all_open` is the default selector. `adhd_inbox` requires the enabled Inbox
selector and the existing author allowlist. `labels` uses the project's import
label configuration. `assigned_to_me` uses the configured forge account or the
authenticated forge user. `include_closed` includes both issue states with any
selector. A repository with an active scan returns `409 scan_running`.

A cancelled scan retains its listing and detail-read diagnostics. Its terminal
status is `cancelled`, with zero published recommendations. Planning, AI
analysis and migration require a completed or partial scan. In-flight HTTP
requests still use their existing request timeout.

Scanning uses up to ten issue pages, at 100 per page for GitHub or 50 per page
for Gitea. Pull requests are excluded. The scan retains completed reads when a
later page fails. It makes up to 100 comment and timeline requests, including
retries, and prioritizes issues that could become migration candidates. The
summary reports the issues affected by this cap in `detail_limited_count`.
Those items and items whose detail reads fail or exceed three pages receive
`incomplete_read`. This also covers installations that do not provide a
usable timeline API. Rate limiting retries up to twice when
the wait is at most five seconds. Longer waits return a retry hint and the
scan retains completed reads.

On Gitea 1.22.6 an empty or exhausted timeline is JSON `null`. This is valid
for the Gitea timeline only and requires no next page. That version's comments
endpoint can ignore `limit` and `page`. The reader accepts a bounded first
collection when the reported issue comment count agrees, every comment has a
unique identity, and there is no next link. Otherwise pagination must establish
complete coverage. Duplicate identities, contradictory pagination and count
mismatches leave the read incomplete. Durable capture checks issue and
repository identity again after the detail reads.

Each item contains the canonical provider, host, owner, repository and issue
number, an identity-derived URL, labels, milestone, role, comment count,
limited structured continuity, a source body hash and a source revision. The
revision covers the source body and issue metadata used for classification.
A linked primary thread and its import status are resolved by the full pinned
identity. Scans store structured fields and hashes. AI jobs re-read issue
bodies on demand. When a new scan starts, unreferenced scans older than 90
days are pruned. A saved draft retains its scan and items so the operator
can return to the draft with its evidence. Hub backups include the SQLite
tables.

## Recommendations and drafts

Identical normalized Goals provide `same_outcome` evidence. Checkpoints need
a matching title stem and a checkpoint marker. Explicit, different Goals
keep related work in separate consolidation clusters. Exact destinations
consider all eligible unfinished local threads in the project. Fuzzy matching
scores up to the 500 most recently updated eligible threads. Protection flags
control the default disposition. Completion and staleness signals are
advisory. An issue with no activity for at least 90 days gets a staleness hint.

| Method and path | Input and result |
| --- | --- |
| `POST /api/backlog/scans/{id}/ai-suggestions` | Optional `{issue_numbers: [...]}` → 202 with `job_id`, or 403 `ai_not_opted_in`. Poll the scan items for per-item `ai_status`. |
| `POST /api/backlog/plans` | `{scan_id}` → 201 with a versioned local draft. |
| `GET /api/backlog/plans/{id}` | Draft, version, item revisions, protection and attached advice. |
| `PATCH /api/backlog/plans/{id}` | `{expected_version, items: [...]}` → updated draft or `409 version_conflict`. Each item can supply a disposition, destination, proposed fields, explicit `accept_ai`, or an operator protection override with a reason. |

For example, set an item to `reference` with
`{"expected_version":1,"items":[{"issue_number":12,"disposition":"reference"}]}`.
Protected items default to `skip`. An explicit operator draft edit needs a
reason to choose `migrate` or `consolidate` for a protected issue. AI advice
that conflicts with protection stays advisory. Protection suggested by AI is
additive for the scan and survives provider failures or retries. Drafts and
updates compare the
stored repository binding and policy against the current configuration and
return `409 stale_snapshot` if a newer scan proves an issue changed or is
missing from an equivalent complete listing. A newer scan also invalidates
a draft when repository identity, a linked thread, or newly observed
protection changes despite an unchanged issue revision.

AI uses serial batches of up to ten allowlisted-author issues, with up to
twenty batches and a ten-minute deadline per job. Each chat request uses the
configured timeout. The provider receives bounded, scrubbed issue text and
opaque references. It receives neither comment text nor Hub thread text.
Issue text remains untrusted even if it passes the advisory input filter.
An actionable cluster reference must match the issue's supplied deterministic
cluster reference, and a thread must match its supplied candidate references.
Other relationships can remain advisory. Provider output cannot grant
authorization or bypass deterministic protection.

An issue's freshly fetched revision must match the scan to be sent. Repository
identity and visibility are verified before each provider attempt. An
unchanged batch may reuse validated results for up to 30 days. Job results
record the provider host, model, field names, and one payload hash per sent batch.
Provider failures, cancellation, malformed data and invalid refs leave deterministic
recommendations available. Drafts perform no forge operations.

## Dashboard approval payloads

For local apply and remote closure, the v1 preview flattens the same manifest
that submit places in `action.payload.manifest`. The preview adds
`schema_version` and `approval_hash`. The server computes the hash over compact,
ASCII-escaped JSON with sorted object keys and the original array order.

The dashboard validates the phase-specific payload and its hash before
enabling approval. It retains the entire manifest and requires the pending
action to match it before posting the reviewed hash and, for remote closure,
the reviewed operation counts. A mismatch clears confirmation and requires a
new preview. Submit can reuse a pending action shared with another operator,
so a mismatch leaves that action pending without approving or rejecting it.

V1 identifies a repository by provider, host, owner, name and stable repository
ID. The repository slug is the owner/name pair. An issue's explicit identity
adds the issue number. The provider's raw issue ID is bound indirectly by the
local source revision and remote snapshot digest. V1 has no separate raw issue
ID field. Local entries name their destination thread and disposition. Remote
entries bind the verified local operation and source snapshot, then specify
forge writes and counts.

## Recovery contracts

A local detach after a forward forge effect requires verified compensation
for that exact operation. The recovery's postcheck must contain a complete
open-state snapshot. Where that check is required, the detach item includes
`recovery_snapshot_id` and binds it into the approval hash. Preview, approval
and execution re-read the source and reject drift with
`409 recovery_source_changed` at the API boundary, or the matching step error
in the worker. Pending or incomplete compensation returns
`remote_recovery_required`. Local destination checks still apply.

An opted-in backup gate requires evidence from an encrypted CLI export newer
than the relevant local verification. The receipt is bound to the exported
file's filesystem identity. Plain ZIPs, old receipts without encryption
evidence, and changed files yield `backlog_backup_required`.
See the [maintainer decision record](forge-backlog-manager-decision-addendum.md)
for the approved behavior and pending acceptance gates.

## CLI and MCP additions

`GET /api/backlog/history` lists newest-first operation summaries. Optional
`project_slug` and `plan_id` filters can be combined. `limit` accepts 1–100 and
defaults to 30. Records include operation and plan IDs, project slug, phase,
status and timestamps. Use `GET /api/backlog/operations/{id}` for step results.

MCP uses the shared cursor for `get_backlog_scan`. Versioned structured replies
contain `schema_version: 1` and either the requested data or a machine-readable
`error`. The catalog is conditional on `ADHD_HUB_BACKLOG_ENABLED`. See the
[public tool contract](../../public/mcp-tool-contract.md#forge-backlog-manager).
The CLI uses the existing saved device session and the interactive REST operator
gate.

## Policy and health

`GET /api/projects/{slug}/backlog-policy` reads the effective defaults or saved
project policy. `PUT` accepts the full versioned policy and requires an
interactive operator session with `X-Hub-Backlog-Approval`. A changed policy
invalidates earlier pending approvals, even if the settings are changed back.
Fresh recovery approval remains available against the same repository after
its normal source and conflict checks.

`GET /api/backlog/health` returns `{schema_version, items}` from completed
local scans, optionally filtered by `project_slug`.
`POST /api/backlog/health/{slug}/snooze` suppresses the recommendation until
the returned timestamp. MCP exposes the read-only `get_backlog_policy` and
`backlog_health` tools. The existing session digest can include a single
optional `backlog_health` object when a scoped recommendation is due.

## Contract fixtures

[`fragmented-80.json`](../../../tests/fixtures/backlog/fragmented-80.json)
contains synthetic multi-agent issue data.
[`deterministic-v1.json`](../../../tests/fixtures/backlog/deterministic-v1.json)
records the expected deterministic output. Each row contains the issue
number, kind, completed and stale hints, outcome relationship, disposition,
cluster key, workstream key and protection flags.
