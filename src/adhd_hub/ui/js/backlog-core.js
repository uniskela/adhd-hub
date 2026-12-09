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
    no_project: "Pick a project above to scan its issues. Only projects with an Issue sync connection are listed.",
    no_connected_projects:
      "No projects have an Issue sync connection yet. Add one in Settings → Issue sync, then pick the project here.",
    not_connected:
      "This project has no Issue sync connection. Pick a connected project above, or add a connection in Settings → Issue sync.",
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
    ${preview.github_status_notice ? `<p>${escapeHtml(preview.github_status_notice)}</p>` : ""}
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

// The v1 preview flattens the same manifest the journal stores in payload.manifest.
const SHA256 = /^[a-f0-9]{64}$/;
const id = (value) => typeof value === "string" && value.length > 0 && value.length <= 64 &&
  !/[\s/\\%]/.test(value) && !/[\u0000-\u001f\u007f]/.test(value) && value !== "." && value !== "..";
const text = (value) => typeof value === "string";
const nonblank = (value) => text(value) && value.trim().length > 0;
const bool = (value) => typeof value === "boolean";
const uint = (value) => Number.isSafeInteger(value) && value >= 0 && !Object.is(value, -0);
const positiveInt = (value) => uint(value) && value > 0;
const hash = (value) => text(value) && value.length === 64 && SHA256.test(value);
const forgeId = (value) => text(value) && value.length <= 128 && /^[ -~]+$/.test(value) &&
  value.trim() === value;
const count = (value) => uint(value) && value <= 25;
const record = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const nullable = (check) => (value) => value === null || check(value);
const list = (check, max = Infinity) => (value) =>
  Array.isArray(value) && value.length <= max && value.every((item) => check(item));
const shortText = (max, min = 0) => (value) =>
  text(value) && Array.from(value).length >= min && Array.from(value).length <= max;

function matchesShape(value, required, optional = {}) {
  return record(value) &&
    Object.entries(required).every(([key, check]) => Object.hasOwn(value, key) && check(value[key])) &&
    Object.keys(value).every((key) =>
      Object.hasOwn(required, key) || (Object.hasOwn(optional, key) && optional[key](value[key])));
}

const forgeSegment = (value) => nonblank(value) && !/[^a-z0-9_.-]/.test(value) &&
  value !== "." && value !== "..";
function forgeHost(value) {
  if (!text(value)) return false;
  const named = /^[a-z0-9_](?:[a-z0-9._-]*[a-z0-9_])?(?::([1-9]\d{0,4}))?$/.exec(value);
  if (named) return named[0] === value && (!named[1] || Number(named[1]) <= 65535);
  if (!/^[0-9a-f:.]+$/.test(value) || value.split(":").length < 3) return false;
  try {
    return Boolean(new URL(`https://[${value}]`).hostname);
  } catch {
    return false;
  }
}
const repositoryFields = {
  provider: (value) => value === "github" || value === "gitea",
  host: forgeHost,
  owner: forgeSegment,
  repo: forgeSegment,
};
const repository = (value) => matchesShape(value, repositoryFields) &&
  (value.provider !== "github" || value.host === "github.com");
