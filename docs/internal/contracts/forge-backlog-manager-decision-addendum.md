# Forge Backlog Manager maintainer decision record

The maintainer explicitly approved the six decisions below for this
integration. Independent architecture acceptance remains pending. See the
[integration architecture candidate](../superpowers/specs/2026-11-28-forge-backlog-manager-design.md),
[original architecture draft](https://github.com/uniskela/adhd-hub/pull/371),
and [tracker](https://github.com/uniskela/adhd-hub/issues/370).

| Decision | Maintainer-approved behavior |
| --- | --- |
| D4 · Feature default | `ADHD_HUB_BACKLOG_ENABLED` defaults to `false` after installation and upgrades. Remote migration also requires explicit project opt-in and separate operator approval. |
| Migration and consolidation close reason | Use `not_planned` on GitHub. Gitea uses issue state plus the migration record. Genuine duplicate attribution requires a separate reviewed contract. A shared destination, heuristic, or AI suggestion cannot establish it. |
| D5/L2 · Legacy Inbox | Keep existing close-on-import behavior. Defer D5/L2 to a separately reviewed compatibility change. |
| Backup evidence | When the backup gate is opted in, require fresh encrypted CLI-export evidence. Plain ZIP export and legacy restore remain available. |
| Large Gitea timelines | Keep incomplete history fail-closed. Evaluate bounded deep scanning as a separate follow-up. |
| Integration | Use one main-targeted consolidated PR. Preserve #371, #372–#377 and #379 as provenance through integration review and eventual landing. |

## Acceptance and reviewer independence

| Area | Status and evidence |
| --- | --- |
| Corrective implementation | Claude accepted the corrective implementation at `67bc0e9890f16410bb96f27ee5436251b7612a04`. The [acceptance report](../../agents/forge-backlog-acceptance.md) records the corrective regressions, including verified detach and interactive sign-in. |
| Gitea 1.22.6 | Behavioral acceptance is complete within the documented limits. Claude verified corrected source-detail and recovery behavior with a disposable Gitea 1.22.6 instance. Large or incomplete histories remain protected. |
| Real GitHub provider | Sandbox acceptance remains pending. Automated GitHub fixtures cover the operator and provider contracts. |
| Independent architecture | Pending review of the exact integrated specification, decisions and implementation by a reviewer without a conflict. Cursor has a disclosed independence conflict. Claude authored the architecture. Their implementation and provider evidence can inform the review. |
| Landing and release | Maintainer approval of the integration diff and a separate release decision remain required. |

## Reviewed identities

| Evidence | Exact identity |
| --- | --- |
| Architecture source (#371) | `ad3dce47af67becfc4bb6f8ab9d8236a9e3dc247` |
| Original integrated implementation (#377) | `89866d7cc6e4fe471f71fd3bc6a53d2f13f4cb91` |
| First corrective candidate | `bb46d3abfc5fea4d9a4c477aff81495e9029f532` |
| Latest corrective implementation (#379) | `67bc0e9890f16410bb96f27ee5436251b7612a04` |
| Corrected UI (#375) | `5464952dc2446f9252c27a6ddb197c3c738e7b10` |
| Main parent for integration | `0ec41c808526dc506a8ccd46e7558c19ebc86d06` |
| Previously tested implementation tree on main | `fff1c071f436793f6bc6d27aa4b3a42c1bcef6b4` |

The main-targeted draft records the final integrated commit and tree. The
specification and this record travel together in its documentation commit.
After independent review, record the reviewer, accepted commit, evidence and
limitations before treating the integrated revision as the accepted
architecture baseline. #371 remains open as the original draft.

## Proposed follow-up for large Gitea reviews

A scan currently spends at most three detail pages per collection and 100
detail requests per run, including retries. On Gitea a full third page can
contain 150 timeline rows. Without an explicit terminal link, a fourth request
is necessary even when there are exactly 150 rows. A separately bounded
durable snapshot can already read farther. The scan must keep
`incomplete_read` until it has evidence of a terminal page.

Start with an operator-requested, read-only deep inspection for one issue.
Reuse the durable reader's repository and issue checks, supported event
filtering and request limits. Bind the result to the pinned repository ID,
issue identity and source revision. Enforce a maximum of 2,000 retained
timeline events and the current durable detail page budget. Keep cancellation
and rate limits. Confirm complete coverage and revalidate the issue and
repository after reading. Use a new plan after a changed revision.

If that single inspection cannot fit within its bounded request window,
evaluate a resumable variant separately. Persist the next page and an overlap
boundary bound to the same revision, reject changed or repeated boundaries,
and restart when page numbers or source evidence shift. Re-read from the start
before removing protection when the provider cannot prove stable cursor or
revision semantics. Large, incomplete, and ambiguous reads remain protected.
