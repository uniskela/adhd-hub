/**
 * Pure Forge Backlog Manager UI helpers — no DOM, no fetch.
 * Backend remains authoritative for permissions and operation state.
 */

export const WIZARD_STEPS = [
  { id: "overview", label: "Overview" },
  { id: "scan", label: "Scan" },
  { id: "suggestions", label: "Suggestions" },
  { id: "plan", label: "Edit plan" },
  { id: "confirm", label: "Confirm import" },
  { id: "progress", label: "Results" },
  { id: "closure", label: "Eligible closure" },
  { id: "history", label: "History" },
  { id: "recovery", label: "Recovery" },
];

export const DISPOSITIONS = ["skip", "mirror", "migrate", "consolidate", "reference"];

export const RECOVERY_LABELS = {
  imported: "Imported successfully",
  already_imported: "Already imported",
  awaiting: "Awaiting confirmation",
  remote_failed: "Remote closure failed",
  needs_reconciliation: "Needs reconciliation",
  restored: "Restored",
  conflict: "Recovery conflict",
  running: "In progress",
  unknown: "Status unknown",
};

const ALARM = /\b(overdue|urgent|alarm|you failed|critical|asap)\b/i;

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function calmCopy(text) {
  const value = String(text || "");
  if (ALARM.test(value)) return value.replace(ALARM, "noted");
  return value;
}

export function isProtectedItem(item) {
  const flags = item?.issue?.protection_flags || item?.protection_flags || [];
  return Array.isArray(flags) && flags.length > 0;
}

export function dispositionOf(item) {
  return item?.deterministic?.disposition || item?.disposition || "skip";
}

export function overviewCounts(summary, items = [], planItems = []) {
  const list = Array.isArray(items) ? items : [];
  const plan = Array.isArray(planItems) ? planItems : [];
  const protectedCount =
    typeof summary?.protected_count === "number"
      ? summary.protected_count
      : list.filter((row) => isProtectedItem(row)).length;
  const candidates = list.filter((row) => {
    const d = dispositionOf(row);
    return d === "migrate" || d === "consolidate" || d === "mirror";
  }).length;
  const duplicates = list.filter((row) => {
    const rel = row?.deterministic?.relationship;
    return rel === "same_outcome" || rel === "checkpoint_of";
  }).length;
  const retained = list.filter((row) => row?.issue?.linked_thread_id).length;
  const review = plan.filter(
    (row) =>
      (row.protection_flags || []).length &&
      !row.protection_override &&
      !["skip", "mirror", "reference"].includes(row.disposition)
  ).length;
  return {
    scanned: summary?.issue_count ?? list.length,
    candidates,
    duplicates,
    protected: protectedCount,
    retained,
    review,
    clusters: summary?.cluster_count ?? 0,
    truncated: Boolean(summary?.truncated),
  };
}

