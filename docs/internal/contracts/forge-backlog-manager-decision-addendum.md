# Proposed Forge Backlog Manager decision addendum

This addendum is for maintainer review alongside the
[draft architecture](https://github.com/uniskela/adhd-hub/pull/371) and
[tracker](https://github.com/uniskela/adhd-hub/issues/370). The implementation
currently behaves as described under **Candidate behavior**. The decisions
remain open until the maintainer accepts them.

| Decision | Candidate behavior | Proposed disposition |
| --- | --- | --- |
| D4 · Feature default | `ADHD_HUB_BACKLOG_ENABLED` defaults to `false`. Remote migration also needs explicit project opt-in and a separate operator approval. | Retain the disabled default. Document opt-in as the initial rollout posture. |
| Consolidation close reason | GitHub migration and consolidation use `not_planned`. Gitea uses issue state plus the migration record. | Reserve GitHub `duplicate` for an explicitly reviewed, genuine duplicate of an identified forge issue, where the forge supports that reason. A shared Hub destination, heuristic match, or AI suggestion cannot establish that status. Keep `not_planned` until a separate contract defines and verifies duplicate attribution. |
| D5/L2 · Legacy Inbox | Ordinary Inbox close-on-import currently records `completed` on GitHub. The separately approved FBM path records `not_planned`. | Decide legacy compatibility independently. Scope any changed Inbox close reason to a separate reviewed change. |
| Architecture status | Architecture PR #371 remains a draft. Implementation and acceptance evidence are recorded on the tracker. | Use “draft architecture” until the maintainer records approval. Keep rollout and merge decisions separate from implementation verification. |
| Encrypting prerequisite backups | The opted-in backup gate accepts fresh receipts only from encrypted CLI exports. Ordinary ZIP exports and old archives remain available for export and restore. | Accept the scoped encryption requirement. Require a fresh encrypted receipt after upgrade. Keep restore verification and passphrase custody with operators. |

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
