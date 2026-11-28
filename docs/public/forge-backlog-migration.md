# Forge backlog migration

A backlog plan records what to bring into Hub from one configured repository. Its
plan version, source revisions, destinations, and policy are bound to an approval
hash. Local migration uses read-only forge calls. It preserves the difference
between a forge issue's state and the status of the Hub work it describes.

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

Development verification uses isolated GitHub and Gitea transports and temporary
SQLite databases. The current API is intended for authenticated operators and
agents. Its snapshots contain original issue material, so apply the same access
and retention controls as for the rest of your Hub backup.