export function filterItems(items, filters = {}) {
  const {
    workstream = "",
    disposition = "",
    source = "",
    label = "",
    review = "",
    query = "",
  } = filters;
  const q = String(query || "").trim().toLowerCase();
  return (items || []).filter((row) => {
    const issue = row.issue || row;
    const det = row.deterministic || {};
    const planDisp = row.disposition || det.disposition;
    if (disposition && planDisp !== disposition) return false;
    if (workstream) {
      const key = String(det.workstream_key ?? det.cluster_key ?? "");
      if (key !== String(workstream)) return false;
    }
    if (source === "trusted" && issue.author_role !== "trusted") return false;
    if (source === "external" && issue.author_role === "trusted") return false;
    if (label) {
      const labels = (issue.labels || []).map((value) => String(value).toLowerCase());
      if (!labels.includes(String(label).toLowerCase())) return false;
    }
    if (review === "protected" && !isProtectedItem(row)) return false;
    if (review === "manual" && !isProtectedItem(row) && planDisp !== "skip") return false;
    if (review === "ai" && !(row.ai || row.ai_status === "ok" || row.ai_status === "cached")) {
      return false;
    }
    if (q) {
      const hay = `${issue.title || ""} ${(issue.labels || []).join(" ")} #${issue.identity?.number || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

export function groupByCluster(items) {
  const groups = new Map();
  for (const row of items || []) {
    const key = row.deterministic?.cluster_key ?? row.issue?.identity?.number ?? 0;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  return [...groups.entries()]
    .map(([key, members]) => ({
      key,
      members: members.sort(
        (a, b) => (a.issue?.identity?.number || 0) - (b.issue?.identity?.number || 0)
      ),
    }))
    .sort((a, b) => a.key - b.key);
}

export function defaultBulkSelection(planItems) {
  // Never preselect protected or destructive dispositions.
  return (planItems || [])
    .filter((item) => {
      if ((item.protection_flags || []).length && !item.protection_override) return false;
      return item.disposition === "mirror" || item.disposition === "reference";
    })
    .map((item) => item.issue_number);
}

export function operationRecoveryState(operation, itemNumber = null) {
  if (!operation) return "unknown";
  const status = operation.status;
  if (status === "queued" || status === "running") return "running";
  if (status === "interrupted") return "needs_reconciliation";
  const steps = (operation.steps || []).filter(
    (step) => itemNumber == null || step.issue_number === itemNumber
  );
  if (!steps.length) {
    if (status === "awaiting_local_approval" || status === "awaiting_remote_approval") {
      return "awaiting";
    }
    return "unknown";
  }
  const failed = steps.filter((step) =>
    ["failed_permanent", "failed_retryable", "needs_review"].includes(step.status)
  );
  const succeeded = steps.every((step) => step.status === "succeeded");
  if (failed.some((step) => String(step.last_error_code || "").includes("conflict"))) {
    return "conflict";
  }
  if (failed.some((step) => ["close", "label", "comment"].includes(step.step))) {
    return "remote_failed";
  }
  if (failed.length) return "needs_reconciliation";
  if (operation.phase === "reopen" && succeeded) return "restored";
  if (operation.phase === "local" && succeeded) return "imported";
  if (status === "completed") return "imported";
  return "unknown";
}

export function recoveryLabel(code) {
  return RECOVERY_LABELS[code] || RECOVERY_LABELS.unknown;
}

export function aiUncertaintyLabel(level) {
  if (level === "high") return "Higher uncertainty";
  if (level === "medium") return "Some uncertainty";
  if (level === "low") return "Lower uncertainty";
  return "Uncertainty unknown";
}

export function wizardSteps({ remoteEligible = false } = {}) {
  return WIZARD_STEPS.filter((step) => remoteEligible || step.id !== "closure");
}

export function renderWizardNav(activeStep, { remoteEligible = false } = {}) {
  const steps = wizardSteps({ remoteEligible });
  const index = Math.max(
    0,
    steps.findIndex((step) => step.id === activeStep)
  );
  const current = steps[index] || steps[0];
  const prev = index > 0 ? steps[index - 1] : null;
  const next = index < steps.length - 1 ? steps[index + 1] : null;
  const list = `<ol class="backlog-wizard backlog-wizard-full" aria-label="Migration steps">${steps
    .map((step) => {
      const isCurrent = step.id === current?.id;
      return `<li class="backlog-wizard-step${isCurrent ? " is-current" : ""}"${
        isCurrent ? ' aria-current="step"' : ""
      }><button type="button" data-backlog-step="${escapeHtml(step.id)}">${escapeHtml(
        step.label
      )}</button></li>`;
    })
    .join("")}</ol>`;
  const compact = `<div class="backlog-stepper-compact" role="group" aria-label="Current migration step">
    <button type="button" class="ghost backlog-stepper-nav" data-backlog-step-nav="prev"${
      prev ? ` data-backlog-step="${escapeHtml(prev.id)}" aria-label="Previous step: ${escapeHtml(prev.label)}"` : " disabled aria-label=\"Previous step\""
    }>‹</button>
    <p class="backlog-stepper-current">
      <span class="backlog-stepper-index">${escapeHtml(index + 1)}/${escapeHtml(steps.length)}</span>
      <span class="backlog-stepper-label">${escapeHtml(current?.label || "Overview")}</span>
    </p>
    <button type="button" class="ghost backlog-stepper-nav" data-backlog-step-nav="next"${
      next ? ` data-backlog-step="${escapeHtml(next.id)}" aria-label="Next step: ${escapeHtml(next.label)}"` : " disabled aria-label=\"Next step\""
    }>›</button>
  </div>
  <details class="backlog-stepper-menu">
    <summary>All steps</summary>
    ${list.replace('class="backlog-wizard backlog-wizard-full"', 'class="backlog-wizard backlog-wizard-menu"')}
  </details>`;
  return `<nav class="backlog-stepper" aria-label="Migration steps">${compact}${list}</nav>`;
}

export function renderOverviewCards(counts) {
  const entries = [
    ["Scanned", counts.scanned],
    ["Migration candidates", counts.candidates],
    ["Possible duplicates", counts.duplicates],
    ["Protected", counts.protected],
    ["Already linked", counts.retained],
    ["Needs review", counts.review],
  ];
  return `<ul class="backlog-stat-grid" aria-label="Backlog overview counts">${entries
    .map(
      ([label, value]) =>
        `<li><span class="backlog-stat-value">${escapeHtml(value)}</span><span class="backlog-stat-label">${escapeHtml(
          label
        )}</span></li>`
    )
    .join("")}</ul>${
    counts.truncated
      ? `<p class="hint">Listing stopped at the read limit. Scan again later for the rest.</p>`
      : ""
  }`;
}

export function renderEmptyState(kind) {
  const copy = {
    disabled:
      "Backlog tools are off on this Hub. Turn on backlog support in the server settings when you are ready.",
    no_project: "Choose a project with an Issue sync connection first.",
    no_scan: "No scan yet. Start with a read-only scan of the configured repository.",
    no_items: "Nothing matched these filters.",
    no_history: "No migrations recorded in this browser session yet.",
  };
  return `<div class="backlog-empty" role="status"><p>${escapeHtml(
    copy[kind] || copy.no_items
  )}</p></div>`;
}

export function renderClusterGroups(groups) {
  if (!groups.length) return renderEmptyState("no_items");
  return `<div class="backlog-groups">${groups
    .map((group) => {
      const title =
        group.members.length > 1
          ? `Group around #${group.key} · ${group.members.length} issues`
          : `Issue #${group.members[0]?.issue?.identity?.number || group.key}`;
      const body = group.members
        .map((row) => {
          const issue = row.issue || {};
          const number = issue.identity?.number;
          const flags = (issue.protection_flags || []).join(", ");
          const disp = dispositionOf(row);
          const ai = row.ai
            ? `<span class="backlog-chip backlog-chip-ai" title="${escapeHtml(
                aiUncertaintyLabel(row.ai.suggestion?.uncertainty)
              )}">Suggested…</span>`
            : "";
          return `<article class="backlog-issue-card" data-issue="${escapeHtml(number)}">
            <header>
              <a class="backlog-issue-link" href="${escapeHtml(issue.canonical_url || "#")}" target="_blank" rel="noopener">${escapeHtml(
                `#${number}`
              )}</a>
              <h3>${escapeHtml(issue.title || "Untitled")}</h3>
            </header>
            <p class="hint">${escapeHtml(disp)}${flags ? ` · ${escapeHtml(flags)}` : ""}${
            issue.linked_thread_id ? " · already linked" : ""
          }</p>
            ${ai}
          </article>`;
        })
        .join("");
      return `<details class="backlog-group"${group.members.length === 1 ? " open" : ""}>
        <summary>${escapeHtml(title)}</summary>
        <div class="backlog-group-body">${body}</div>
      </details>`;
    })
    .join("")}</div>`;
}

export function renderProtectedSection(items) {
  const protectedItems = (items || []).filter((row) => isProtectedItem(row));
  if (!protectedItems.length) return "";
  return `<details class="backlog-protected">
    <summary>Protected issues (${protectedItems.length})</summary>
    <ul class="backlog-protected-list">${protectedItems
      .map((row) => {
        const issue = row.issue || {};
        return `<li><a href="${escapeHtml(issue.canonical_url || "#")}" target="_blank" rel="noopener">#${escapeHtml(
          issue.identity?.number
        )}</a> ${escapeHtml(issue.title || "")}
        <span class="hint">${escapeHtml((issue.protection_flags || []).join(", "))}</span></li>`;
      })
      .join("")}</ul>
  </details>`;
}

export function renderPlanEditor(plan, { threads = [] } = {}) {
  if (!plan?.items?.length) return renderEmptyState("no_items");
  const threadOptions = threads
    .filter((thread) => thread.status === "open" || thread.status === "blocked")
    .map(
      (thread) =>
        `<option value="existing:${escapeHtml(thread.id)}">${escapeHtml(
          thread.summary || thread.id
        )}</option>`
    )
    .join("");
  return `<div class="backlog-plan-list" role="list">${plan.items
    .map((item) => {
      const locked =
        (item.protection_flags || []).length > 0 && !item.protection_override;
      const destKind = item.destination?.kind || "new_thread";
      const destValue =
        destKind === "existing_thread"
          ? `existing:${item.destination.thread_id}`
          : destKind === "cluster"
            ? `cluster:${item.destination.issue_number}`
            : "new";
      const aiChip = item.ai
        ? `<button type="button" class="backlog-chip backlog-chip-ai" data-accept-ai="${escapeHtml(
            item.issue_number
          )}" ${locked ? "disabled" : ""}>Suggested… ${escapeHtml(
            aiUncertaintyLabel(item.ai.suggestion?.uncertainty)
          )}</button>
          <button type="button" class="link-button" data-dismiss-ai="${escapeHtml(
            item.issue_number
          )}">Dismiss suggestion</button>`
        : "";
      return `<article class="backlog-plan-row${locked ? " is-locked" : ""}" role="listitem" data-plan-issue="${escapeHtml(
        item.issue_number
      )}">
        <header>
          <strong>#${escapeHtml(item.issue_number)}</strong>
          <span class="hint">${escapeHtml(item.disposition_source || "deterministic")}</span>
        </header>
        <label>Disposition
          <select data-field="disposition" ${locked ? "disabled" : ""}>
            ${DISPOSITIONS.map(
              (value) =>
                `<option value="${value}"${item.disposition === value ? " selected" : ""}>${value}</option>`
            ).join("")}
          </select>
        </label>
        <label>Destination
          <select data-field="destination" ${locked ? "disabled" : ""}>
            <option value="new"${destValue === "new" ? " selected" : ""}>New thread</option>
            ${threadOptions.replace(
              `value="existing:${escapeHtml(item.destination?.thread_id || "")}"`,
              `value="existing:${escapeHtml(item.destination?.thread_id || "")}" selected`
            )}
          </select>
        </label>
        <label>Title
          <input data-field="title" value="${escapeHtml(item.proposed_fields?.title || "")}" ${
            locked ? "disabled" : ""
          } maxlength="120" />
        </label>
        <label>Goal
          <textarea data-field="goal" rows="2" ${locked ? "disabled" : ""}>${escapeHtml(
            item.proposed_fields?.goal || ""
          )}</textarea>
        </label>
        ${
          locked
            ? `<label>Override reason
                <input data-field="override" maxlength="300" placeholder="Why this protected issue may move" />
                <button type="button" class="ghost compact" data-override="${escapeHtml(
                  item.issue_number
                )}">Unlock with reason</button>
              </label>`
            : item.protection_override
              ? `<p class="hint">Override noted: ${escapeHtml(item.protection_override)}</p>`
              : ""
        }
        ${aiChip}
        ${
          item.ai?.suggestion
            ? `<details class="backlog-ai-evidence"><summary>Suggestion details</summary>
                <p>${escapeHtml(item.ai.suggestion.reasoning_summary || "")}</p>
                <ul>${(item.ai.suggestion.evidence || [])
                  .map((line) => `<li>${escapeHtml(line)}</li>`)
                  .join("")}</ul>
                <p class="hint">Advisory only — not a verified fact.</p>
              </details>`
            : ""
        }
      </article>`;
    })
    .join("")}</div>`;
}

export function renderComparison(issue, destination) {
  return `<div class="backlog-compare">
    <section aria-labelledby="backlog-compare-source">
      <h3 id="backlog-compare-source">Source issue</h3>
      <p><a href="${escapeHtml(issue?.canonical_url || "#")}" target="_blank" rel="noopener">#${escapeHtml(
        issue?.identity?.number
      )}</a> ${escapeHtml(issue?.title || "")}</p>
      <dl>
        <div><dt>Goal</dt><dd>${escapeHtml(issue?.structured?.goal || "—")}</dd></div>
        <div><dt>Focus</dt><dd>${escapeHtml(issue?.structured?.focus || "—")}</dd></div>
        <div><dt>Resume</dt><dd>${escapeHtml(issue?.structured?.resume_step || "—")}</dd></div>
      </dl>
    </section>
    <section aria-labelledby="backlog-compare-dest">
      <h3 id="backlog-compare-dest">Destination</h3>
      <p>${escapeHtml(destination?.summary || "New Hub thread")}</p>
      <dl>
        <div><dt>Goal</dt><dd>${escapeHtml(destination?.goal || "—")}</dd></div>
        <div><dt>Focus</dt><dd>${escapeHtml(destination?.focus || "—")}</dd></div>
        <div><dt>Resume</dt><dd>${escapeHtml(destination?.resume_step || "—")}</dd></div>
      </dl>
    </section>
  </div>`;
}

export function renderPreviewSummary(preview, phase = "local", { collapseAfter = 6 } = {}) {
  if (!preview) return renderEmptyState("no_items");
  const items = preview.items || [];
  const creates = items.filter((row) => row.create).length;
  const updates = items.length - creates;
  const closes = preview.expected_close_count || 0;
  const comments = preview.expected_comment_count || 0;
  const body =
    phase === "remote"
      ? `Labels, comments, and closes for ${items.length} issue${items.length === 1 ? "" : "s"}. Confirm ${closes} close${
          closes === 1 ? "" : "s"
        } and ${comments} comment${comments === 1 ? "" : "s"}. No Hub fields change.`
      : `Creates ${creates} thread${creates === 1 ? "" : "s"}, updates ${updates} existing destination${
          updates === 1 ? "" : "s"
        }. No forge writes in this step.`;
  const listItems = items
    .map(
      (row) =>
        `<li>#${escapeHtml(row.number)} → ${escapeHtml(
          row.disposition || row.writes?.join(", ") || "item"
        )}</li>`
    )
    .join("");
  const list =
    items.length > collapseAfter
      ? `<details class="backlog-preview-list">
          <summary>${escapeHtml(items.length)} issues in this confirmation</summary>
          <ul>${listItems}</ul>
        </details>`
      : items.length
        ? `<ul class="backlog-preview-list">${listItems}</ul>`
        : "";
  return `<div class="backlog-preview">
    <p>${escapeHtml(calmCopy(body))}</p>
    <p class="hint">Approval hash <code>${escapeHtml(preview.approval_hash || "")}</code></p>
    ${list}
  </div>`;
}

export function renderOperationProgress(operation) {
  if (!operation) return renderEmptyState("no_history");
  const recovery = operationRecoveryState(operation);
  return `<div class="backlog-progress" data-recovery="${escapeHtml(recovery)}">
    <p><strong>${escapeHtml(recoveryLabel(recovery))}</strong>
      <span class="hint">Operation ${escapeHtml(operation.status || "")}</span></p>
    <table class="backlog-steps">
      <thead><tr><th scope="col">Issue</th><th scope="col">Step</th><th scope="col">Status</th><th scope="col">Note</th></tr></thead>
      <tbody>${(operation.steps || [])
        .map(
          (step) => `<tr>
            <td>#${escapeHtml(step.issue_number)}</td>
            <td>${escapeHtml(step.step)}</td>
            <td>${escapeHtml(step.status)}</td>
            <td>${escapeHtml(step.last_error_code || "")}</td>
          </tr>`
        )
        .join("")}</tbody>
    </table>
  </div>`;
}

export function renderHistory(entries) {
  if (!entries?.length) return renderEmptyState("no_history");
  return `<ul class="backlog-history">${entries
    .map(
      (entry) => `<li>
        <button type="button" class="link-button" data-history-op="${escapeHtml(entry.operation_id)}">${escapeHtml(
          entry.label || entry.operation_id
        )}</button>
        <span class="hint">${escapeHtml(entry.status || "")} · ${escapeHtml(entry.when || "")}</span>
      </li>`
    )
    .join("")}</ul>`;
}

export function renderSourcesPanel(sources) {
  if (!sources) return renderEmptyState("no_items");
  const primary = sources.primary
    ? `<li><strong>Primary</strong> ${escapeHtml(sources.primary.owner)}/${escapeHtml(
        sources.primary.repo
      )}#${escapeHtml(sources.primary.number)}</li>`
    : "<li>No primary forge source</li>";
  const links = (sources.links || [])
    .map(
      (link) => `<li>
        <strong>${escapeHtml(link.role)}</strong>
        <a href="${escapeHtml(link.canonical_url || "#")}" target="_blank" rel="noopener">#${escapeHtml(
          link.issue_number
        )}</a>
        ${link.removed_at ? '<span class="hint">removed</span>' : ""}
        ${link.complete === false ? '<span class="hint">incomplete snapshot</span>' : ""}
      </li>`
    )
    .join("");
  return `<ul class="backlog-sources">${primary}${links}</ul>`;
}

