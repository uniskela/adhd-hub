# Forge Backlog Manager acceptance report

This report covers the integrated stack in `uniskela/adhd-hub`. The approved
architecture is [#371](https://github.com/uniskela/adhd-hub/pull/371).
The scanner and advisory engine are in [#372](https://github.com/uniskela/adhd-hub/pull/372),
local migration in [#373](https://github.com/uniskela/adhd-hub/pull/373), remote
reconciliation in [#374](https://github.com/uniskela/adhd-hub/pull/374), and the
web experience in [#375](https://github.com/uniskela/adhd-hub/pull/375).
The [CLI and MCP changes](https://github.com/uniskela/adhd-hub/pull/376) build
on the web experience. [Policy and health](https://github.com/uniskela/adhd-hub/pull/377)
builds on the CLI and MCP.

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

Verification uses synthetic issues, mock provider transports and temporary
databases. Browser servers bind to loopback. Live forge writes, real provider
AI calls, deployment, and migration of production repositories are outside
this verification. Forge versions that omit reliable attribution can leave
an ambiguous operation in `needs_review`.

See [Forge backlog migration](../public/forge-backlog-migration.md) for setup,
CLI and policy configuration, migration states, and supported recovery.
