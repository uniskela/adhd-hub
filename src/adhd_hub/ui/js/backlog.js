import { api } from "./api.js";
import { confirmDialog } from "./dom.js";
import { escapeHtml as escapeSafe, preferences, $, setMsg, state } from "./state.js";
import { showScreen } from "./screens.js";
import {
  aiJobFeedback,
  confirmationMatchesContext,
  createConfirmationSnapshot,
  defaultBulkSelection,
  filterItems,
  groupByCluster,
  isTerminalJobStatus,
  overviewCounts,
  parseDestinationValue,
  previewFromConfirmation,
  renderClusterGroups,
  renderComparison,
  renderEmptyState,
  renderHistory,
  renderOperationProgress,
  renderOverviewCards,
  renderPlanEditor,
  renderPreviewSummary,
  renderProtectedSection,
  renderSourcesPanel,
  renderWizardNav,
  submittedActionMatchesSnapshot,
  WIZARD_STEPS,
} from "./backlog-core.js";

const HISTORY_KEY = "adhd_hub_backlog_history";
const MAX_HISTORY = 30;
let availabilityRequest;
let approvalInFlight = false;
let previewGeneration = 0;
let mutationGeneration = 0;
/** Bumped when the Backlog switches project; async work started earlier drops its result. */
let projectEpoch = 0;
/** Bumped on every openBacklog call; an older call stops once a newer one starts. */
let openGeneration = 0;

const session = {
  available: null,
  step: "overview",
  projectSlug: null,
  /** Active projects with an Issue sync connection; null until loaded. */
  connectedProjects: null,
  projectTitles: new Map(),
  scanId: null,
  scan: null,
  items: [],
  plan: null,
  confirmation: null,
  phase: "local",
  operationId: null,
  operation: null,
  selectedIssue: null,
  pollTimer: null,
  filters: {
    workstream: "",
    disposition: "",
    source: "",
    label: "",
    review: "",
    query: "",
  },
};

function confirmationContext(phase = session.phase) {
  return {
    projectSlug: projectSlug(),
    planId: session.plan?.plan_id || null,
    planVersion: session.plan?.version,
    scanId: session.plan?.scan_id,
    policyHash: session.plan?.policy_hash,
    refreshReason: phase === "remote" ? null : undefined,
    phase,
  };
}

function clearConfirmation() {
  previewGeneration += 1;
  session.confirmation = null;
}

function bumpMutationGeneration() {
  mutationGeneration += 1;
}

function projectContext() {
  return { epoch: projectEpoch, slug: projectSlug(), scanId: session.scanId };
}

function contextCurrent(ctx, { sameScan = false } = {}) {
  return (
    ctx.epoch === projectEpoch &&
    ctx.slug === projectSlug() &&
    (!sameScan || ctx.scanId === session.scanId)
  );
}

function invalidateConfirmationUi() {
  clearConfirmation();
  paintConfirm();
  paintClosure();
  syncActionAvailability();
}

function activeConfirmation(phase = session.phase) {
  const snap = session.confirmation;
  if (!confirmationMatchesContext(snap, confirmationContext(phase))) return null;
  return snap;
}

function root() {
  return $("backlog-view");
}

function panel(id) {
  return root()?.querySelector(`[data-backlog-panel="${id}"]`);
}

function rememberHistory(entry) {
  const all = readHistory().filter((row) => row.operation_id !== entry.operation_id);
  all.unshift(entry);
  preferences.setItem(HISTORY_KEY, JSON.stringify(all.slice(0, MAX_HISTORY)));
}

function readHistory() {
  try {
    const parsed = JSON.parse(preferences.getItem(HISTORY_KEY) || "[]");
    return Array.isArray(parsed) ? parsed : [];
  } catch (_) {
    return [];
  }
}

async function detectAvailable(signal = availabilityRequest?.signal) {
  let available = false;
  try {
    const cfg = await api("/ai/config", { signal });
    available = Boolean(cfg?.backlog_available);
  } catch (_) {
    // Permission and transport failures keep the controls hidden.
  }
  if (signal?.aborted) return false;
  session.available = available;
  return available;
}

function projectSlug() {
  return session.projectSlug || state.projectFilter || null;
}

/** True unless the project list loaded and the slug has no Issue sync connection. */
function projectConnected(slug = projectSlug()) {
  if (!slug) return false;
  if (!session.connectedProjects) return true;
  return session.connectedProjects.some((project) => project.slug === slug);
}

function projectTitle(slug) {
  return session.projectTitles.get(slug) || slug;
}

async function loadBacklogProjects() {
  try {
    const rows = await api("/projects");
    const projects = (Array.isArray(rows) ? rows : []).filter((project) => !project.archived_at);
    session.projectTitles = new Map(projects.map((project) => [project.slug, project.title || project.slug]));
    session.connectedProjects = projects
      .filter((project) => project.forge_connection_profile_id)
      .map((project) => ({ slug: project.slug, title: project.title || project.slug }))
      .sort((a, b) => a.title.localeCompare(b.title));
  } catch (_) {
    // Keep the previous list; the server still validates the project on scan.
  }
  paintProjectPicker();
}

function paintProjectPicker() {
  const picker = $("backlog-project");
  if (!picker) return;
  const slug = projectSlug();
  const projects = session.connectedProjects || [];
  const options = [new Option(projects.length ? "Choose a project" : "No connected projects", "")];
  projects.forEach((project) => options.push(new Option(project.title, project.slug)));
  if (slug && !projects.some((project) => project.slug === slug)) {
    options.push(new Option(`${projectTitle(slug)} (no Issue sync connection)`, slug));
  }
  picker.replaceChildren(...options);
  picker.value = slug || "";
  picker.disabled = !projects.length && !slug;
}