export function approvalPayload(phase, preview, operatorKey) {
  const hash = preview?.approval_hash;
  if (!hash) return null;
  if (phase === "remote") {
    return {
      headers: { "X-Hub-Backlog-Approval": operatorKey },
      body: {
        confirm_remote_changes: true,
        approval_hash: hash,
        expected_close_count: preview.expected_close_count ?? 0,
        expected_comment_count: preview.expected_comment_count ?? 0,
        expected_reopen_count: preview.expected_reopen_count ?? 0,
      },
    };
  }
  return {
    headers: { "X-Hub-Backlog-Approval": operatorKey },
    body: {
      confirm_backlog_plan: true,
      approval_hash: hash,
    },
  };
}

/**
 * Immutable confirmation snapshot — UI must approve the reviewed preview, not
 * values recomputed later from mutable session state. Backend remains authoritative.
 */
export function createConfirmationSnapshot({
  projectSlug,
  planId,
  planVersion,
  phase,
  preview,
}) {
  const hash = preview?.approval_hash;
  if (!projectSlug || !planId || planVersion == null || !phase || !hash) return null;
  const items = Object.freeze(
    (preview.items || []).map((row) =>
      Object.freeze({
        number: row.number,
        create: Boolean(row.create),
        disposition: row.disposition || null,
        writes: Object.freeze([...(row.writes || [])]),
      })
    )
  );
  return Object.freeze({
    projectSlug: String(projectSlug),
    planId: String(planId),
    planVersion,
    phase: String(phase),
    approvalHash: String(hash),
    expectedCloseCount: preview.expected_close_count ?? 0,
    expectedCommentCount: preview.expected_comment_count ?? 0,
    expectedReopenCount: preview.expected_reopen_count ?? 0,
    items,
    summary: Object.freeze({
      itemCount: items.length,
      creates: items.filter((row) => row.create).length,
      updates: items.filter((row) => !row.create).length,
    }),
  });
}

