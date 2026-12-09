# Forge backlog migration

A backlog plan records what to bring into Hub from one configured repository. Its
plan version, source revisions, destinations, and policy are bound to an approval
hash. Local migration uses read-only forge calls. It preserves the difference
between a forge issue's state and the status of the Hub work it describes.

## Use the Hub Backlog screen

Backlog support is off by default. When enabled on the Hub, open **Backlog** from the main
navigation or **Issue sync → Open backlog**. The wizard stays read-only until you
approve a pending action with an interactive session and the operator key.

1. Pick the project from the **Project** menu at the top of the screen. It lists
   only active projects with an Issue sync connection. If it says **No connected
   projects**, add a connection to the project in **Settings → Issue sync** first.
   A project already selected in **My work** is preselected.
2. Scan the connected repository, then review overview counts and clustered
   suggestions. Filters cover disposition, source, labels, workstream, and review
   status. Protected issues stay visibly protected.
3. Optionally choose **Analyse with AI**. Suggestions show evidence and
   uncertainty, stay editable or dismissible, and never replace the deterministic
   plan on their own.
4. Edit the draft plan, preview local import, then approve. Progress and recovery
   labels come from the Hub operation record — not from optimistic UI state.
5. After verified local results, preview eligible forge changes separately and
   approve only when the counted closes and comments match.

Bulk hints never preselect protected or destructive actions. Cancel at any
confirmation dialog leaves the plan unchanged.

## Prepare and apply a local plan

1. Scan the project repository, then create a plan with `POST /api/backlog/plans`.
2. Edit the draft with `PATCH /api/backlog/plans/{plan_id}` and the current
   `expected_version`. Choose how each issue should be represented.
3. Request `POST /api/backlog/plans/{plan_id}/preview` with `{"phase":"local"}`.
   Review the source revisions, destinations, and proposed edits. Submit the
   same phase to `/submit` to create a pending action.
4. Use an interactive Hub browser or device-login session and the configured
   operator key in `X-Hub-Backlog-Approval`. Send
   `{"confirm_backlog_plan":true,"approval_hash":"…"}` to
   `POST /api/pending-actions/{action_id}/approve`. Keep the operator key
   separate from agent credentials.
5. Inspect `GET /api/backlog/operations/{operation_id}`. Snapshot, persistence,
   and verification results are recorded per issue. Read the destination's
   source associations at `GET /api/threads/{thread_id}/sources`.

| Mode | Local result |
| --- | --- |
| Mirror | A forge-authoritative primary source for an active Hub thread. |
| Migrate | A Hub-authoritative thread with an immutable retained source snapshot. A same-project mirror can hand off its primary authority while retaining its thread and continuity. |
| Consolidate | An independent source snapshot and retained link on an approved destination thread. A plan can designate a new Hub thread as the cluster destination. |
| Reference | A non-authoritative reference to the source snapshot on an approved destination. |
| Skip | The issue remains outside the operation. |

Snapshotting reads the full issue, comments, and protection-relevant timeline
within safety limits. Access, completeness, source identity, revision, and
protection checks can stop an item. Each item's local writes and its persistence
journal entry share one SQLite transaction. Verification opens a new connection
and checks the durable source and destination.

## Operation states and recovery

| State | Meaning and next action |
| --- | --- |
| Draft or awaiting approval | Edit or reject the pending action. An edit changes the approval hash. |
| Queued or running | The approved operation holds the repository lock. Cancellation takes effect at a safe boundary. Committed items stay applied. |
| Interrupted | A worker exited or its lease expired. Resume through `POST /api/backlog/operations/{operation_id}/resume` using operator authentication. Startup leaves execution paused. |
| Completed | Every selected item's steps succeeded. The migration result is independent of thread completion. |
| Completed with failures | Inspect each step's status and error code. Use `POST /api/backlog/plans/{plan_id}/items/{number}/retry` with operator authentication for a retryable or corrected failure. |
| Needs review (item) | Its source, protection, or destination diverged. Review a fresh scan and create a new plan for unapplied work. |
| Cancelled | Check which items committed before cancellation. An unverified commit must be verified before it can be used for later reconciliation. |

For local rollback, request
`POST /api/backlog/plans/{plan_id}/items/{number}/detach?preview_only=true`.
Review whether the action removes a link, dismisses a migration-created thread,
or restores a former primary source. Submit the action without `preview_only`
and approve its hash using the local approval flow. A changed destination or
conflicting source authority blocks detach. Snapshots and activity history
remain available. Hub progress created after migration is preserved.

## Database compatibility

The schema change adds backlog operation, source snapshot and association tables
and uniqueness guards. An existing Hub database is opened in place. Export a
backup before upgrading and keep the pre-upgrade copy for a downgrade. A current
backup includes the Hub SQLite database and its migration journal. When restoring
an earlier backup, reconcile its journal with the forge before authorizing any
remote writes from the restored Hub.