async function waitJob(jobId, { timeoutMs = 60000 } = {}) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    const hit = await api(`/forge/jobs/${encodeURIComponent(jobId)}`).catch(() => null);
    if (isTerminalJobStatus(hit?.status)) {
      return hit;
    }
    await new Promise((resolve) => setTimeout(resolve, 400));
  }
  throw new Error("The background job is still running. Check progress again shortly.");
}

async function loadScanItems(scanId) {
  const rows = [];
  let cursor = null;
  for (let page = 0; page < 20; page += 1) {
    const query = new URLSearchParams({ limit: "200" });
    if (cursor) query.set("cursor", cursor);
    const payload = await api(`/backlog/scans/${encodeURIComponent(scanId)}/items?${query}`);
    rows.push(...(payload.items || []));
    cursor = payload.next_cursor;
    if (!cursor) break;
  }
  return rows;
}

function setControlEnabled(el, enabled) {
  if (!el) return;
  el.disabled = !enabled;
  el.setAttribute("aria-disabled", enabled ? "false" : "true");
}

function clearAiStatus() {
  const status = $("backlog-ai-status");
  if (!status) return;
  status.hidden = true;
  status.textContent = "";
  status.classList.remove("is-error", "is-pending", "is-success");
}

function showAiStatus(message, { variant = "info" } = {}) {
  const status = $("backlog-ai-status");
  if (!status) return;
  status.hidden = !message;
  status.textContent = message || "";
  status.classList.toggle("is-error", variant === "error" || variant === "failed");
  status.classList.toggle("is-pending", variant === "pending");
  status.classList.toggle("is-success", variant === "success");
}

function paintToolbar() {
  const toolbar = root()?.querySelector("[data-backlog-toolbar]");
  if (!toolbar) return;
  const step = session.step;
  const primaryByStep = {
    overview: "scan",
    scan: "plan",
    suggestions: "ai",
    plan: "plan",
    confirm: "scan",
    progress: "scan",
    closure: "scan",
    history: "scan",
    recovery: "scan",
  };
  const primary = primaryByStep[step] || "scan";
  const more = toolbar.querySelector(".backlog-toolbar-more");
  const moreBody = toolbar.querySelector(".backlog-toolbar-more-body");
  const narrow =
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(max-width: 720px)").matches;

  toolbar.querySelectorAll("[data-backlog-toolbar-action]").forEach((button) => {
    const action = button.dataset.backlogToolbarAction;
    const isPrimary = action === primary;
    button.classList.toggle("primary", isPrimary);
    button.classList.toggle("ghost", !isPrimary);
    button.dataset.backlogPriority = isPrimary ? "primary" : "secondary";
    if (!more || !moreBody) return;
    if (action === "safe") {
      if (button.parentElement !== moreBody) moreBody.appendChild(button);
      return;
    }
    const aiWrap = toolbar.querySelector(".backlog-toolbar-ai");
    if (action === "ai" && aiWrap) {
      if (narrow && !isPrimary) {
        if (aiWrap.parentElement !== moreBody) moreBody.appendChild(aiWrap);
      } else if (aiWrap.parentElement !== toolbar) {
        toolbar.insertBefore(aiWrap, more);
      }
      return;
    }
    if (narrow && !isPrimary) {
      if (button.parentElement !== moreBody) moreBody.appendChild(button);
    } else if (button.parentElement === moreBody) {
      toolbar.insertBefore(button, more);
    }
  });

  if (more) {
    const hasSecondary = Boolean(moreBody?.querySelector("[data-backlog-toolbar-action]"));
    const showSafe = step === "plan";
    more.hidden = !(hasSecondary && (narrow || showSafe));
    if (more.hidden) more.open = false;
  }
  setControlEnabled($("btn-backlog-scan"), projectConnected());
  setControlEnabled($("btn-backlog-plan"), Boolean(session.scanId));
  setControlEnabled($("btn-backlog-ai"), Boolean(session.scanId));
  setControlEnabled($("btn-backlog-select-safe"), Boolean(session.plan));
}

function syncActionAvailability() {
  const hasLocalPreview = Boolean(activeConfirmation("local"));
  const hasRemotePreview = Boolean(activeConfirmation("remote"));
  const busy = approvalInFlight;
  setControlEnabled($("btn-backlog-preview-local"), Boolean(session.plan) && !busy);
  setControlEnabled($("btn-backlog-approve-local"), hasLocalPreview && !busy);
  setControlEnabled($("btn-backlog-preview-remote"), Boolean(session.plan) && !busy);
  setControlEnabled($("btn-backlog-approve-remote"), hasRemotePreview && !busy);
  paintToolbar();
  if (busy) {
    setControlEnabled($("btn-backlog-scan"), false);
    setControlEnabled($("btn-backlog-plan"), false);
    setControlEnabled($("btn-backlog-ai"), false);
    setControlEnabled($("btn-backlog-select-safe"), false);
  }
}

function focusActiveStep() {
  const currentPanel = panel(session.step);
  const heading = currentPanel?.querySelector("h2");
  if (heading) {
    if (!heading.hasAttribute("tabindex")) heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
    return;
  }
  const navCurrent =
    root()?.querySelector(".backlog-stepper-compact .backlog-stepper-label") ||
    root()?.querySelector('.backlog-wizard-step.is-current button');
  navCurrent?.focus?.({ preventScroll: true });
}

