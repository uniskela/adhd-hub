# Forge Backlog Manager acceptance report

This report covers the integrated stack in `uniskela/adhd-hub`. The
[architecture candidate](../internal/superpowers/specs/2026-11-28-forge-backlog-manager-design.md)
incorporates [#371](https://github.com/uniskela/adhd-hub/pull/371) and the
[maintainer decision record](../internal/contracts/forge-backlog-manager-decision-addendum.md).
[Gemini independently accepted the architecture on the frozen candidate](https://github.com/uniskela/adhd-hub/issues/370#issuecomment-7370938038).
The [real GitHub sandbox review returned NO-GO](https://github.com/uniskela/adhd-hub/issues/370#issuecomment-7372521828).
The provider corrections and proposed follow-up are documented under
[GitHub sandbox remediation](#github-sandbox-remediation).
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

### Follow-up acceptance review

The unchanged corrective baseline is
`bb46d3abfc5fea4d9a4c477aff81495e9029f532` on
[#379](https://github.com/uniskela/adhd-hub/pull/379). Claude
reproduced H1 and M1 on Gitea 1.22.6. The follow-up leaves both readers intact.

| Finding | Correction and evidence |
| --- | --- |
| M2 · Detach after remote recovery | On the unchanged baseline, a verified reopen still produced `409 remote_recovery_required` at detach preview for GitHub and Gitea. The successor verifies the linked recovery and rechecks its final source snapshot before detach. Tests exercise partial and failed recovery, loss of acknowledgement, worker restart, competing approvals, repeated approvals and detach, later cycles, newer local notes, and external edits. |
| UI-P1 · Interactive sign-in | Chromium showed the authenticated dashboard while Backlog remained hidden on the unchanged baseline. The focused browser regression verifies visibility without reload, sign-in denial, off, forbidden, failed and expired availability responses, and re-authentication after logout. |
| Contract and stack | Merge-tree comparisons verify that corrected #375 is already represented in the integrated tree even though its commit is absent from the downstream ancestry. Maintainer decisions are recorded in the [decision record](../internal/contracts/forge-backlog-manager-decision-addendum.md). |
| Backup security | The gate accepts a fresh receipt for an encrypted CLI export only. Tests reject plain ZIPs with misleading filenames and legacy metadata-only receipts, then restore the eligible encrypted archive in a temporary directory. |
| AI robustness | Tests send paraphrased instructions and role markers through the provider fixture. An unauthorized in-batch cluster destination is rejected using the per-issue deterministic candidate set. A well-formed protected migration suggestion can be shown, but cannot advance the plan without the required local and operator checks. |
| Long Gitea timelines | Provider fixtures verify 149, 150, 151, and 225 rows. At exactly 150 rows without an explicit terminal page, the scan remains incomplete. A deep read is proposed in the addendum. |

### Recovery state machine

| Evidence for this plan and issue | Detach behavior |
| --- | --- |
| No dispatched or verified forward effect | Local detach rules apply, including original identity, destination revision and notes. |
| Forward effect with missing, pending, ambiguous or failed recovery | Keep the association. Resume or reconcile the existing operation from its journal. |
| Reopened with an outstanding label removal, correction comment, or postcheck | Keep the association until every required inverse and final readback is verified. |
| All required inverses verified for the exact forward operation, with complete open-state postcheck | Bind the check to the detach approval. Compare the current issue, comments and timeline at preview, approval and execution. |
| A later forge edit, different migration cycle, or changed local destination | Refuse the stale operation. Recovery evidence stays bound to its original source and plan. |

The migration and recovery journal, issue snapshots, migration comment and
correction comment are retained. A successful detach can restore previous
Inbox primary authority or soft-dismiss an untouched thread created for the
migration. Subsequent Inbox imports still use the normal source-identity
guard. A new migration may create a new destination after a verified dismissal
without reviving or overwriting the historical thread.

## GitHub sandbox remediation

The reviewed draft [#380](https://github.com/uniskela/adhd-hub/pull/380) is
`82fcb664ae0ef58b36a16a88fd73e0212ccb0089`, tree
`77bd5009cc9bbdfed51bb71c206aec58390923ef`, on main baseline
`0ec41c808526dc506a8ccd46e7558c19ebc86d06`. Gemini's architecture GO
applies to the frozen candidate. The GitHub remediation needs its own review
and provider reacceptance. The six maintainer decisions and calendar
failure disposition carry forward.

| Finding | Correction and evidence |
| --- | --- |
| R1 | All eight sandbox closes landed and then failed verification. The raw issue changed from status `{"category":"backlog","id":2,"name":"Backlog"}` to `{"category":"not_planned","id":6,"name":"Not planned"}`. The provider-specific comparison recognises that exact delta and the inverse on reopen. Fixtures exercise both delivery acknowledgements and attributable events after lost acknowledgements. Strict identity, content, reason, comments and timeline checks still apply. The initial corrective PR verified the inverse in fixtures. |
| R2 | On the frozen code, a retry could stay unresolved indefinitely or resume undispatched writes as soon as late evidence appeared. A retry of an explicitly unresolved delivery now permanently fences the original approval to evidence-only execution. The journal retains dispatch intent, saves fresh snapshots, and adds an outcome activity record. Concurrent execution still uses the repository lease. |
| R4 | The sandbox got HTTP 400 for current, stale, weak and strong ETag variants and for `If-Match: *`. A title edit could leave the weak ETag unchanged. FBM removes its conditional header and retains immediate pre-write and full post-write verification. A concurrent edit can land inside the GitHub write window. |

The [operator procedure](../public/forge-backlog-migration.md#reconcile-an-unresolved-delivery)
uses the existing operator-authorized CLI retry. The REST operation receipt
adds `readback_only` and per-step evidence references. The journal adds one
default-off column, so existing operations and approval hashes retain their
meaning. A definitive rejection reports `verified_not_applied`. An unchanged
issue after uncertain delivery remains ambiguous. An observed conflicting
change is reported as `externally_modified` and also remains unresolved.
Transient readback unavailability and a crash before an unresolved verdict
continue to use the ordinary interrupted-operation rules.

### GitHub reacceptance findings on `e35712e`

[Gemini's independent delta review](https://github.com/uniskela/adhd-hub/issues/370#issuecomment-7397147555)
and [Claude's real-provider run](https://github.com/uniskela/adhd-hub/issues/370#issuecomment-7398014532)
reviewed `e35712e376d2da61da3c74db4c601f1d9c4375f2`, tree
`7832ab9549b1e4fe91d296b60b73c2bc401ad450`. The real-provider run
verified Backlog closure and reopening, but found that a successful
`In progress` close stranded the journal.

| Finding | Correction |
| --- | --- |
| R1b | GitHub GET confirms the retained sandbox issue closed as `not_planned` with status `Not planned` (6), after the recorded `In progress` (4) starting state. FBM verifies that transition and the previous `Backlog` (2) transition. GitHub reopens to `Backlog`. Original status is retained in the snapshot. Todo was observed only on open issues, so its close transition stays blocked. Unknown or malformed values halt preview and execution before writes. |
| F-R1a | Explicit null can remain explicit null. A missing field can remain missing. Mixed shapes still fail verification. |
| F-R2a | The observation key binds attempt, outcome and snapshot. An unchanged provider read across retries can append multiple accurate observations while an exact replay is idempotent. The original intent and old activity rows are retained. Earlier event collisions cannot reconstruct observations that were never recorded. |
| F-R2b | Extra comments and unrelated label deltas report `externally_modified` when the evidence shows an outside change. The verification and recovery gates keep the same authority. |

The previous run verified `Not planned` → `Backlog` on real GitHub. An
`In progress` issue's full close, reopen and detach cycle has fixture
coverage. The exact successor still needs real GitHub reacceptance.

### R1c status evidence and temporary compatibility limit

[Claude's transition matrix](https://github.com/uniskela/adhd-hub/issues/370#issuecomment-7402610482)
directly observed `Backlog`, `Todo`, `In progress` and `In review` closing
to `Not planned` and reopening to `Backlog` with FBM's payloads. This
successor adds `Todo` to the approved open-status allowlist. `In review`
remains outside the scope of this change.

Explicit null lacks a controlled pre-close and post-close capture. The
historical samples and documentation suggest that GitHub assigns a status
on close and that the prior null cannot be restored. They do not establish
the exact transition with FBM's payload. New GitHub remote writes fail closed
for explicit null and missing status with distinct errors. Eligible local
work remains available. Enabling null requires separate verification with
an authorized disposable legacy repository that still has null-status items.

GitHub close and reopen approvals include a hashed status disclosure.
The reversal records the disclosure in the Hub, and includes it in the
existing reversal comment when enabled. Original raw snapshots remain
available. A prior approval without the disclosure cannot dispatch new
GitHub writes. Existing evidence-only readback remains available.

### GitHub scan-budget assessment

Listing and enrichment have separate limits. The GitHub list uses 100
issues per page and a policy limit of up to ten pages. A scan shares a
separate budget of 100 detail GET attempts. Each trusted selected issue
needs at least one timeline GET. An issue with comments needs at least one
more GET, and retries and extra pages consume the same budget. The sandbox
listed all 115 issues on two pages and marked the final 30
`incomplete_read`. That mix of issues reached the local enrichment limit after roughly 85 issues. Partial results preserve the
protections on unread issues.

The supported Inbox, label and assignee selectors filter the listing before
enrichment. They can cover a smaller selection if its detail requests fit
in the budget. Carefully partitioned labels can cover a repository in
separate scoped runs if the labels cover every relevant issue. There is no
supported cursor to resume enrichment, merge partitions into one verified
scan, or raise the detail budget for an unpartitioned 100–150-issue repository.
Policy or source changes can invalidate earlier review snapshots.

Resumable coverage would require a durable pinned issue listing and per-issue
detail checkpoints, bounded per-run and cumulative work, revision checks on
resume, and final completeness validation before an issue can be treated as
fully reviewed. That is separate work.

### Proposed contract for unresolved conflicts

The existing recovery contract cannot safely settle a delivery when complete
provider evidence still lacks attribution or shows conflicts. It also cannot
issue a fresh manifest for unfinished compensation after evidence-only reopen.
These cases stay blocked. A separate architecture review should decide whether
to add a CLI-only resolution and compensation continuation contract.

- A read-only preview would bind the original operation ID, approval hash,
  phase, plan and revision, full repository and issue identity, write step,
  recorded delivery, before and current snapshot IDs, attributable mutation
  evidence, explicit conflicting fields and events, and the proposed resolution
  and its consequences. It would show the source evidence to the operator
  through authenticated Hub access.
- An operator could acknowledge and retain a conflict or ambiguity. Upgrading
  a verdict to verified applied or verified not applied would require
  independently verifiable provider evidence. An acknowledgment would never
  establish a remote fact or authorize a mutation.
- A separate, expiring approval would bind the preview and current journal
  version. Execution would re-read the pinned target and reject changed or
  incomplete evidence, then serialize the append-only decision with the
  existing lease. Repeated approval would return the same recorded result.
- Resolution would close off the old write approval. Any later compensation
  would require a new manifest for only the remaining writes, with fresh
  source and local checkpoints and the existing operator confirmation. Detach
  would still require verification of every required inverse and the current
  open-state checkpoint.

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
budget. Reads cut short by either limit stay protected and cannot serve as
complete migration evidence.

### Consolidated integration evidence

The maintainer chose one main-targeted integration. Keep #371 and the
constituent #372–#377 and #379 branches open and unchanged during review.
After eventual successful landing, link the landing SHA before proposing
that the original PRs be closed as incorporated. #371 remains the provenance
of the architecture draft.

The implementation branch derives from main
`0ec41c808526dc506a8ccd46e7558c19ebc86d06`.
`git merge-tree --write-tree 5464952 67bc0e9` produces the exact
`67bc0e9` tree, `27af9a46d012b484b163b0026429c81cd810132d`.
This verifies corrected #375's content despite the old stack ancestry.
`git merge-tree --write-tree 0ec41c8 67bc0e9` produces the reviewed
main-targeted implementation tree `fff1c071f436793f6bc6d27aa4b3a42c1bcef6b4`.
The only difference from #379 is current main's `uv.lock`. The final
integration adds an architecture and decision documentation commit only.
The draft PR carries the exact final head and tree.

### Pre-existing completion-calendar browser failure

On 2026-12-01 in Australia/Sydney, the unchanged command
`TZ=Australia/Sydney uv run --with playwright python scripts/browser_smoke.py`
failed on both current main and the integration worktree. The assertion on
`#completion-calendar-table tr` expected 1 row for December and got 30.
The shared calendar renderer retains the selected November table month
because November is still present in the live range. The smoke assertion
expects the last grid day’s month. The assertion and renderer are unchanged
by this integration. The focused Backlog and auth checks are tracked separately
from the general smoke result.

### Provider and upgrade boundaries

Gitea 1.22.6 behavioral acceptance is complete within the documented limits.
Independent architecture acceptance and real GitHub sandbox acceptance remain
pending. Legacy Inbox D5/L2 is deferred under the approved compatibility
decision. Original issue bodies and comments remain in Hub SQLite and
backups. Provider attribution and concurrent edits can require manual
reconciliation. The backup gate checks an encrypted-export receipt, freshness
and filesystem metadata. Test a restore to verify recoverability.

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
uv run --with playwright python scripts/browser_smoke.py --backlog-auth-only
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

## Mobile and approval candidate

The maintainer authorized incorporating [#381](https://github.com/uniskela/adhd-hub/pull/381)
at `95e3f896c54c9ab2bb50775ee02cb560e528a8a8` into draft #380.
Cursor's scoped GO disclosed its earlier frontend authorship. Codex implemented
the final manifest validation and performed integration verification.
Independent architecture acceptance and real GitHub sandbox acceptance remain
open. The six decisions in the decision record still govern the candidate.

After retaining `a675608` and cherry-picking the four subsequent code-bearing
commits, `91ad31d26f00f75e14284031b851ce33ccedf26d` exactly reproduced the
accepted tree `d378c67d37d04eb478ea61bf30eace91e1b36109`. The screenshot addition
and removal remain in #381's history. This record and the Gitleaks fingerprint
mapping are the only changes from that tree. Gitleaks uses the new commit ID
for six exact fixture locations containing synthetic plan digests. The scan
workflow, detection rules and fixture contents are identical.

### Recovery entry points

The shipped dashboard exposes detach and reopen previews. Its execution
branches have no control or exported entry point. They would approve a newly
submitted manifest without binding it to the earlier preview. Before exposing
those branches, require the exact reviewed manifest and add matching and
drift browser cases.

Use the CLI to carry out recovery. Run `adhd-hub backlog undo PLAN ISSUE`
with `--reopen` when the verified forge effects need compensation. Add
`--apply` to stage the pending action. Run `adhd-hub backlog pending` and then
`adhd-hub backlog approve ACTION` to inspect the actual pending manifest and
explicitly authorize it with the typed project slug and hidden operator key.
Check the recovery result before staging a separate detach. Staging alone
does not execute recovery. The API requires an interactive operator session
for approval and verifies the current manifest digest and remote counts.