The Hub retains original issue bodies and comments in its SQLite database and
in backups that contain that database, including after detachment or forge
closure. Treat Hub databases and backup archives as copies of the original
repository content and apply the same access and retention controls.

## Approve forge reconciliation separately

Allow reconciliation explicitly with `ADHD_HUB_BACKLOG_REMOTE_PROJECTS`. The
forge credential must have issue write access, the authenticated account must be
identifiable, and the repository needs an existing `adhd-hub-migrated` label.
Choose up to 25 issues with verified migrate or consolidate results.
The snapshot must have capacity for subsequent write verification and recovery.

1. Preview and submit `{"phase":"remote","issue_numbers":[123]}` using the plan's
   existing preview and submit endpoints. Check the approved forge account,
   issue identities, exact comment, label, and closure reason. GitHub uses
   `not_planned`. Gitea uses the issue state and migration comment.
2. Approve the pending action from an interactive session with the operator key.
   Send `confirm_remote_changes: true`, the `approval_hash`,
   `expected_close_count`, and `expected_comment_count` from the preview.
3. Inspect the operation's per-issue steps. The worker checks the durable local
   receipt and source evidence before each mutation. It records a write intent
   before sending a request and verifies the requested effect from the forge
   before advancing. Verification is also recorded in the Hub activity ledger.

For a project in `ADHD_HUB_BACKLOG_REQUIRE_BACKUP_PROJECTS` or with
`remote.require_backup` enabled, make a fresh encrypted CLI export using the
same Hub data directory after local verification:

```sh
adhd-hub export --prompt-passphrase --output /private/backup/fbm.zip
```

Enter a strong passphrase at the hidden prompt. The CLI appends `.enc` and
records a local receipt for the consistent SQLite export. Use a private
directory and keep the archive at that path until reconciliation finishes.
Store the passphrase separately from the backup and keep a protected copy of
each. Plain exports are still supported and can contain forge credentials in
`forge.json`, as well as original issue content. Plain archives and older
receipts without encryption evidence cannot satisfy the FBM gate. Re-export
after local verification if the archive is missing, old, or changed. When a
fresh source revision is approved, export again after the worker persists it
at precheck.

Test restoration to a separate Hub data directory using
`adhd-hub import /private/backup/fbm.zip.enc --prompt-passphrase`. Use the
backup passphrase at the prompt, keep remote reconciliation disabled in that
instance, and check the restored source association and operation journal.
After restoring a production Hub, reconcile its journal with the forge before
approving any new writes.

| Remote step or outcome | Durable transition | Operator action |
| --- | --- | --- |
| Precheck | Revalidates the approval, local snapshot, association, activity receipt, live forge account, and current source. | Investigate failures before continuing. |
| Label, comment, close | Each mutation progresses from pending to durable intent to verified effect. | A known rate rejection uses bounded backoff. A longer wait requires an operator retry after the delay. |
| Postcheck | Checks the final source again and records the result. | A completed operation leaves the Hub thread status unchanged. |
| Interrupted | Any active intent remains in the journal. | Resume after the lease expires. The worker first reads back pending effects. |
| Failed retryable | A probe or a known rejected request failed. | Retry the specific issue with the `operation_id` query parameter. |
| Failed permanent | Permission, configuration, or a validation requirement failed. | Correct the cause before retrying. For verified partial effects, preview recovery instead. |
| Needs review | The source changed, a recovery conflicts, or a dispatched write cannot be attributed. | For `remote_outcome_unresolved`, use the CLI procedure below to read back the issue and record the evidence. |

If an issue changed before any remote effect, review the updated issue and submit
a single-issue preview with `"refresh_source":{"reason":"…"}` alongside the
remote selection. This requires a new approval. The preview includes the new
revision and protection flags. The worker archives the exact reviewed revision
without replacing the original association or changing continuity. An existing
or unresolved remote effect prevents re-approval this way.

## Reconcile an unresolved delivery

1. Run `adhd-hub backlog status OPERATION` to identify the issue, step, and
   recorded dispatch state. The result includes the before snapshot ID and,
   when a source snapshot could be captured, an observation with a current
   snapshot ID and activity event ID. Incomplete snapshots cannot establish
   delivery. Review original and current evidence in
   the authenticated snapshot API at `/api/backlog/snapshots/{snapshot_id}`
   with `include_comments=true` if you need comment bodies.
2. Preview `adhd-hub backlog retry PLAN ISSUE --operation OPERATION`. Add
   `--apply` and confirm in the terminal to request another bounded provider
   read. Retrying a recorded unresolved delivery switches the original
   operation permanently to evidence-only mode. The worker uses fresh evidence
   from the pinned repository and approved forge account. It never sends the
   disputed request or any remaining writes from that approval.