function paintShell() {
  const view = root();
  if (!view) return;
  const remoteEligible = Boolean(
    session.plan &&
      ["local_applied", "local_partial", "awaiting_remote_approval", "reconciled", "remote_partial"].includes(
        session.plan.state
      )
  );
  const nav = $("backlog-wizard-nav");
  if (nav) nav.innerHTML = renderWizardNav(session.step, { remoteEligible });
  WIZARD_STEPS.forEach((step) => {
    const el = panel(step.id);
    if (el) el.hidden = step.id !== session.step;
  });
  const projectLabel = $("backlog-project-label");
  if (projectLabel) {
    const slug = projectSlug();
    let label = "No project selected";
    if (slug && projectConnected(slug)) label = `${projectTitle(slug)} · Issue sync connected`;
    else if (slug) label = `${projectTitle(slug)} has no Issue sync connection`;
    projectLabel.textContent = label;
  }
  paintProjectPicker();
  syncActionAvailability();
}

function paintOverview() {
  const host = $("backlog-overview-body");
  if (!host) return;
  if (session.available === false) {
    host.innerHTML = renderEmptyState("disabled");
    return;
  }
  if (!projectSlug()) {
    host.innerHTML = renderEmptyState(
      session.connectedProjects?.length === 0 ? "no_connected_projects" : "no_project"
    );
    return;
  }
  if (!projectConnected()) {
    host.innerHTML = renderEmptyState("not_connected");
    return;
  }
  if (!session.scan) {
    host.innerHTML = renderEmptyState("no_scan");
    return;
  }
  const counts = overviewCounts(session.scan, session.items, session.plan?.items);
  host.innerHTML = renderOverviewCards(counts);
}

function paintScan() {
  const host = $("backlog-scan-body");
  if (!host) return;
  if (!session.scan) {
    host.innerHTML = renderEmptyState("no_scan");
    return;
  }
  const filtered = filterItems(session.items, session.filters);
  const groups = groupByCluster(filtered);
  host.innerHTML = `
    <p class="hint">${escapeSafe(session.scan.status)} · ${Number(session.scan.issue_count) || 0} issues · ${escapeSafe(
      session.scan.repository?.owner || ""
    )}/${escapeSafe(session.scan.repository?.repo || "")}</p>
    ${renderClusterGroups(groups)}
    ${renderProtectedSection(session.items)}
  `;
  host.querySelectorAll("[data-issue]").forEach((card) => {
    card.addEventListener("click", (event) => {
      if (event.target.closest("a, button")) return;
      session.selectedIssue = Number(card.dataset.issue);
      paintCompare();
      setStep("suggestions");
    });
  });
}

function paintCompare() {
  const host = $("backlog-compare-body");
  if (!host) return;
  const row = session.items.find(
    (item) => item.issue?.identity?.number === session.selectedIssue
  );
  if (!row) {
    host.innerHTML = renderEmptyState("no_items");
    return;
  }
  const destId =
    row.deterministic?.destination?.thread_id ||
    row.deterministic?.candidate_thread_ids?.[0] ||
    row.issue?.linked_thread_id;
  const destination = (state.threadsCache || []).find((thread) => thread.id === destId) || null;
  host.innerHTML = `
    ${renderComparison(row.issue, destination)}
    <div class="backlog-ai-block" id="backlog-ai-block"></div>
  `;
  paintAiBlock(row);
}

function paintAiBlock(row) {
  const host = $("backlog-ai-block");
  if (!host) return;
  if (!row.ai) {
    host.innerHTML = `<p class="hint">No AI suggestion on this issue. Deterministic guidance still applies.</p>`;
    return;
  }
  const suggestion = row.ai.suggestion || {};
  host.innerHTML = `<section class="backlog-ai-card" aria-label="AI suggestion">
    <p><strong>Suggested…</strong> ${escapeSafe(suggestion.disposition || "")}
      <span class="hint">${escapeSafe(
        suggestion.uncertainty ? `uncertainty: ${suggestion.uncertainty}` : "advisory"
      )}</span></p>
    <p>${escapeSafe(suggestion.reasoning_summary || "")}</p>
    <ul>${(suggestion.evidence || []).map((line) => `<li>${escapeSafe(line)}</li>`).join("")}</ul>
    <p class="hint">Advisory only — not a verified fact. You can accept, edit, or dismiss it in the plan.</p>
  </section>`;
}

function paintPlan() {
  const host = $("backlog-plan-body");
  if (!host) return;
  if (!session.plan) {
    host.innerHTML = renderEmptyState("no_items");
    return;
  }
  host.innerHTML = renderPlanEditor(session.plan, {
    threads: state.threadsCache || [],
  });
  wirePlanEditor(host);
}

function wirePlanEditor(host) {
  host.querySelectorAll("[data-accept-ai]").forEach((button) => {
    button.addEventListener("click", () =>
      patchItem(Number(button.dataset.acceptAi), { accept_ai: true }).catch((err) =>
        setMsg(err.message, { error: true })
      )
    );
  });
  host.querySelectorAll("[data-dismiss-ai]").forEach((button) => {
    button.addEventListener("click", () =>
      patchItem(Number(button.dataset.dismissAi), {
        disposition: "skip",
        proposed_fields: { title: null, goal: null },
      }).catch((err) => setMsg(err.message, { error: true }))
    );
  });
  host.querySelectorAll("[data-override]").forEach((button) => {
    button.addEventListener("click", () => {
      const row = button.closest("[data-plan-issue]");
      const reason = row?.querySelector('[data-field="override"]')?.value?.trim();
      if (!reason) {
        setMsg("Add a short override reason first.");
        return;
      }
      patchItem(Number(button.dataset.override), {
        protection_override: { reason },
        disposition: "migrate",
      }).catch((err) => setMsg(err.message, { error: true }));
    });
  });
  host.querySelectorAll("[data-plan-issue]").forEach((row) => {
    const number = Number(row.dataset.planIssue);
    row.querySelectorAll("select[data-field], input[data-field], textarea[data-field]").forEach((field) => {
      if (field.dataset.field === "override") return;
      field.addEventListener("change", () => {
        const patch = {};
        if (field.dataset.field === "disposition") patch.disposition = field.value;
        if (field.dataset.field === "destination") {
          patch.destination = parseDestinationValue(field.value);
        }
        if (field.dataset.field === "title" || field.dataset.field === "goal") {
          patch.proposed_fields = {
            title: row.querySelector('[data-field="title"]')?.value || null,
            goal: row.querySelector('[data-field="goal"]')?.value || null,
          };
        }
        patchItem(number, patch).catch((err) => setMsg(err.message, { error: true }));
      });
    });
  });
}