export function confirmationMatchesContext(snapshot, ctx = {}) {
  if (!snapshot) return false;
  return (
    snapshot.projectSlug === ctx.projectSlug &&
    snapshot.planId === ctx.planId &&
    snapshot.planVersion === ctx.planVersion &&
    snapshot.phase === ctx.phase
  );
}

/**
 * Preview/submit payloads must carry the API contract identity fields.
 * Missing or mismatched identity fails closed — never filled from client state.
 */
export function previewIdentityMatches(preview, ctx = {}) {
  if (!preview || typeof preview !== "object") return false;
  if (!preview.approval_hash) return false;
  if (preview.phase !== ctx.phase) return false;
  if (preview.plan_id !== ctx.planId) return false;
  if (preview.project_slug !== ctx.projectSlug) return false;
  if (preview.version !== ctx.planVersion) return false;
  return true;
}

function sortedIssueNumbers(items) {
  return (items || [])
    .map((row) => row.number)
    .filter((n) => n != null)
    .map(Number)
    .sort((a, b) => a - b);
}

/**
 * Submitted pending-action payload must match the operator-reviewed snapshot.
 */
export function submittedActionMatchesSnapshot(action, snapshot) {
  if (!snapshot || !action?.payload) return false;
  const payload = action.payload;
  const manifest = payload.manifest;
  if (!manifest || typeof manifest !== "object") return false;
  if (payload.approval_hash !== snapshot.approvalHash) return false;
  if (manifest.plan_id !== snapshot.planId) return false;
  if (manifest.project_slug !== snapshot.projectSlug) return false;
  if (manifest.version !== snapshot.planVersion) return false;
  if (manifest.phase !== snapshot.phase) return false;
  if ((manifest.expected_close_count ?? 0) !== snapshot.expectedCloseCount) return false;
  if ((manifest.expected_comment_count ?? 0) !== snapshot.expectedCommentCount) return false;
  if ((manifest.expected_reopen_count ?? 0) !== snapshot.expectedReopenCount) return false;
  const left = sortedIssueNumbers(manifest.items);
  const right = sortedIssueNumbers(snapshot.items);
  if (left.length !== right.length) return false;
  for (let i = 0; i < left.length; i += 1) {
    if (left[i] !== right[i]) return false;
  }
  return true;
}