3. Interpret the resulting evidence using the table below. Reopen still needs
   its own reviewed manifest and operator approval. Detach still requires an
   eligible local checkpoint and, where applicable, a verified remote reversal.

| Outcome | Meaning and consequence |
| --- | --- |
| `verified_applied` | The complete source matches the approved delta and the journal has the required acknowledgement or attribution. The verified effect can be considered by the existing reopen preview. |
| `verified_not_applied` | The provider definitively rejected the request. A timeout followed by an unchanged read does not qualify. |
| `externally_modified` | The read shows a change outside the approved write. Delivery remains unresolved, even when the target state is visible. |
| `ambiguous` | The available evidence establishes neither delivery nor rejection. The existing reopen and detach guards still apply. |

Each separately requested readback that reaches a verdict preserves the
original intent and appends a dated activity record, even when the captured
snapshot and verdict are unchanged. Replaying the same observation within
one attempt reuses its event. A completed readback can leave an operation
partially applied with
`remote_new_approval_required` for a later step. The current CLI supports
reviewing and reversing verified forward effects with a separately approved
reopen manifest. It has no override for unresolved delivery and cannot
re-authorize unfinished compensation after an evidence-only reopen retry.

## Recover a verified remote change

Preview `POST /api/backlog/plans/{plan_id}/items/{number}/reopen?preview_only=true`.
The preview compares the current source with the last verified checkpoint.
Depending on the journal, it can reopen the issue, remove the label this
operation added, and post a fixed correction if it posted a migration comment.
For GitHub, the preview and approval identify that reopening sets the status
to `Backlog`. The original status is retained in the Hub snapshot. Restoring a
different status requires a separate GitHub edit. The Hub reversal record and
the reversal comment, when enabled, carry the same disclosure.
Submit without `preview_only`, then approve with the same remote confirmation
fields plus the exact `expected_reopen_count` from the preview. The association,
snapshots, comments already on the forge, and Hub progress are preserved.

An unrelated source edit or an unresolved remote write can block automated
recovery. Use the operation history and the source's forge history to review
the conflict. After verified recovery, local detach becomes available for an
otherwise eligible item. Its preview, approval and execution compare the current
source with the recovery postcheck. An outstanding step, an external edit or
newer local progress can block detach.

To restore a database backup, first stop the Hub workers and disable remote
reconciliation. Hub and CLI restores also refuse replacement while a backlog
worker is executing. Restored active operations become interrupted. After
restoring, review the forge and journal before a fresh approval or explicit
resume. A backup predating a request may lack evidence for that request.

## Provider limits

Gitea 1.22.6 returns JSON `null` for empty timelines and can return the full
comments collection on every page. Hub verifies that collection against the
issue's reported count and unique comment identities. A scan marks an issue
incomplete if its timeline needs more than three detail pages. A full third
page without terminal pagination evidence also stays incomplete. Durable capture
can read deeper, up to 2,000 comments and 2,000 retained timeline events within
its request budget. Reads that stop at a safety limit remain protected.

GitHub rejected conditional issue writes in a disposable sandbox, and its weak
ETags sometimes stayed unchanged after edits. FBM checks the issue immediately
before dispatch and compares a complete readback afterward. GitHub can still
accept a mutation racing with a concurrent edit. Readback may detect the
conflict after a write lands. GitHub writes have no atomic compare-and-swap
guarantee.

The GitHub sandbox verified `Backlog` (2), `Todo` (3), and `In progress` (4)
closing to `Not planned` (6) and reopening to `Backlog`. The approval
preview discloses those effects before any remote write. Obtain a fresh
preview for a GitHub close or reopen reviewed before the status disclosure
was added. A queued legacy approval cannot dispatch a new write without it.

The remote phase temporarily blocks explicit JSON `null`
(`github_issue_status_null`) pending direct legacy-repository verification.
GitHub's documented behaviour and historical issues suggest that closing
assigns a status. The sandbox could not reproduce this transition with a
known null starting state, and GitHub does not allow clearing a status back
to null. A missing status field is distinct (`github_issue_status_missing`)
and also blocks new remote writes. Already dispatched legacy operations can
still be verified from exact evidence with the field absent on both sides.

Other unsupported statuses, including `In review`, and malformed values
return `github_issue_status_unsupported`. The gates apply before label,
comment, close or recovery writes. Eligible local migration can still
proceed. Unrelated metadata changes and missing attribution after a lost
response still require review.

Compatible events and permission fields vary across Gitea versions.
Detail-read and recovery behaviour were verified on a disposable Gitea 1.22.6
instance within the documented limits.

## CLI and MCP