async function patchItem(issueNumber, edit) {
  if (!session.plan) return;
  const requestProject = projectSlug();
  const requestPlanId = session.plan.plan_id;
  const requestVersion = session.plan.version;
  const generation = ++mutationGeneration;
  invalidateConfirmationUi();
  const updated = await api(`/backlog/plans/${encodeURIComponent(requestPlanId)}`, {
    method: "PATCH",
    body: JSON.stringify({
      expected_version: requestVersion,
      items: [{ issue_number: issueNumber, ...edit }],
    }),
  });
  if (generation !== mutationGeneration) return;
  if (
    projectSlug() !== requestProject ||
    session.plan?.plan_id !== requestPlanId ||
    (session.plan && session.plan.plan_id !== updated?.plan_id)
  ) {
    return;
  }
  if (updated?.project_slug && updated.project_slug !== requestProject) return;
  if (updated?.plan_id && updated.plan_id !== requestPlanId) return;
  session.plan = updated;
  invalidateConfirmationUi();
  paintPlan();
  paintOverview();
  setMsg("Plan updated.");
}

function paintConfirm() {
  const host = $("backlog-confirm-body");
  if (!host) return;
  const snap = activeConfirmation("local");
  host.innerHTML = snap
    ? renderPreviewSummary(previewFromConfirmation(snap), "local")
    : renderEmptyState("no_items");
}

function paintProgress() {
  const host = $("backlog-progress-body");
  if (!host) return;
  host.innerHTML = renderOperationProgress(session.operation);
}

function paintHistory() {
  const host = $("backlog-history-body");
  if (!host) return;
  const entries = readHistory().filter((row) => !projectSlug() || row.project_slug === projectSlug());
  host.innerHTML = renderHistory(entries);
  host.querySelectorAll("[data-history-op]").forEach((button) => {
    button.addEventListener("click", () =>
      openOperation(button.dataset.historyOp).catch((err) => setMsg(err.message, { error: true }))
    );
  });
}

function paintRecovery() {
  const host = $("backlog-recovery-body");
  if (!host) return;
  if (!session.operation) {
    host.innerHTML = renderEmptyState("no_history");
    return;
  }
  host.innerHTML = `${renderOperationProgress(session.operation)}
    <div class="actions backlog-recovery-actions">
      <button type="button" class="ghost" id="btn-backlog-resume">Resume</button>
      <button type="button" class="ghost" id="btn-backlog-retry">Retry selected issue</button>
      <button type="button" class="ghost" id="btn-backlog-detach">Detach preview</button>
      <button type="button" class="ghost" id="btn-backlog-reopen">Reopen preview</button>
    </div>`;
  $("btn-backlog-resume")?.addEventListener("click", () =>
    resumeOperation().catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-retry")?.addEventListener("click", () =>
    retryIssue().catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-detach")?.addEventListener("click", () =>
    detachIssue(true).catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-reopen")?.addEventListener("click", () =>
    reopenIssue(true).catch((err) => setMsg(err.message, { error: true }))
  );
}

function paintClosure() {
  const host = $("backlog-closure-body");
  if (!host) return;
  const snap = activeConfirmation("remote");
  if (!snap) {
    host.innerHTML = `<p class="hint">After local results are verified, preview eligible forge changes here. Nothing closes until you confirm counts.</p>`;
    return;
  }
  host.innerHTML = renderPreviewSummary(previewFromConfirmation(snap), "remote");
}

function setStep(step, { focus = false } = {}) {
  session.step = WIZARD_STEPS.some((row) => row.id === step) ? step : "overview";
  paintShell();
  if (session.step === "overview") paintOverview();
  if (session.step === "scan") paintScan();
  if (session.step === "suggestions") paintCompare();
  if (session.step === "plan") paintPlan();
  if (session.step === "confirm") paintConfirm();
  if (session.step === "progress") paintProgress();
  if (session.step === "closure") paintClosure();
  if (session.step === "history") paintHistory();
  if (session.step === "recovery") paintRecovery();
  syncActionAvailability();
  if (focus) {
    queueMicrotask(() => focusActiveStep());
  }
}

async function askOperatorKey(title, body) {
  const result = await confirmDialog({
    title,
    body,
    extraHtml: `<label class="stack">Operator confirmation key
      <input id="backlog-operator-key" type="password" autocomplete="off" required minlength="32" />
    </label>
    <p class="hint">Interactive session plus the Hub operator key. Not the agent token.</p>`,
  });
  if (!result.ok) return null;
  const key = String(result.data["backlog-operator-key"] || "").trim();
  if (key.length < 32) {
    setMsg("Operator key looks too short.", { error: true });
    return null;
  }
  return key;
}

