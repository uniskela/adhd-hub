/**
 * Smoke: Forge Backlog Manager UI helpers, calm copy, and shell contracts.
 * Run: node tests/js/backlog_ui_smoke.mjs
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  RECOVERY_LABELS,
  WIZARD_STEPS,
  approvalPayload,
  aiUncertaintyLabel,
  calmCopy,
  defaultBulkSelection,
  filterItems,
  groupByCluster,
  operationRecoveryState,
  overviewCounts,
  parseDestinationValue,
  recoveryLabel,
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
} from "../../src/adhd_hub/ui/js/backlog-core.mjs";

const root = join(dirname(fileURLToPath(import.meta.url)), "../..");
const css = readFileSync(join(root, "src/adhd_hub/ui/app.css"), "utf8");
const html = readFileSync(join(root, "src/adhd_hub/ui/index.html"), "utf8");
const backlogJs = readFileSync(join(root, "src/adhd_hub/ui/js/backlog.js"), "utf8");
const bootJs = readFileSync(join(root, "src/adhd_hub/ui/js/boot.js"), "utf8");
const authJs = readFileSync(join(root, "src/adhd_hub/ui/js/auth.js"), "utf8");
const screensJs = readFileSync(join(root, "src/adhd_hub/ui/js/screens.js"), "utf8");
const sw = readFileSync(join(root, "src/adhd_hub/ui/sw.js"), "utf8");
const initPy = readFileSync(join(root, "src/adhd_hub/ui/__init__.py"), "utf8");

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const alarm = /\b(overdue|urgent|alarm|you failed|critical|asap|gamif)\b/i;

function calm(htmlText, label) {
  assert(!alarm.test(htmlText), `${label} uses alarming copy: ${htmlText.match(alarm)?.[0]}`);
}

const issue = {
  identity: { number: 12 },
  title: "Ship backlog UI",
  canonical_url: "https://example.test/issues/12",
  labels: ["ui", "forge"],
  author_role: "trusted",
  protection_flags: [],
  structured: { goal: "Ship UI", focus: "Wizard", resume_step: "Open PR" },
  linked_thread_id: null,
};
const protectedIssue = {
  ...issue,
  identity: { number: 13 },
  title: "Protected source",
  protection_flags: ["has_open_pr"],
};
const scanItems = [
  {
    issue,
    deterministic: {
      disposition: "migrate",
      relationship: "same_outcome",
      cluster_key: 12,
      workstream_key: "1",
      destination: { kind: "new_thread" },
    },
    ai: {
      suggestion: {
        disposition: "consolidate",
        uncertainty: "medium",
        reasoning_summary: "Looks related to an open step",
        evidence: ["shared goal tokens"],
      },
    },
  },
  {
    issue: protectedIssue,
    deterministic: {
      disposition: "migrate",
      relationship: "related",
      cluster_key: 12,
      workstream_key: "1",
    },
  },
  {
    issue: {
      ...issue,
      identity: { number: 14 },
      title: "Mirror notes",
      linked_thread_id: "thread-a",
      author_role: "external",
    },
    deterministic: { disposition: "mirror", cluster_key: 14, workstream_key: "2" },
  },
];

const counts = overviewCounts({ issue_count: 3, truncated: false }, scanItems, [
  { disposition: "migrate", protection_flags: ["has_open_pr"], protection_override: null },
]);
assert(counts.scanned === 3, "overview scanned count");
assert(counts.candidates === 3, "migration candidates include migrate/mirror");
assert(counts.duplicates === 1, "possible duplicates from relationship");
assert(counts.protected === 1, "protected count");
assert(counts.retained === 1, "already linked count");
assert(counts.review === 1, "needs review from locked plan item");

const filtered = filterItems(scanItems, { disposition: "migrate", review: "protected" });
assert(filtered.length === 1 && filtered[0].issue.identity.number === 13, "filters compose");

const groups = groupByCluster(scanItems);
assert(groups.length === 2, "cluster groups");
const clusterHtml = renderClusterGroups(groups);
calm(clusterHtml, "cluster groups");
assert(clusterHtml.includes("Suggested…"), "AI chip uses soft wording");
assert(clusterHtml.includes("#12"), "issue numbers render");

const protectedHtml = renderProtectedSection(scanItems);
assert(protectedHtml.includes("Protected issues (1)"), "protected disclosure");

const overviewHtml = renderOverviewCards(counts);
calm(overviewHtml, "overview cards");
assert(overviewHtml.includes("Migration candidates"), "overview labels");

assert(renderEmptyState("disabled").includes("Backlog tools are off"), "disabled empty state");
assert(renderEmptyState("no_scan").includes("No scan yet"), "empty scan state");

const plan = {
  items: [
    {
      issue_number: 12,
      disposition: "migrate",
      disposition_source: "deterministic",
      destination: { kind: "new_thread" },
      proposed_fields: { title: "Ship backlog UI", goal: "Ship UI" },
      protection_flags: [],
      ai: scanItems[0].ai,
    },
    {
      issue_number: 13,
      disposition: "migrate",
      disposition_source: "deterministic",
      destination: { kind: "existing_thread", thread_id: "thread-a" },
      proposed_fields: { title: "Protected", goal: "" },
      protection_flags: ["has_open_pr"],
    },
    {
      issue_number: 14,
      disposition: "mirror",
      disposition_source: "deterministic",
      destination: { kind: "existing_thread", thread_id: "thread-a" },
      proposed_fields: { title: "Mirror notes", goal: "" },
      protection_flags: [],
    },
  ],
};
const planHtml = renderPlanEditor(plan, {
  threads: [{ id: "thread-a", summary: "Existing step", status: "open" }],
});
calm(planHtml, "plan editor");
assert(planHtml.includes('data-plan-issue="13"'), "protected row present");
assert(planHtml.includes("Unlock with reason"), "override path for protected");
assert(planHtml.includes("Dismiss suggestion"), "AI dismissible");
assert(planHtml.includes("Advisory only"), "AI not presented as fact");
assert(planHtml.includes('disabled'), "locked fields stay disabled");

const bulk = defaultBulkSelection(plan.items);
assert(JSON.stringify(bulk) === JSON.stringify([14]), "bulk hint never selects protected/destructive");

const compareHtml = renderComparison(issue, {
  summary: "Existing step",
  goal: "Keep calm",
  focus: "Edit plan",
  resume_step: "Confirm import",
});
calm(compareHtml, "comparison");
assert(compareHtml.includes("Source issue"), "comparison source");
assert(compareHtml.includes("Destination"), "comparison destination");

const previewLocal = renderPreviewSummary(
  {
    approval_hash: "abc",
    items: [
      { number: 12, create: true, disposition: "migrate" },
      { number: 14, create: false, disposition: "mirror" },
    ],
  },
  "local"
);
assert(previewLocal.includes("No forge writes"), "local preview consequences");
assert(previewLocal.includes("abc"), "approval hash shown");
assert(previewLocal.includes("backlog-preview-list"), "preview list present");
assert(!previewLocal.includes("<details"), "small preview stays expanded");

const previewRemote = renderPreviewSummary(
  {
    approval_hash: "def",
    expected_close_count: 1,
    expected_comment_count: 1,
    items: [{ number: 12, writes: ["label", "comment", "close"] }],
  },
  "remote"
);
assert(previewRemote.includes("Confirm 1 close"), "remote preview counts");

const largePreview = renderPreviewSummary(
  {
    approval_hash: "big",
    items: Array.from({ length: 8 }, (_, i) => ({
      number: i + 1,
      create: true,
      disposition: "migrate",
    })),
  },
  "local"
);
assert(largePreview.includes("<details"), "large confirmation collapses");
assert(largePreview.includes("8 issues in this confirmation"), "collapse summary count");

const importedOp = {
  status: "completed",
  phase: "local",
  steps: [
    { issue_number: 12, step: "persist", status: "succeeded" },
    { issue_number: 12, step: "verify", status: "succeeded" },
  ],
};
assert(operationRecoveryState(importedOp) === "imported", "imported recovery");
assert(recoveryLabel("imported") === "Imported successfully", "imported label");

const remoteFail = {
  status: "completed",
  phase: "remote",
  steps: [{ issue_number: 12, step: "close", status: "failed_retryable", last_error_code: "rate_limited" }],
};
assert(operationRecoveryState(remoteFail) === "remote_failed", "remote failure recovery");

const conflictOp = {
  status: "completed",
  phase: "reopen",
  steps: [
    {
      issue_number: 12,
      step: "reopen",
      status: "needs_review",
      last_error_code: "recovery_conflict",
    },
  ],
};
assert(operationRecoveryState(conflictOp) === "conflict", "recovery conflict");

const progressHtml = renderOperationProgress(remoteFail);
calm(progressHtml, "progress");
assert(progressHtml.includes(RECOVERY_LABELS.remote_failed), "progress uses recovery wording");
assert(!progressHtml.toLowerCase().includes("success!"), "no optimistic success copy");

const historyHtml = renderHistory([
  { operation_id: "op1", label: "local · demo", status: "completed", when: "2026-11-29" },
]);
assert(historyHtml.includes("data-history-op"), "history reopen hooks");

const sourcesHtml = renderSourcesPanel({
  primary: { owner: "uniskela", repo: "adhd-hub", number: 12 },
  links: [
    {
      role: "retained",
      issue_number: 12,
      canonical_url: "https://example.test/issues/12",
      complete: true,
    },
  ],
});
assert(sourcesHtml.includes("Primary"), "sources panel");

const nav = renderWizardNav("plan", { remoteEligible: false });
assert(nav.includes('aria-current="step"'), "wizard current step");
assert(nav.includes("backlog-stepper-compact"), "compact mobile step indicator");
assert(nav.includes('data-backlog-step-nav="prev"'), "previous step control");
assert(nav.includes('data-backlog-step-nav="next"'), "next step control");
assert(nav.includes("All steps"), "accessible all-steps menu");
assert(nav.includes("Edit plan"), "current step label");
assert(!nav.includes("Eligible closure"), "closure hidden until eligible");
assert(renderWizardNav("closure", { remoteEligible: true }).includes("Eligible closure"), "closure when eligible");

assert(WIZARD_STEPS.map((s) => s.id).includes("recovery"), "recovery step registered");
assert(aiUncertaintyLabel("high") === "Higher uncertainty", "uncertainty labels");
assert(calmCopy("This is urgent").includes("noted"), "calmCopy softens alarm words");

assert(parseDestinationValue("new").kind === "new_thread", "destination new");
assert(parseDestinationValue("existing:abc").thread_id === "abc", "destination existing");
assert(parseDestinationValue("cluster:9").issue_number === 9, "destination cluster");

const localApproval = approvalPayload("local", { approval_hash: "h1" }, "k".repeat(32));
assert(localApproval.body.confirm_backlog_plan === true, "local approval body");
assert(localApproval.headers["X-Hub-Backlog-Approval"].length === 32, "operator key header");
const remoteApproval = approvalPayload(
  "remote",
  {
    approval_hash: "h2",
    expected_close_count: 1,
    expected_comment_count: 2,
    expected_reopen_count: 0,
  },
  "k".repeat(32)
);
assert(remoteApproval.body.confirm_remote_changes === true, "remote approval body");
assert(remoteApproval.body.expected_close_count === 1, "remote counts from preview");
assert(approvalPayload("local", {}, "key") === null, "missing hash refused");

// Shell / asset contracts
assert(html.includes('id="backlog-view"'), "backlog view markup");
assert(html.includes('data-screen="backlog"'), "nav entry");
assert(html.includes('id="btn-backlog-ai"'), "AI action");
assert(html.includes("Analyse with AI"), "AI button copy");
assert(html.includes('id="backlog-ai-status"'), "inline AI status region");
assert(html.includes('id="btn-backlog-approve-local"'), "local approve");
assert(html.includes('id="btn-backlog-approve-remote"'), "remote approve");
assert(html.includes('id="btn-backlog-approve-local" disabled'), "approve local starts disabled");
assert(html.includes('id="btn-backlog-approve-remote" disabled'), "approve remote starts disabled");
assert(html.includes("backlog-toolbar-more"), "secondary actions disclosure");
assert(html.includes('id="backlog-filter-disposition"'), "filters");
assert(html.includes('id="btn-notes-sources"'), "thread sources entry");
assert(screensJs.includes('"backlog"'), "screens know backlog");
assert(bootJs.includes("bindBacklog"), "boot binds backlog");
assert(authJs.includes("refreshBacklogAvailability()"), "availability refresh on sign-in");
assert(authJs.includes("resetBacklogAvailability()"), "availability clears on sign-out");
assert(backlogJs.includes("X-Hub-Backlog-Approval"), "operator key header used");
assert(backlogJs.includes("/pending-actions/"), "approvals go through pending actions");
assert(backlogJs.includes("confirmDialog"), "confirmation can cancel");
assert(backlogJs.includes("/forge/jobs/"), "job wait uses forge job detail");
assert(backlogJs.includes('"/ai/config"') || backlogJs.includes("'/ai/config'"), "availability from ai config");
assert(backlogJs.includes("syncActionAvailability"), "client disables actions without prerequisites");
assert(backlogJs.includes("showAiStatus"), "AI failure shown near action");
assert(backlogJs.includes("createConfirmationSnapshot"), "approval binds reviewed snapshot");
assert(backlogJs.includes("approvalInFlight"), "duplicate approval guard");
assert(backlogJs.includes("mobile-nav--with-backlog"), "mobile nav adapts when backlog enabled");
assert(css.includes("flex: 0 1 auto"), "desktop confirm sizing restored");
assert(!backlogJs.includes("confirm_backlog_plan: true,\n    approval_hash: session"), "no homemade hash");
assert(sw.includes("/ui/js/backlog-core.mjs"), "sw precaches core");
assert(sw.includes("/ui/js/backlog.js"), "sw precaches controller");
assert(initPy.includes('"backlog-core.mjs"'), "UI allowlist includes core");
assert(initPy.includes('"backlog.js"'), "UI allowlist includes controller");
assert(css.includes(".backlog-panel"), "backlog styles present");
assert(css.includes("padding: 1rem 1.1rem 1.15rem"), "panel padding present");
assert(css.includes("prefers-reduced-motion"), "reduced motion honored");
assert(css.includes(".backlog-stepper-compact"), "compact stepper styles");
assert(css.includes("mobile-nav--with-backlog"), "five-item mobile nav styles");
assert(css.includes("safe-area-inset-bottom"), "safe-area clearance retained");

console.log("backlog_ui_smoke: ok");