Use `adhd-hub login --hub URL` to save a CLI device session. Add `--hub URL`
after `backlog` to select a different saved Hub. A normal CLI session can scan,
inspect and draft. Applying, retrying, resuming or cancelling also requires a
terminal, a typed project slug and the separate operator key. The CLI reads the
key as hidden input. It never saves it.

| Command | Effect |
| --- | --- |
| `adhd-hub backlog scan PROJECT` | Queue read-only discovery. Optional `--selector` limits the listing, and `--closed` includes closed issues. |
| `adhd-hub backlog show SCAN_OR_PLAN` | Inspect a scan with overlap evidence or the stored plan. Scan items support `--cursor`, `--limit`, `--cluster` and `--kind`. |
| `adhd-hub backlog plan SCAN` | Save a draft. Optional `--ai` requests provider advice where configured. |
| `adhd-hub backlog set PLAN ISSUE --disposition migrate` | Edit one draft item. Use `--into` to select a destination or `--accept-ai` to adopt saved advice. |
| `adhd-hub backlog apply PLAN` | Preview the local phase. Add `--apply` for interactive approval. To review remote reconciliation separately, add `--remote --issue NUMBER` for each selected issue. |
| `adhd-hub backlog submit PLAN` | Create a pending action. Use `pending` to list actions and `approve ACTION` to review and approve one from a terminal. |
| `adhd-hub backlog history --project PROJECT` | Read recent operations. Add `--plan PLAN` to narrow the list. Read durable per-issue detail with `status OPERATION`. |
| `adhd-hub backlog retry PLAN ISSUE --operation OPERATION` | Inspect one issue's retry context. Add `--apply` to confirm the retry. `resume OPERATION` and `cancel OPERATION` also require `--apply` to change state. |
| `adhd-hub backlog undo PLAN ISSUE` | Preview local detach. Add `--reopen` for remote recovery. `--apply` submits a separate pending action for approval. |
| `adhd-hub backlog sources THREAD` | Read the primary source and retained associations. |

Each command supports `--json`. Forge writes remain independently approved.
See [Connect](connect.md) for device login and the
[MCP tool contract](mcp-tool-contract.md) for agent access.

## Project policy and health

Open **Settings → Issue sync → Project backlog policy** or save the current
policy to a file and edit it with the CLI.

```sh
adhd-hub backlog policy show my-project > backlog-policy.json
adhd-hub backlog policy edit my-project --file backlog-policy.json
adhd-hub backlog policy edit my-project --file backlog-policy.json --apply
```

The edit command previews the current and proposed policy. Saving requires an
interactive session and the operator key. The policy is a full replacement, so
start from the current values.

| Policy area | What you can configure |
| --- | --- |
| Scan | Default selector, eligible title prefixes and labels, inclusion of closed issues, and page limit. CLI flags can override the selector or closed-issue setting for a scan. |
| Migration | Default disposition for unprotected handoffs, permitted modes, and the default for protected issues. A reference without an approved destination stays advisory. |
| Protection | Additional protected labels and issue numbers, recency and staleness thresholds, and whether a human can override protections. The existing Inbox author allowlist is the ceiling for `trusted_authors`. |
| Remote confirmation | Project opt-in, allowed migration label, optional fixed comment, maximum issues per approved batch, and a fresh backup prerequisite. Separate operator approval and exact counts remain required. |
| AI | Allow requested suggestions and separately allow private repository excerpts. The Hub's startup opt-in and configured provider must also permit them. |
| Health | Handoff count and ratio thresholds, mirrored inactivity threshold, and snooze duration. |

AI suggestions can receive bounded, scrubbed issue excerpts. They
receive no issue comments, Hub progress notes, credentials, or arbitrary tool
access. Source labels, protection rules and human approval still govern every
migration. See [Environment variables](environment-variables.md) for the
server-side opt-ins.

Health shows one recommendation per project from its latest usable completed
scan. It can highlight handoff accumulation, strongly related work, and old
issues. **Review backlog** opens that saved scan. **Not now** snoozes the
recommendation for the configured window. The dashboard and MCP use stored
evidence, so opening them does not poll the forge. When a session resolves the
project's workspace, it may include one advisory recommendation per snooze
window.

### Upgrade and policy changes

The schema adds project policy storage to your Hub database. Without a saved
policy, existing startup opt-ins and scan defaults still apply. Saving new
rules invalidates pending approvals. Rescan and review a new plan before
local application. For an already verified local migration, preview a
single-issue remote source refresh with a reason. The new approval binds the
current policy and rechecks protections while preserving the prior local
receipt. The journal can still check a write already sent
under its original approval and record the outcome. Further forward mutations
require current authorization.

A fresh detach or reopen preview can be requested against the current project
binding for an already verified migration. The original snapshot, source
identity, and conflict checks still apply. Reopening also needs the startup
remote opt-in, the approved forge account, and an operator approval for the
new preview. Guidance sync remains unchanged.