export async function openBacklog({ projectSlug: slug, scanId } = {}) {
  const nextSlug = slug || session.projectSlug || state.projectFilter || null;
  if (session.projectSlug && nextSlug && session.projectSlug !== nextSlug) {
    projectEpoch += 1;
    clearTimeout(session.pollTimer);
    bumpMutationGeneration();
    clearConfirmation();
    Object.assign(session, {
      scanId: null,
      scan: null,
      items: [],
      plan: null,
      operationId: null,
      operation: null,
      selectedIssue: null,
      phase: "local",
      step: "overview",
    });
  }
  session.projectSlug = nextSlug;
  const ctx = projectContext();
  const generation = ++openGeneration;
  const current = () => generation === openGeneration && contextCurrent(ctx);
  showScreen("backlog");
  await Promise.all([detectAvailable(), loadBacklogProjects()]);
  if (!current()) return;
  if (scanId) {
    const scan = await api(`/backlog/scans/${encodeURIComponent(scanId)}`);
    if (!current()) return;
    if (scan.project_slug !== projectSlug()) throw new Error("This scan belongs to another project.");
    const items = await loadScanItems(scanId);
    if (!current()) return;
    clearTimeout(session.pollTimer);
    clearConfirmation();
    Object.assign(session, {
      scanId, scan, items, plan: null, operationId: null, operation: null,
      selectedIssue: null, phase: "local", step: "suggestions",
    });
  }
  paintShell();
  setStep(session.scan ? session.step : "overview");
}

export async function startBacklogScan() {
  const slug = projectSlug();
  if (!slug) {
    setMsg("Choose a project first.");
    return;
  }
  if (!projectConnected(slug)) {
    setMsg("This project has no Issue sync connection. Add one in Settings → Issue sync.");
    return;
  }
  const ctx = projectContext();
  if (!(await detectAvailable())) {
    setMsg("Backlog tools are off on this Hub.");
    setStep("overview");
    return;
  }
  const receipt = await api("/backlog/scans", {
    method: "POST",
    body: JSON.stringify({ project_slug: slug }),
  });
  if (!contextCurrent(ctx)) return;
  setMsg("Scanning repository…");
  await waitJob(receipt.job_id);
  if (!contextCurrent(ctx)) return;
  const scan = await api(`/backlog/scans/${encodeURIComponent(receipt.scan_id)}`);
  const items = await loadScanItems(receipt.scan_id);
  if (!contextCurrent(ctx) || scan.project_slug !== slug) return;
  session.scanId = receipt.scan_id;
  session.scan = scan;
  session.items = items;
  session.plan = null;
  clearConfirmation();
  session.operation = null;
  setStep("scan");
  setMsg(
    session.scan.status === "completed"
      ? `Scan ready · ${session.scan.issue_count} issues`
      : `Scan finished with status ${session.scan.status}`
  );
}

export async function createBacklogPlan() {
  if (!session.scanId) {
    setMsg("Scan first.");
    return;
  }
  const ctx = projectContext();
  const plan = await api("/backlog/plans", {
    method: "POST",
    body: JSON.stringify({ scan_id: session.scanId }),
  });
  if (!contextCurrent(ctx, { sameScan: true })) return;
  session.plan = plan;
  clearConfirmation();
  setStep("plan");
  setMsg("Draft plan created from deterministic results.");
}

export async function requestAiSuggestions() {
  if (!session.scanId) {
    setMsg("Scan first.");
    showAiStatus("Scan first, then analyse.", { variant: "error" });
    return;
  }
  clearAiStatus();
  const ctx = projectContext();
  try {
    const receipt = await api(`/backlog/scans/${encodeURIComponent(session.scanId)}/ai-suggestions`, {
      method: "POST",
      body: "{}",
    });
    const pending = aiJobFeedback("running");
    setMsg(pending.message);
    showAiStatus(pending.message, { variant: pending.variant });
    const job = await waitJob(receipt.job_id);
    if (!contextCurrent(ctx, { sameScan: true })) {
      clearAiStatus();
      return;
    }
    const feedback = aiJobFeedback(job?.status);
    if (job?.status !== "done") {
      showAiStatus(feedback.message, { variant: feedback.variant });
      setMsg(feedback.message, { error: true });
      return;
    }
    const items = await loadScanItems(ctx.scanId);
    const plan = session.plan
      ? await api(`/backlog/plans/${encodeURIComponent(session.plan.plan_id)}`)
      : null;
    if (!contextCurrent(ctx, { sameScan: true })) {
      clearAiStatus();
      return;
    }
    session.items = items;
    if (plan) {
      session.plan = plan;
      clearConfirmation();
    }
    paintScan();
    paintPlan();
    paintCompare();
    showAiStatus(feedback.message, { variant: feedback.variant });
    setMsg(feedback.message);
  } catch (err) {
    if (!contextCurrent(ctx, { sameScan: true })) return;
    const message =
      err.status === 403
        ? "AI suggestions are not enabled for this Hub or project."
        : err.message || "AI suggestions unavailable. Deterministic flow still works.";
    showAiStatus(message, { variant: "error" });
    setMsg(message, { error: true });
  }
}