const issueIdentityFields = { ...repositoryFields, number: positiveInt };
const baseManifest = {
  plan_id: id,
  version: positiveInt,
  project_slug: nonblank,
  scan_id: id,
  policy_hash: hash,
  plan_token: hash,
  repository,
  repository_id: forgeId,
};
const protectionFlags = new Set([
  "external_author", "external_participants", "linked_pull_request", "pinned", "milestone",
  "assigned_other", "security", "public_bug", "feature_request", "release", "canonical_tracker",
  "recently_active", "locked", "protected_label", "protected_issue", "source_conflict", "incomplete_read",
]);
const flags = list((value) => protectionFlags.has(value));
const localItem = {
  number: positiveInt,
  identity: (value) => matchesShape(value, issueIdentityFields),
  revision: hash,
  body_hash: hash,
  comment_count: uint,
  linked_thread_id: nullable(id),
  disposition: (value) => DISPOSITIONS.includes(value) && value !== "skip",
  thread_id: id,
  create: bool,
  root: positiveInt,
  fingerprint: nullable(hash),
  flags,
  override: nullable(shortText(300, 1)),
  fields: (value) => matchesShape(value, {
    title: nullable(shortText(120, 1)),
    goal: nullable(shortText(300)),
    focus: nullable(shortText(300)),
    next_steps: list(shortText(200), 3),
    blocked_reason: nullable(shortText(300)),
    resume_step: nullable(shortText(300)),
    labels: list(shortText(160), 5),
    workstream: nullable(shortText(160)),
  }),
};
const remoteItem = {
  number: positiveInt,
  identity: localItem.identity,
  local_operation_id: id,
  baseline: hash,
  label: nonblank,
  close_reason: (value) => value === "not_planned" || value === null,
  supersedes: nullable(id),
  writes: list((value) => ["label", "comment", "close"].includes(value), 3),
  comment: nullable(nonblank),
  label_id: positiveInt,
};
const remoteRefresh = {
  refresh: (value) => matchesShape(value, {
    snapshot_id: hash,
    revision: hash,
    title: text,
    body_hash: hash,
    comment_count: uint,
    url: nonblank,
    protection_flags: flags,
  }),
};
const localManifest = {
  ...baseManifest,
  phase: (value) => value === "local",
  items: list((value) => matchesShape(value, localItem)),
};
const remoteManifest = {
  ...baseManifest,
  phase: (value) => value === "remote",
  actor: (value) => matchesShape(value, { id: forgeId, login: nonblank }),
  require_backup: bool,
  refresh_reason: nullable(shortText(300, 1)),
  expected_close_count: count,
  expected_comment_count: count,
  expected_reopen_count: count,
  items: list((value) => matchesShape(value, remoteItem, remoteRefresh), 25),
};
const remotePolicy = {
  remote_policy_revision: nullable(id),
  remote_policy_hash: hash,
  github_status_notice: shortText(300, 1),
};

function validManifest(manifest) {
  const remote = manifest?.phase === "remote";
  if (!(remote ? matchesShape(manifest, remoteManifest, remotePolicy)
    : matchesShape(manifest, localManifest)) || !manifest.items.length) return false;

  const items = new Map(manifest.items.map((item) => [item.number, item]));
  if (items.size !== manifest.items.length || manifest.items.some(({ number, identity }) =>
    number !== identity.number ||
    Object.keys(repositoryFields).some((key) => identity[key] !== manifest.repository[key]))) return false;

  if (!remote) {
    return manifest.items.every((item) => {
      const root = items.get(item.root);
      return root?.root === item.root && root.thread_id === item.thread_id &&
        (!item.create || (item.number === item.root && item.fingerprint === null));
    });
  }
  return (!Object.hasOwn(manifest, "github_status_notice") || manifest.repository.provider === "github") &&
    Object.hasOwn(manifest, "remote_policy_revision") === Object.hasOwn(manifest, "remote_policy_hash") &&
    (manifest.refresh_reason === null || items.size === 1) &&
    manifest.expected_close_count === items.size &&
    manifest.expected_comment_count === manifest.items.filter((item) => item.comment !== null).length &&
    manifest.expected_reopen_count === 0 &&
    manifest.items.every((item) =>
      new Set(item.writes).size === item.writes.length && item.writes.includes("close") &&
      item.writes.includes("comment") === (item.comment !== null) &&
      item.close_reason === (manifest.repository.provider === "github" ? "not_planned" : null) &&
      Object.hasOwn(item, "refresh") === (manifest.refresh_reason !== null));
}

// scanner.digest sorts object keys, emits ASCII, and preserves JSON array order.
function canonicalManifest(value) {
  if (Array.isArray(value)) return `[${value.map(canonicalManifest).join(",")}]`;
  if (record(value)) {
    const pairs = Object.keys(value).sort((a, b) => Number(a > b) - Number(a < b)).map((key) =>
      `${canonicalManifest(key)}:${canonicalManifest(value[key])}`);
    return `{${pairs.join(",")}}`;
  }
  return JSON.stringify(value).replace(/[\u007f-\uffff]/g, (char) =>
    String.raw`\u${char.codePointAt(0).toString(16).padStart(4, "0")}`);
}

