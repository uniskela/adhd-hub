/**
 * Smoke: confirmation snapshot binding, AI job terminal states, PWA .mjs network-first.
 * Run: node tests/js/backlog_safety_smoke.mjs
 */
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  aiJobFeedback,
  confirmationMatchesContext,
  createConfirmationSnapshot,
  isTerminalJobStatus,
  previewFromConfirmation,
} from "../../src/adhd_hub/ui/js/backlog-core.mjs";

const root = join(dirname(fileURLToPath(import.meta.url)), "../..");
const sw = readFileSync(join(root, "src/adhd_hub/ui/sw.js"), "utf8");
const backlogJs = readFileSync(join(root, "src/adhd_hub/ui/js/backlog.js"), "utf8");
const css = readFileSync(join(root, "src/adhd_hub/ui/app.css"), "utf8");

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const preview = {
  approval_hash: "hash-local-1",
  expected_close_count: 0,
  expected_comment_count: 0,
  expected_reopen_count: 0,
  items: [
    { number: 1, create: true, disposition: "migrate" },
    { number: 2, create: false, disposition: "mirror" },
  ],
};

const snap = createConfirmationSnapshot({
  projectSlug: "demo",
  planId: "plan-1",
  planVersion: 3,
  phase: "local",
  preview,
});
assert(snap?.approvalHash === "hash-local-1", "snapshot keeps reviewed hash");
assert(snap.summary.creates === 1 && snap.summary.updates === 1, "snapshot summary");
assert(
  confirmationMatchesContext(snap, {
    projectSlug: "demo",
    planId: "plan-1",
    planVersion: 3,
    phase: "local",
  }),
  "matching context accepts snapshot"
);
assert(
  !confirmationMatchesContext(snap, {
    projectSlug: "other",
    planId: "plan-1",
    planVersion: 3,
    phase: "local",
  }),
  "project switch invalidates snapshot"
);
assert(
  !confirmationMatchesContext(snap, {
    projectSlug: "demo",
    planId: "plan-1",
    planVersion: 4,
    phase: "local",
  }),
  "plan edit invalidates snapshot"
);
assert(
  !confirmationMatchesContext(snap, {
    projectSlug: "demo",
    planId: "plan-1",
    planVersion: 3,
    phase: "remote",
  }),
  "phase change invalidates snapshot"
);

const restored = previewFromConfirmation(snap);
assert(restored.approval_hash === "hash-local-1", "restore reviewed preview");
assert(restored.items.length === 2, "restore items");
assert(createConfirmationSnapshot({ projectSlug: "demo", planId: "plan-1", planVersion: 1, phase: "local", preview: {} }) === null, "missing hash refused");

assert(isTerminalJobStatus("done") && isTerminalJobStatus("failed") && isTerminalJobStatus("cancelled"), "terminal statuses");
assert(!isTerminalJobStatus("running"), "running is not terminal");
assert(aiJobFeedback("failed").variant === "error", "failed AI is error");
assert(!/refreshed/i.test(aiJobFeedback("failed").message), "failed AI avoids success copy");
assert(aiJobFeedback("cancelled").variant === "error", "cancelled AI is error");
assert(aiJobFeedback("done").variant === "success", "done AI is success");
assert(aiJobFeedback("running").variant === "pending", "pending AI state");

const cache = sw.match(/CACHE = "adhd-hub-shell-v(\d+)"/);
assert(cache && Number(cache[1]) >= 61, "shell cache bumped for compatible upgrade");
assert(sw.includes('endsWith(".mjs")'), "SW network-first includes modules");
assert(sw.includes('endsWith(".js")'), "SW network-first keeps scripts");
assert(sw.includes('endsWith(".css")'), "SW network-first keeps styles");

assert(backlogJs.includes("createConfirmationSnapshot"), "controller binds confirmation snapshots");
assert(backlogJs.includes("approvalInFlight"), "duplicate submission guard present");
assert(backlogJs.includes("previewGeneration"), "out-of-order preview generation guard");
assert(backlogJs.includes("focusActiveStep"), "keyboard focus helper after step nav");
assert(backlogJs.includes('aiJobFeedback(job?.status)'), "AI uses terminal job status");
assert(backlogJs.includes("clearConfirmation()"), "confirmation cleared on invalidating events");
assert(backlogJs.includes("resetBacklogAvailability"), "session reset path retained");

assert(css.includes(".backlog-step-actions > button"), "step action sizing present");
assert(css.includes("flex: 0 1 auto"), "desktop confirm buttons are not forced full-bleed");
assert(css.includes(".backlog-ai-status.is-pending"), "pending AI status style");
assert(css.includes(".backlog-ai-status.is-success"), "success AI status style");
assert(css.includes(".backlog-stepper-compact"), "compact mobile stepper retained");
assert(css.includes("mobile-nav--with-backlog"), "five-item mobile nav retained");

console.log("backlog_safety_smoke: ok");