export async function previewPhase(phase = "local") {
  if (!session.plan) {
    setMsg("Create a plan first.");
    return;
  }
  const context = confirmationContext(phase);
  // Invalidate immediately when a replacement preview starts (not only when it finishes).
  invalidateConfirmationUi();
  const generation = previewGeneration;
  const body = { phase };
  if (phase === "remote") {
    body.issue_numbers = session.plan.items
      .filter((item) => item.disposition === "migrate" || item.disposition === "consolidate")
      .map((item) => item.issue_number)
      .slice(0, 25);
  }
  const issueNumbers = body.issue_numbers ??
    session.plan.items.filter((item) => item.disposition !== "skip").map((item) => item.issue_number);
  try {
    const preview = await api(`/backlog/plans/${encodeURIComponent(context.planId)}/preview`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (generation !== previewGeneration) return;
    const snapshot = createConfirmationSnapshot({ ...context, issueNumbers, preview });
    if (!snapshot) {
      invalidateConfirmationUi();
      setMsg("The Hub returned an invalid confirmation preview. Preview again before approving.", {
        error: true,
      });
      return;
    }
    if (!confirmationMatchesContext(snapshot, confirmationContext(phase))) return;
    session.confirmation = snapshot;
    session.phase = phase;
    setStep(phase === "remote" ? "closure" : "confirm");
    syncActionAvailability();
  } catch (err) {
    if (generation !== previewGeneration) return;
    // A failed preview must never leave a previous confirmation eligible.
    session.phase = phase;
    invalidateConfirmationUi();
    if (err.status === 401) {
      setMsg(err.message || "Your session ended. Sign in to continue.", { error: true });
      return;
    }
    setMsg(err.message || "Preview failed.", { error: true });
    setStep(phase === "remote" ? "closure" : "confirm");
  }
}

export async function submitAndApprove(phase = "local") {
  if (approvalInFlight) return;
  const snap = activeConfirmation(phase);
  if (!snap) {
    setMsg("Preview this step again before approving.");
    syncActionAvailability();
    return;
  }
  approvalInFlight = true;
  syncActionAvailability();
  try {
    const key = await askOperatorKey(
      phase === "remote" ? "Approve forge changes?" : "Approve local import?",
      phase === "remote"
        ? "This sends labels, comments, and closes for the listed issues. Hub data stays as already imported."
        : "This writes Hub threads and source links only. No forge issue is closed in this step."
    );
    if (!key) return;
    if (!activeConfirmation(phase) || activeConfirmation(phase) !== snap) {
      setMsg("Confirmation expired. Preview again before approving.", { error: true });
      return;
    }
    const manifest = snap.manifest;
    const body = { phase: manifest.phase };
    if (phase === "remote") {
      body.issue_numbers = manifest.items.map((row) => row.number);
    }
    const submitted = await api(`/backlog/plans/${encodeURIComponent(manifest.plan_id)}/submit`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (activeConfirmation(phase) !== snap) {
      setMsg("Confirmation expired during submit. Preview again.", { error: true });
      return;
    }
    const action = submitted?.action;
    // Submit may return a shared pending action. Leave it pending if this review cannot approve it.
    if (submitted?.pending !== true || !submittedActionMatchesSnapshot(action, snap)) {
      invalidateConfirmationUi();
      setMsg("The submitted plan differs from this confirmation. Preview and confirm it again.", {
        error: true,
      });
      return;
    }
    const approveBody =
      phase === "remote"
        ? {
            confirm_remote_changes: true,
            approval_hash: snap.approvalHash,
            expected_close_count: manifest.expected_close_count,
            expected_comment_count: manifest.expected_comment_count,
            expected_reopen_count: manifest.expected_reopen_count,
          }
        : {
            confirm_backlog_plan: true,
            approval_hash: snap.approvalHash,
          };
    const approved = await api(`/pending-actions/${encodeURIComponent(action.id)}/approve`, {
      method: "POST",
      headers: { "X-Hub-Backlog-Approval": key },
      body: JSON.stringify(approveBody),
    });
    clearConfirmation();
    session.operationId = approved.operation_id;
    if (approved.job_id) {
      await waitJob(approved.job_id).catch(() => null);
    }
    await openOperation(approved.operation_id);
    rememberHistory({
      operation_id: approved.operation_id,
      project_slug: projectSlug(),
      label: `${phase} · ${projectSlug() || "project"}`,
      status: session.operation?.status || "queued",
      when: new Date().toISOString(),
    });
    setStep("progress");
    setMsg("Backend accepted the approval. Showing verified operation state.");
  } catch (err) {
    if (activeConfirmation(phase) === snap) invalidateConfirmationUi();
    setMsg(err.message || "Approval failed.", { error: true });
  } finally {
    approvalInFlight = false;
    syncActionAvailability();
  }
}

async function openOperation(operationId) {
  session.operationId = operationId;
  session.operation = await api(`/backlog/operations/${encodeURIComponent(operationId)}`);
  if (session.plan?.plan_id) {
    session.plan = await api(`/backlog/plans/${encodeURIComponent(session.plan.plan_id)}`);
  }
  paintProgress();
  paintRecovery();
  paintHistory();
}

async function resumeOperation() {
  if (!session.operationId) return;
  const key = await askOperatorKey("Resume interrupted operation?", "Continues from the first unfinished step.");
  if (!key) return;
  const receipt = await api(`/backlog/operations/${encodeURIComponent(session.operationId)}/resume`, {
    method: "POST",
    headers: { "X-Hub-Backlog-Approval": key },
    body: "{}",
  });
  if (receipt.job_id) await waitJob(receipt.job_id).catch(() => null);
  await openOperation(session.operationId);
  setMsg("Resume requested. Status comes from the operation record.");
}

async function retryIssue() {
  if (!session.plan || !session.selectedIssue) {
    setMsg("Select an issue from the scan list first.");
    return;
  }
  const key = await askOperatorKey("Retry this issue?", `Retries unfinished steps for #${session.selectedIssue}.`);
  if (!key) return;
  const query = session.operationId
    ? `?operation_id=${encodeURIComponent(session.operationId)}`
    : "";
  const receipt = await api(
    `/backlog/plans/${encodeURIComponent(session.plan.plan_id)}/items/${session.selectedIssue}/retry${query}`,
    {
      method: "POST",
      headers: { "X-Hub-Backlog-Approval": key },
      body: "{}",
    }
  );
  if (receipt.job_id) await waitJob(receipt.job_id).catch(() => null);
  await openOperation(receipt.operation_id || session.operationId);
}

async function detachIssue(previewOnly) {
  if (!session.plan || !session.selectedIssue) {
    setMsg("Select an issue first.");
    return;
  }
  const path = `/backlog/plans/${encodeURIComponent(session.plan.plan_id)}/items/${session.selectedIssue}/detach`;
  if (previewOnly) {
    const preview = await api(`${path}?preview_only=true`, { method: "POST", body: "{}" });
    setMsg(`Detach preview: ${preview.items?.[0]?.preview?.action || "ready"}`);
    return;
  }
  const submitted = await api(path, { method: "POST", body: "{}" });
  const key = await askOperatorKey("Approve detach?", "Removes or restores the local association only.");
  if (!key) return;
  await api(`/pending-actions/${encodeURIComponent(submitted.action.id)}/approve`, {
    method: "POST",
    headers: { "X-Hub-Backlog-Approval": key },
    body: JSON.stringify({
      confirm_backlog_plan: true,
      approval_hash: submitted.action.payload.approval_hash,
    }),
  });
  setMsg("Detach approved. Refreshing operation state.");
}

async function reopenIssue(previewOnly) {
  if (!session.plan || !session.selectedIssue) {
    setMsg("Select an issue first.");
    return;
  }
  const path = `/backlog/plans/${encodeURIComponent(session.plan.plan_id)}/items/${session.selectedIssue}/reopen`;
  if (previewOnly) {
    const preview = await api(`${path}?preview_only=true`, { method: "POST", body: "{}" });
    setMsg(`Reopen preview ready (${(preview.items?.[0]?.writes || []).join(", ") || "none"}).`);
    return;
  }
  const submitted = await api(path, { method: "POST", body: "{}" });
  const key = await askOperatorKey("Approve reopen?", "Reopens the forge issue and undoes migration markers.");
  if (!key) return;
  const manifest = submitted.action.payload.manifest;
  await api(`/pending-actions/${encodeURIComponent(submitted.action.id)}/approve`, {
    method: "POST",
    headers: { "X-Hub-Backlog-Approval": key },
    body: JSON.stringify({
      confirm_remote_changes: true,
      approval_hash: submitted.action.payload.approval_hash,
      expected_close_count: manifest.expected_close_count,
      expected_comment_count: manifest.expected_comment_count,
      expected_reopen_count: manifest.expected_reopen_count,
    }),
  });
  setMsg("Reopen approved.");
}

export async function loadThreadSources(threadId) {
  const host = $("backlog-sources-body");
  if (!host) return;
  try {
    const sources = await api(`/threads/${encodeURIComponent(threadId)}/sources`);
    host.innerHTML = renderSourcesPanel(sources);
    host.hidden = false;
  } catch (err) {
    host.innerHTML = `<p class="hint">${escapeSafe(err.message)}</p>`;
    host.hidden = false;
  }
}

function applyFiltersFromForm() {
  session.filters = {
    workstream: $("backlog-filter-workstream")?.value || "",
    disposition: $("backlog-filter-disposition")?.value || "",
    source: $("backlog-filter-source")?.value || "",
    label: $("backlog-filter-label")?.value || "",
    review: $("backlog-filter-review")?.value || "",
    query: $("backlog-filter-query")?.value || "",
  };
  paintScan();
}

async function loadBacklogHealth({ signal = availabilityRequest?.signal } = {}) {
  const rows = $("backlog-health-rows");
  if (!rows) return;
  try {
    const { items } = await api("/backlog/health", { signal });
    if (signal?.aborted) return;
    rows.replaceChildren(...items.map((item) => {
      const row = document.createElement("div");
      row.className = "setting";
      const text = document.createElement("p");
      text.className = "hint";
      text.textContent = `${item.project_slug} · ${item.summary}`;
      const actions = document.createElement("div");
      actions.className = "setting-actions";
      const review = document.createElement("button");
      review.type = "button";
      review.className = "ghost";
      review.textContent = "Review backlog";
      review.addEventListener("click", () =>
        openBacklog({ projectSlug: item.project_slug, scanId: item.scan_id })
          .catch((err) => setMsg(err.message, { error: true }))
      );
      const dismiss = document.createElement("button");
      dismiss.type = "button";
      dismiss.className = "ghost";
      dismiss.textContent = "Not now";
      dismiss.addEventListener("click", async () => {
        dismiss.disabled = true;
        try {
          await api(`/backlog/health/${encodeURIComponent(item.project_slug)}/snooze`, { method: "POST" });
          await loadBacklogHealth();
          $("btn-backlog-open")?.focus();
        } catch (error) {
          setMsg(error.message, { error: true });
          dismiss.disabled = false;
        }
      });
      actions.append(review, dismiss);
      row.append(text, actions);
      return row;
    }));
    rows.hidden = !items.length;
  } catch (_) {
    if (!signal?.aborted) rows.hidden = true;
  }
}

function policyEndpoint(slug) {
  return `/projects/${encodeURIComponent(slug)}/backlog-policy`;
}

async function loadProjectPolicy() {
  const picker = $("backlog-policy-project");
  const slug = picker.value;
  $("backlog-policy-editor").hidden = true;
  $("backlog-policy-status").textContent = "";
  if (!slug) return;
  try {
    const policy = await api(policyEndpoint(slug));
    if (picker.value !== slug) return;
    $("backlog-policy-json").value = JSON.stringify(policy, null, 2);
    $("backlog-policy-editor").hidden = false;
  } catch (error) {
    if (picker.value === slug) $("backlog-policy-status").textContent = error.message;
  }
}

async function loadPolicyProjects() {
  const picker = $("backlog-policy-project");
  const selection = picker.value || state.projectFilter;
  const projects = await api("/projects");
  picker.replaceChildren(
    new Option("Choose a project", ""),
    ...projects.filter((project) => !project.archived_at && project.forge_connection_profile_id)
      .map((project) => new Option(project.title || project.slug, project.slug)),
  );
  if (selection && [...picker.options].some((option) => option.value === selection)) {
    picker.value = selection;
  }
  await loadProjectPolicy();
}

async function saveProjectPolicy() {
  const picker = $("backlog-policy-project");
  const slug = picker.value;
  const editor = $("backlog-policy-json");
  const original = editor.value;
  const status = $("backlog-policy-status");
  let policy;
  try {
    policy = JSON.parse(original);
  } catch (_) {
    status.textContent = "Enter valid policy JSON.";
    return;
  }
  const key = await askOperatorKey("Save backlog policy?", `This changes the policy for ${slug}.`);
  if (!key || picker.value !== slug || editor.value !== original) return;
  try {
    const saved = await api(policyEndpoint(slug), {
      method: "PUT", body: JSON.stringify(policy), headers: { "X-Hub-Backlog-Approval": key },
    });
    if (picker.value === slug && editor.value === original) {
      editor.value = JSON.stringify(saved, null, 2);
      status.textContent = "Policy saved. Scan again for updated recommendations.";
    }
    await loadBacklogHealth();
  } catch (error) {
    if (picker.value === slug) status.textContent = error.message;
  }
}

export function bindBacklog() {
  const view = root();
  if (!view || view.dataset.bound === "1") return;
  view.dataset.bound = "1";

  view.addEventListener("click", (event) => {
    const stepBtn = event.target.closest("[data-backlog-step]");
    if (stepBtn && !stepBtn.disabled) {
      setStep(stepBtn.dataset.backlogStep, { focus: true });
      return;
    }
  });
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    const mq = window.matchMedia("(max-width: 720px)");
    const onViewport = () => paintToolbar();
    if (typeof mq.addEventListener === "function") mq.addEventListener("change", onViewport);
    else if (typeof mq.addListener === "function") mq.addListener(onViewport);
  }

  $("btn-backlog-scan")?.addEventListener("click", () =>
    startBacklogScan().catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-plan")?.addEventListener("click", () =>
    createBacklogPlan().catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-ai")?.addEventListener("click", () =>
    requestAiSuggestions().catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-preview-local")?.addEventListener("click", () =>
    previewPhase("local").catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-approve-local")?.addEventListener("click", () =>
    submitAndApprove("local").catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-preview-remote")?.addEventListener("click", () =>
    previewPhase("remote").catch((err) => setMsg(err.message, { error: true }))
  );
  $("btn-backlog-approve-remote")?.addEventListener("click", () =>
    submitAndApprove("remote").catch((err) => setMsg(err.message, { error: true }))
  );
  $("tab-forge")?.addEventListener("click", loadBacklogHealth);
  $("backlog-policy")?.addEventListener("toggle", (event) => {
    if (event.currentTarget.open) loadPolicyProjects().catch((error) => {
      $("backlog-policy-status").textContent = error.message;
    });
  });
  $("backlog-policy-project")?.addEventListener("change", loadProjectPolicy);
  $("btn-save-backlog-policy")?.addEventListener("click", saveProjectPolicy);
  $("backlog-project")?.addEventListener("change", (event) => {
    const slug = event.currentTarget.value;
    if (!slug || slug === session.projectSlug) {
      paintProjectPicker();
      return;
    }
    openBacklog({ projectSlug: slug }).catch((err) => setMsg(err.message, { error: true }));
  });
  $("btn-backlog-open")?.addEventListener("click", () =>
    openBacklog({ projectSlug: state.projectFilter }).catch((err) => setMsg(err.message, { error: true }))
  );
  ["backlog-filter-workstream", "backlog-filter-disposition", "backlog-filter-source", "backlog-filter-label", "backlog-filter-review", "backlog-filter-query"].forEach(
    (id) => $(id)?.addEventListener("input", applyFiltersFromForm)
  );
  $("btn-backlog-select-safe")?.addEventListener("click", () => {
    if (!session.plan) return;
    const selected = new Set(defaultBulkSelection(session.plan.items));
    setMsg(
      selected.size
        ? `Safe bulk hint: ${selected.size} non-destructive item${selected.size === 1 ? "" : "s"} (mirror/reference). Protected and destructive actions stay unselected.`
        : "No safe bulk items. Protected and destructive actions stay unselected."
    );
  });
}

export function backlogAvailable() {
  return session.available;
}

function syncMobileNavBacklogClass(available) {
  document.querySelectorAll(".mobile-nav").forEach((nav) => {
    nav.classList.toggle("mobile-nav--with-backlog", Boolean(available));
  });
}

export function resetBacklogAvailability() {
  availabilityRequest?.abort();
  session.available = false;
  approvalInFlight = false;
  clearConfirmation();
  document.querySelectorAll("[data-backlog-enabled]").forEach((el) => { el.hidden = true; });
  syncMobileNavBacklogClass(false);
  const rows = $("backlog-health-rows");
  if (rows) {
    rows.replaceChildren();
    rows.hidden = true;
  }
  syncActionAvailability();
}

export async function refreshBacklogAvailability() {
  resetBacklogAvailability();
  availabilityRequest = new AbortController();
  const { signal } = availabilityRequest;
  const available = await detectAvailable(signal);
  if (signal.aborted) return false;
  document.querySelectorAll("[data-backlog-enabled]").forEach((el) => {
    el.hidden = !available;
  });
  syncMobileNavBacklogClass(available);
  if (available) await loadBacklogHealth({ signal });
  return available && !signal.aborted;
}