// FIPS 180-4 SHA-256 for the ASCII manifest. The Hub also serves private HTTP clients
// where SubtleCrypto is unavailable.
const SHA256_ROUND = [
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];
const rotate = (word, bits) => (word >>> bits) | (word << (32 - bits));

function sha256(ascii) {
  const bytes = new Uint8Array(Math.ceil((ascii.length + 9) / 64) * 64);
  new TextEncoder().encodeInto(ascii, bytes);
  bytes[ascii.length] = 0x80;
  const view = new DataView(bytes.buffer);
  view.setBigUint64(bytes.length - 8, BigInt(ascii.length) * 8n);
  const state = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const words = new Uint32Array(64);
  for (let offset = 0; offset < bytes.length; offset += 64) {
    for (let i = 0; i < 16; i += 1) words[i] = view.getUint32(offset + i * 4);
    for (let i = 16; i < 64; i += 1) {
      const x = words[i - 15], y = words[i - 2];
      const small0 = rotate(x, 7) ^ rotate(x, 18) ^ (x >>> 3);
      const small1 = rotate(y, 17) ^ rotate(y, 19) ^ (y >>> 10);
      words[i] = words[i - 16] + small0 + words[i - 7] + small1;
    }
    let [a, b, c, d, e, f, g, h] = state;
    for (let i = 0; i < 64; i += 1) {
      const big0 = rotate(a, 2) ^ rotate(a, 13) ^ rotate(a, 22);
      const big1 = rotate(e, 6) ^ rotate(e, 11) ^ rotate(e, 25);
      const choice = (e & f) ^ (~e & g);
      const majority = (a & b) ^ (a & c) ^ (b & c);
      const first = (h + big1 + choice + SHA256_ROUND[i] + words[i]) >>> 0;
      const second = (big0 + majority) >>> 0;
      h = g; g = f; f = e; e = (d + first) >>> 0;
      d = c; c = b; b = a; a = (first + second) >>> 0;
    }
    [a, b, c, d, e, f, g, h].forEach((word, index) => { state[index] += word; });
  }
  return Array.from(state, (word) => word.toString(16).padStart(8, "0")).join("");
}

function freezeJson(value) {
  if (value !== null && typeof value === "object") {
    Object.values(value).forEach(freezeJson);
    Object.freeze(value);
  }
  return value;
}

export function confirmationMatchesContext(snapshot, ctx = {}) {
  if (!snapshot) return false;
  const manifest = snapshot.manifest;
  return manifest.project_slug === ctx.projectSlug && manifest.plan_id === ctx.planId &&
    manifest.version === ctx.planVersion && manifest.phase === ctx.phase &&
    manifest.scan_id === ctx.scanId && manifest.policy_hash === ctx.policyHash &&
    manifest.refresh_reason === ctx.refreshReason;
}

export function createConfirmationSnapshot({ preview, issueNumbers, ...context }) {
  if (!record(preview)) return null;
  const { schema_version, approval_hash, ...manifest } = preview;
  if (schema_version !== 1 || !hash(approval_hash) || !validManifest(manifest) ||
    !confirmationMatchesContext({ manifest }, context)) return null;
  if (issueNumbers && (new Set(issueNumbers).size !== manifest.items.length ||
    !manifest.items.every(({ number }) => issueNumbers.includes(number)))) return null;

  const canonical = canonicalManifest(manifest);
  if (sha256(canonical) !== approval_hash) return null;
  return Object.freeze({
    approvalHash: approval_hash,
    manifest: freezeJson(JSON.parse(canonical)),
    canonical,
  });
}

export function submittedActionMatchesSnapshot(action, snapshot) {
  if (!snapshot || !id(action?.id) || action.status !== "pending") return false;
  const { approval_hash, manifest } = action.payload || {};
  const kind = snapshot.manifest.phase === "remote" ? "backlog_remote_reconcile" : "backlog_plan_apply";
  return action.kind === kind && approval_hash === snapshot.approvalHash &&
    validManifest(manifest) && canonicalManifest(manifest) === snapshot.canonical;
}

export function previewFromConfirmation(snapshot) {
  return snapshot && { ...snapshot.manifest, approval_hash: snapshot.approvalHash };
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
