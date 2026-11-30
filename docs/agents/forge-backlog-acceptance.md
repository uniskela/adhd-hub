# Forge Backlog Manager acceptance report

This report covers the integrated stack in `uniskela/adhd-hub`. The draft
architecture is under review in [#371](https://github.com/uniskela/adhd-hub/pull/371).
The scanner and advisory engine are in [#372](https://github.com/uniskela/adhd-hub/pull/372),
local migration in [#373](https://github.com/uniskela/adhd-hub/pull/373), remote
reconciliation in [#374](https://github.com/uniskela/adhd-hub/pull/374), and the
web experience in [#375](https://github.com/uniskela/adhd-hub/pull/375).
The [CLI and MCP changes](https://github.com/uniskela/adhd-hub/pull/376) build
on the web experience. [Policy and health](https://github.com/uniskela/adhd-hub/pull/377)
builds on the CLI and MCP. The canonical tracker is [#370](https://github.com/uniskela/adhd-hub/issues/370).

## Acceptance review corrections

Reviewed baseline: `89866d7cc6e4fe471f71fd3bc6a53d2f13f4cb91`.

| Finding | Correction and evidence |
| --- | --- |
| H1 | Gitea 1.22.6 returned JSON `null` for empty and exhausted timelines. The timeline reader accepts this response on Gitea when no next page is advertised. Negative controls reject GitHub timeline nulls, Gitea comment nulls, malformed arrays, and contradictory next links. |
| M1 | On Gitea 1.22.6, each comments request returned the full collection, regardless of page number or limit. The shared reader checks collection size against the issue count and validates unique IDs. It handles ordinary pages within the existing limits and marks duplicate IDs, conflicting pagination, and missing rows incomplete. |
| P2 | [#375](https://github.com/uniskela/adhd-hub/pull/375) moved the shell cache from v57 to v58 but still ran five tests pinned to v57. [#376](https://github.com/uniskela/adhd-hub/pull/376) carried those test fixes. #375 also failed Sonar Cloud analysis independently. Commit [`5464952`](https://github.com/uniskela/adhd-hub/commit/5464952dc2446f9252c27a6ddb197c3c738e7b10) appends the five test fixes and resolves the reported redundant UI branches and literal replacements on #375 itself. |
| L4 | Adversarial tests combine malicious issue text, forged destinations, unsafe migration and consolidation advice, and attempted closure instructions. Deterministic protection and the independent operator approval path govern the result. |
| Backup gate | Both mock providers block missing, stale, replaced, and in-place edited archives, including an edit that restores file size and modification time. A fresh CLI export restores the gate, and the test restores the database and verifies the local journal and source link. |
| Lost acknowledgement | Both mock providers apply label, comment, or close, then lose the acknowledgement and fail the first readback. Retry reads the actual remote state and verifies the existing effect without sending that write again. |

### Gitea 1.22.6 reproduction

The fixture uses the issue, timeline and comment shapes observed in a disposable
Gitea 1.22.6 instance. The same synthetic repository was read at the reviewed
baseline and with the corrective changes. Both comment pages returned identical
collections with no next link.

| Comments | Raw comments pages 1 / 2 | Raw timeline pages 1 / 2 | Baseline snapshot | Corrected snapshot |
| --- | --- | --- | --- | --- |
| 0 | 0 / 0 | null / null | Incomplete, 0 retained | Complete, 0 retained |
| 49 | 49 / 49 | 49 / null | Complete, 49 retained | Complete, 49 retained |
| 50 | 50 / 50 | 50 / null | Incomplete, 50 retained | Complete, 50 retained |
| 51 | 51 / 51 | 50 / 1 | Incomplete, 0 retained | Complete, 51 retained |
| 225 | 225 / 225 | 50 / 50 | Incomplete, 0 retained | Complete, 225 retained |

The 225-comment scan still returned `incomplete_read` because the timeline
exceeded three detail pages. Durable snapshot capture has its own bounded page
budget. A scan at its detail limit stays protected, and a snapshot at its own
limit cannot be used as complete migration evidence.

### PR dependencies and merge order

The branch correction on #375 is a fast-forward update. It preserves the
original reviewed commits. The implementation order is
[#372](https://github.com/uniskela/adhd-hub/pull/372) →
[#373](https://github.com/uniskela/adhd-hub/pull/373) →
[#374](https://github.com/uniskela/adhd-hub/pull/374) →
[corrected #375](https://github.com/uniskela/adhd-hub/pull/375) →
[#376](https://github.com/uniskela/adhd-hub/pull/376) →
[#377](https://github.com/uniskela/adhd-hub/pull/377) → corrective PR.
Each PR is based on its predecessor's branch. #372 and the draft architecture
target `main`. The design review in #371 remains a separate maintainer gate.

Require fresh review of #375 at the corrected head. Local merge-tree checks
combined the corrected #375 with the original #376 and #377 without conflicts.
Reviews and checks at earlier heads or bases do not cover those new combinations.
After each predecessor lands, retarget its successor to `main`, verify the
resulting diff (especially after squash merges), run its checks against the new
base, and obtain renewed review before proceeding. Pause the stack if a PR
is red or the reviewed change no longer matches the effective merge diff.

### Open decisions and limitations

D5/L2 remains an owner decision on ordinary Inbox close-on-import semantics:
GitHub currently records `completed` there. The backlog reconciliation flow
uses `not_planned` for its separately approved migration closure.

Original issue bodies and comments are retained in Hub SQLite and backups.
Provider attribution and concurrent edits can still require manual
reconciliation. The backup gate checks freshness and filesystem metadata.
Run a restore check to verify recoverability before relying on a backup.

## Verified flows

| Area | Acceptance evidence |
| --- | --- |
| Discovery and recommendations | Synthetic fragmented backlog fixtures verify bounded GitHub and Gitea reads, classifications, overlap evidence, source revisions and AI fallback. |
| CLI | Mock HTTP requests verify saved device credentials, project-policy defaults, preview-only commands, terminal refusal, exact approval hashes and counts, and operator-gated retry and policy updates. |
| MCP | Enabled catalog and output schemas expose scan, overlap, preparation, pending local approval, policy and journal reads, and recovery preview. An SDK workflow uses the same Hub API, accepts a browser operator approval, and keeps the forge transport GET-only. |
| Local migration | SQLite and mock provider tests check source associations, scope, duplicate requests, interruption, verification and conflict-aware detach without changing Hub completion state. |
| Remote and recovery | Both providers exercise isolated label, comment, close and reopen calls, lost acknowledgments, immutable account and repository checks, safe retries, database restore, and recovery approval. |
| Policy changes | Tests cover narrower allowlists, disabled overrides, fresh backup receipts, stale pending approvals, and new approval of an already verified local migration under current policy. Writes already sent can be read back across a policy edit. Later writes remain gated. |
| Backlog health | Tests use stored completed scans, newer partial scan evidence, and durable snooze. Session digest includes the optional advisory once per project window. The checks assert no forge requests. |
| Browser | The temporary Hub runs through the backlog wizard, native policy editor, interactive policy save, health dismissal, keyboard, and mobile smoke paths. The UI polish script checks 24 screen, theme, and viewport combinations. |
| Upgrade | Existing scan and plan data and unchanged remote approvals keep their fingerprints. SQLite policy storage is additive. Tests preserve guidance sync behavior and repository-specific AGENTS content. |

## Reproduce the gates

```sh
uv sync --locked --extra dev
uv run --locked pytest -q
uv run --locked ruff check src tests
uv run --locked zensical build
git diff --check
graphify update .
uv run --with playwright python scripts/browser_smoke.py
uv run --with playwright python scripts/ui_polish_smoke.py
```

Verification uses synthetic issues, mock provider transports, a disposable
Gitea 1.22.6 instance, and temporary databases. Browser servers bind to loopback. Live forge writes, real provider
AI calls, deployment, and migration of production repositories are outside
this verification. Forge versions that omit reliable attribution can leave
an ambiguous operation in `needs_review`.

See [Forge backlog migration](../public/forge-backlog-migration.md) for setup,
CLI and policy configuration, migration states, and supported recovery.