export function previewFromConfirmation(snapshot) {
  if (!snapshot) return null;
  return {
    approval_hash: snapshot.approvalHash,
    expected_close_count: snapshot.expectedCloseCount,
    expected_comment_count: snapshot.expectedCommentCount,
    expected_reopen_count: snapshot.expectedReopenCount,
    items: snapshot.items.map((row) => ({ ...row, writes: [...row.writes] })),
  };
}

export function isTerminalJobStatus(status) {
  return status === "done" || status === "failed" || status === "cancelled";
}

export function aiJobFeedback(status) {
  if (status === "done") {
    return {
      variant: "success",
      message: "AI suggestions refreshed. They stay advisory until you accept them.",
    };
  }
  if (status === "failed") {
    return {
      variant: "error",
      message: "AI analysis failed. Deterministic recommendations are still available.",
    };
  }
  if (status === "cancelled") {
    return {
      variant: "error",
      message: "AI analysis was cancelled. Deterministic recommendations are still available.",
    };
  }
  return {
    variant: "pending",
    message: "Analysing with AI…",
  };
}

export function parseDestinationValue(value) {
  if (!value || value === "new") return { kind: "new_thread" };
  if (value.startsWith("existing:")) {
    return { kind: "existing_thread", thread_id: value.slice("existing:".length) };
  }
  if (value.startsWith("cluster:")) {
    return { kind: "cluster", issue_number: Number(value.slice("cluster:".length)) };
  }
  return { kind: "new_thread" };
}
