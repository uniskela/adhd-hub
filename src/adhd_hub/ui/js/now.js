import { state, preferences, completing, prefersReducedMotion, $, setMsg, escapeHtml } from './state.js';
import { api } from './api.js';
import { closeModal, copyReference, copyText, formatNotesTimes, formatRelative, safeHttpUrl, syncNeedsYou, wireMenu, wireOverflowMenu } from './dom.js';
import { loadAll, loadOverview } from './load.js';
import { celebrate, dismissCelebration } from './progress.js';
import { openWork, showScreen } from './screens.js';
import { SOURCE_SYNC_LABELS, loadThreads, openSourceRefresh, rewriteScanLine, selectProject, sourceNeedsAttention, threadSourceName } from './work.js';
import { hideOverlapCue, openOverlapReview, refreshOverlapCue } from './overlap.js';
import { threadDisplayTitle } from './thread-title.mjs';
import { applyCueFill, coachingView, undoCueFill, usefulResumeText } from './return-cue.mjs';
import { applyReturnDensity } from './return-density.mjs';
import { clipUtf16 } from './text-limit.mjs';

export { threadDisplayTitle };

/** Thread id currently shown in the Notes reader (for Summarise). */
let notesThreadId = null;
/** Full thread payload for the open reader, used by overlap review. */
let readerThread = null;
/** Resolve display title for a project slug from the overview cache. */
export function projectTitleForSlug(slug) {
    if (!slug || slug === "unclassified") return "Inbox";
    const project = (state.overviewCache?.projects || []).find((item) => item.slug === slug);
    const title = project?.title;
    if (typeof title === "string" && title.trim()) return title.trim();
    return slug;
  }

/**
 * ADHD-scannable prompt for a coding agent, from thread public fields already on Now.
 * Omits empty sections; caps Next at 3 and progress snippet length.
 * Omits Progress when it is only a milestone/boilerplate wall (Resume/Next/Goal/Focus stay).
 * @param {object} thread
 * @param {{ projectTitle?: string }} [opts]
 */
export function isBoilerplateProgressSnippet(snippet) {
    const text = String(snippet || "").trim();
    if (!text) return true;
    // Hub transition_status audits — never copy into agent Progress / description.
    if (/^\[status\s*→\s*[^\]]+\]/i.test(text)) return true;
    if (/^(thread\s+upserted\s+from|checkpoint(?:ed)?\s+from|progress\s+(?:update|note)\s+from|upsert(?:ed)?\s+from)\b/i.test(text)) {
      return true;
    }
    const bits = text.split(/\s+—\s+/).map((b) => b.trim()).filter(Boolean);
    if (!bits.length) return true;
    const fieldish = bits.filter((b) =>
      /^(Title|Goal|Focus|Next|Blocked|Resume|Status)\s*→/i.test(b)
      || /^Unblocked$/i.test(b)
      || /^Started:\s/i.test(b)
      || /^(thread\s+upserted\s+from|checkpoint(?:ed)?\s+from)\b/i.test(b)
    );
    // Milestone / system checkpoint lines dominate Progress noise.
    return fieldish.length >= 1 && fieldish.length >= Math.ceil(bits.length / 2);
  }

export function buildCodingAgentPrompt(thread, opts = {}) {
    if (!thread) return "";
    const lines = [
      "Continue this ADHD Hub thread as a coding agent.",
      "",
      "Open the repo and any linked forge issue, then continue from Resume / Next. Checkpoint with Hub upsert_progress when you pause.",
      "",
      "## Project",
    ];
    const slug = thread.project_slug || "";
    const title = opts.projectTitle || (slug === "unclassified" ? "Inbox" : slug);
    if (slug) lines.push(`- slug: \`${slug}\``);
    if (title) lines.push(`- title: ${title}`);
    const threadTitle = threadDisplayTitle(thread);
    if (threadTitle) lines.push(`- thread: ${threadTitle}`);
    if (thread.id) lines.push(`- thread_id: \`${thread.id}\``);
    lines.push("");

    const issueNum = thread.forge_issue_number;
    const issueUrl = thread.forge_issue_url;
    if (issueNum != null || issueUrl) {
      lines.push("## Linked forge issue");
      if (issueNum != null) lines.push(`- number: #${issueNum}`);
      if (issueUrl) lines.push(`- url: ${issueUrl}`);
      lines.push("");
    }

    lines.push("## Continuity");
    const goal = String(thread.goal || "").trim();
    const focus = String(thread.focus || "").trim();
    const blocked = String(thread.blocked_reason || "").trim();
    const resume = String(thread.resume_step || "").trim();
    const nextSteps = (Array.isArray(thread.next_steps) ? thread.next_steps : [])
      .map((step) => String(step || "").trim())
      .filter(Boolean)
      .slice(0, 3);
    const snippet = String(thread.progress_snippet || "").trim().slice(0, 800);
    const includeProgress = snippet && !isBoilerplateProgressSnippet(snippet);

    if (goal) {
      lines.push("**Goal**", "", goal, "");
    }
    if (focus) {
      lines.push("**Focus**", "", focus, "");
    }
    if (nextSteps.length) {
      lines.push("**Next**", "");
      nextSteps.forEach((step, i) => lines.push(`${i + 1}. ${step}`));
      lines.push("");
    }
    if (blocked) {
      lines.push("**Blocked**", "", blocked, "");
    }
    if (resume) {
      lines.push("**Resume**", "", resume, "");
    }
    if (includeProgress) {
      lines.push("**Progress**", "", snippet, "");
    }
    if (!goal && !focus && !nextSteps.length && !blocked && !resume && !includeProgress) {
      lines.push("_No continuity fields yet — use the thread summary and forge issue._", "");
    }
    return lines.join("\n").replace(/\n{3,}/g, "\n\n").trim() + "\n";
  }

export async function copyCodingAgentPrompt(thread) {
    const text = buildCodingAgentPrompt(thread, {
      projectTitle: projectTitleForSlug(thread?.project_slug),
    });
    if (!text.trim()) {
      setMsg("Nothing to copy yet.");
      return;
    }
    await copyText(text, "Copied coding-agent prompt");
  }

export function rememberFocus() {
    if (state.chosenId) preferences.setItem("adhd_hub_chosen_thread", state.chosenId);
    else preferences.removeItem("adhd_hub_chosen_thread");
    preferences.setItem("adhd_hub_focus_state", state.focusState);
  }
export async function chooseThread(id) {
    const request = ++state.focusRequest;
    setMsg("Loading your choice…", { key: "choose-thread" });
    try {
      const thread = await api("/threads/" + encodeURIComponent(id));
      if (request !== state.focusRequest) return;
      if (!["open", "blocked"].includes(thread.status)) {
        setMsg("That task is already finished. Choose another when you’re ready.");
        if (state.activeScreen === "work") await loadThreads();
        return;
      }
      state.chosenId = id;
      state.chosenThread = thread;
      state.focusState = thread.paused_at ? "paused" : "ready";
      state.nowMessage = "";
      rememberFocus();
      showScreen("now");
      renderFocus();
      $("focus-title").focus();
    } catch (error) { setMsg("Could not choose this task: " + error.message); }
    finally { setMsg("", { key: "choose-thread", dismiss: true }); }
  }
export async function loadChosenThread() {
    const request = ++state.focusRequest;
    if (!state.chosenId) { state.chosenThread = null; renderFocus(); return; }
    try {
      const thread = await api("/threads/" + encodeURIComponent(state.chosenId));
      if (request !== state.focusRequest) return;
      if (!["open", "blocked"].includes(thread.status)) {
        state.chosenId = null;
        state.chosenThread = null;
        state.nowMessage = "That task is finished. You can leave it here or choose another.";
        rememberFocus();
      } else { state.chosenThread = thread; }
      renderFocus();
    } catch (error) {
      if (request !== state.focusRequest) return;
      state.chosenThread = null;
      if (error.status === 404) {
        state.chosenId = null;
        rememberFocus();
        state.nowMessage = "That task is no longer available. Choose another when you’re ready.";
      } else { state.nowMessage = "Could not load your saved task. Retry when your connection returns."; }
      renderFocus();
    }
  }
export async function suggestThread() {
    const button = $("btn-suggest");
    button.disabled = true;
    try {
      // Focus mode / drift: prefer available project context (Help me choose
      // shows with no chosen thread — use My work filter when set).
      const params = new URLSearchParams();
      const focusSlug =
        state.chosenThread?.project_slug || state.projectFilter || "";
      if (state.focusModeOn && focusSlug) {
        params.set("focus_project_slug", focusSlug);
      }
      const qs = params.toString();
      const data = await api("/next-up" + (qs ? `?${qs}` : ""));
      if (state.activeScreen !== "now") return;
      const candidate = data?.next_up;
      if (!candidate) {
        $("suggestion").textContent = "No open tasks yet. Save a thought to get started.";
        return;
      }
      const pickup = usefulResumeText(candidate);
      const hint = pickup
          ? "Where you left off"
          : candidate.energy === "low"
            ? "A low-energy option"
            : "One option to consider";
      const pickupHtml = pickup ? `<p class="suggestion-cue">${escapeHtml(pickup)}</p>` : "";
      $("suggestion").innerHTML = `<p class="hint">${escapeHtml(hint)}</p><h3>${escapeHtml(threadDisplayTitle(candidate) || "Open step")}</h3>${pickupHtml}<button type="button" class="primary" id="btn-accept-suggestion">Choose this</button>`;
      $("btn-accept-suggestion").addEventListener("click", () => chooseThread(candidate.id));
    } catch (error) { setMsg("Could not suggest a task: " + error.message); }
    finally { button.disabled = false; }
  }
/** True while the inline "leave a note" form is showing on the focus card. */
let pausing = false;
/** Unsaved suggestion copied into the pause field. */
let cueFill = null;

function mountReturnCue(thread) {
    const field = $("pause-step");
    const slot = $("pause-cue");
    if (!field || !slot) return;
    if (cueFill && normalizeCue(field.value) === normalizeCue(cueFill.previous)) cueFill = null;
    const view = coachingView(thread?.return_cue, field.value, thread?.resume_step, cueFill);
    const hintEl = $("pause-cue-hint");
    const pending = slot.querySelector(".return-cue-pending");
    const useBtn = $("btn-use-cue");
    const undoBtn = $("btn-undo-cue");
    const show = view.showHint || view.action || view.showUndo;
    slot.hidden = !show;
    if (hintEl) {
      hintEl.hidden = !view.showHint;
      hintEl.textContent = view.showHint ? view.hint : "";
    }
    if (pending) {
      pending.hidden = !view.pendingLabel;
      pending.textContent = view.pendingLabel;
    }
    if (useBtn) {
      useBtn.hidden = !view.action;
      useBtn.textContent = view.action?.label || "Use Focus";
      useBtn.onclick = view.action
        ? () => {
            const applied = applyCueFill(field.value, view.action);
            if (!applied) return;
            cueFill = applied.fill;
            field.value = applied.value;
            field.focus();
            field.setSelectionRange(field.value.length, field.value.length);
            mountReturnCue(thread);
          }
        : null;
    }
    if (undoBtn) {
      undoBtn.hidden = !view.showUndo;
      undoBtn.onclick = view.showUndo
        ? () => {
            field.value = undoCueFill(cueFill);
            cueFill = null;
            field.focus();
            mountReturnCue(thread);
          }
        : null;
    }
    if (view.showHint) field.setAttribute("aria-describedby", "pause-cue-hint");
    else field.removeAttribute("aria-describedby");
  }

function normalizeCue(value) {
    return String(value ?? "").replace(/\s+/g, " ").trim();
  }

export function openPause() {
    state.pauseTarget = state.chosenThread?.id;
    if (!state.pauseTarget) return;
    pausing = true;
    cueFill = null;
    renderFocus();
    const field = $("pause-step");
    field.focus();
    field.setSelectionRange(field.value.length, field.value.length);
  }
export function cancelPause() {
    if (!pausing) return;
    pausing = false;
    cueFill = null;
    renderFocus();
    $("btn-pause")?.focus();
  }
export async function pauseHere(event) {
    event.preventDefault();
    const step = $("pause-step").value.trim();
    if (!step || !state.pauseTarget) return;
    const button = $("pause-form").querySelector('[type="submit"]');
    button.disabled = true;
    try {
      await api("/threads/" + encodeURIComponent(state.pauseTarget) + "/pause", {
        method: "POST", body: JSON.stringify({ next_step: step }),
      });
      pausing = false;
      cueFill = null;
      state.focusState = "paused";
      rememberFocus();
      await loadChosenThread();
      $("btn-start")?.focus();
      setMsg("Next step saved. You can stop here.");
    } catch (error) { $("pause-error").textContent = error.message; }
    finally { if (button.isConnected) button.disabled = false; }
  }
let notesTrigger = null;
let notesRequest = 0;

function syncNotesReaderHeight() {
    const reader = $("notes-reader");
    if (!reader || reader.hidden || matchMedia("(max-width: 1099px)").matches) {
      reader?.style.removeProperty("--notes-reader-height");
      return;
    }
    const viewportHeight = window.visualViewport?.height || window.innerHeight;
    const top = Math.max(16, reader.getBoundingClientRect().top);
    reader.style.setProperty("--notes-reader-height", `${Math.max(160, viewportHeight - top - 16)}px`);
  }

function setNotesMode(mode) {
    const layout = $("notes-reader")?.closest(".layout");
    if (!layout) return;
    const expanded = mode === "expanded";
    layout.classList.toggle("notes-expanded", expanded);
    layout.classList.toggle("notes-docked", !expanded);
    const toggle = $("btn-notes-expand");
    if (toggle) {
      toggle.setAttribute("aria-pressed", String(expanded));
      const label = expanded ? "Dock notes beside the list" : "Expand notes";
      toggle.setAttribute("aria-label", label);
      toggle.title = label;
    }
    requestAnimationFrame(syncNotesReaderHeight);
  }

function aiHelpersOn() {
    const cfg = state.aiConfigCache;
    if (!cfg) return false;
    if (cfg.active != null) return Boolean(cfg.active);
    return Boolean(cfg.enabled && String(cfg.base_url || "").trim());
  }

/** The reader's footer and ⋯ menu are built from the step that opened it. */
function fillReaderActions(thread) {
    const id = thread?.id || null;
    const done = thread?.status === "done";
    const focusBtn = $("btn-notes-focus");
    if (focusBtn) {
      focusBtn.hidden = !id || done;
      focusBtn.textContent = id && id === state.chosenId ? "Return to focus" : "Focus on this";
    }
    const doneBtn = $("btn-notes-done");
    if (doneBtn) doneBtn.hidden = !id || done;
    const menu = $("notes-reader-menu");
    if (menu) {
      menu.open = false;
      menu.hidden = !id;
      wireMenu(menu);
    }
    const sourceName = $("notes-reader-source-name");
    if (sourceName) sourceName.textContent = thread ? `From ${threadSourceName(thread)}` : "";
    const issue = $("notes-open-issue");
    if (issue) {
      const url = thread?.forge_issue_url ? safeHttpUrl(thread.forge_issue_url) : "";
      issue.hidden = !url;
      if (url) {
        issue.href = url;
        issue.textContent = `Open issue #${thread.forge_issue_number}`;
      } else {
        issue.removeAttribute("href");
      }
    }
    const refresh = $("btn-notes-refresh-source");
    if (refresh) refresh.hidden = !thread?.source_issue_url;
    const ai = aiHelpersOn();
    const summarise = $("btn-notes-summarise");
    if (summarise) {
      summarise.hidden = !id || !ai;
      summarise.disabled = false;
      summarise.textContent = "Summarise notes with AI";
    }
    const rewrite = $("btn-notes-rewrite-scan");
    if (rewrite) rewrite.hidden = !id || !ai;
    const overlap = $("btn-notes-overlap");
    if (overlap) overlap.hidden = !id;
    const notice = $("notes-reader-source");
    if (notice) {
      if (thread && sourceNeedsAttention(thread)) {
        const when = thread.display_source_at || thread.source_imported_at;
        const label = SOURCE_SYNC_LABELS[thread.source_sync_state];
        notice.hidden = false;
        notice.className = `notes-reader-source source-sync-${thread.source_sync_state}`;
        notice.innerHTML = `<p><strong>${escapeHtml(label)}</strong>${when ? ` · ${escapeHtml(formatRelative(when))}` : ""}</p>${
          thread.source_issue_url ? '<button type="button" class="link-button" data-reader-refresh-source>Review changes</button>' : ""
        }`;
        notice.querySelector("[data-reader-refresh-source]")?.addEventListener("click", () => openSourceRefresh(thread.id));
      } else {
        notice.hidden = true;
        notice.innerHTML = "";
      }
    }
  }

export function closeNotesReader({ restoreFocus = true } = {}) {
    const reader = $("notes-reader");
    if (!reader || reader.hidden) return;
    ++notesRequest;
    notesThreadId = null;
    readerThread = null;
    hideOverlapCue();
    fillReaderActions(null);
    reader.hidden = true;
    reader.closest(".layout")?.classList.remove("notes-docked", "notes-expanded");
    document.body.classList.remove("notes-reader-open");
    document.querySelectorAll("[data-notes][aria-expanded='true']").forEach((button) =>
      button.setAttribute("aria-expanded", "false")
    );
    const restoreTarget = notesTrigger;
    notesTrigger = null;
    if (restoreFocus && restoreTarget?.isConnected) restoreTarget.focus();
  }

function wireNotesActions(root) {
    if (!root) return;
    formatNotesTimes(root);
    root.querySelectorAll("button[data-choose]").forEach((button) => {
      if (button.dataset.chooseWired) return;
      button.dataset.chooseWired = "true";
      button.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        const id = button.dataset.choose;
        if (!id) return;
        closeNotesReader({ restoreFocus: false });
        chooseThread(id).catch((error) => setMsg(error.message));
      });
    });
  }

function aiAutoSummariseNotesEnabled() {
    const cfg = state.aiConfigCache;
    if (!cfg) return false;
    const active = cfg.active != null
      ? Boolean(cfg.active)
      : Boolean(cfg.enabled && String(cfg.base_url || "").trim());
    return Boolean(active && cfg.auto_summarise_notes);
  }

export async function summariseNotes({ mode = "force", quiet = false } = {}) {
    const threadId = notesThreadId;
    const request = notesRequest;
    const isCurrent = () => request === notesRequest && notesThreadId === threadId;
    if (!threadId) {
      if (!quiet) setMsg("Open a thread’s notes first.");
      return;
    }
    const btn = $("btn-notes-summarise");
    const body = $("notes-reader-body");
    const toastKey = "notes-summarise";
    if (btn) {
      btn.disabled = true;
      btn.textContent = mode === "ensure" ? "Checking notes…" : "Summarising…";
    }
    // Sticky keyed toast: AI calls can outlast the default info dismiss window.
    if (!quiet) {
      setMsg(mode === "ensure" ? "Updating notes summary…" : "Summarising notes…", {
        key: toastKey,
        sticky: true,
        variant: "info",
      });
    }
    try {
      const out = await api(`/threads/${encodeURIComponent(threadId)}/notes-summary`, {
        method: "POST",
        body: JSON.stringify({ mode }),
      });
      if (out.progress_html && body && isCurrent()) {
        body.innerHTML = out.progress_html;
        wireNotesActions(body);
      }
      if (isCurrent() && !(quiet && out.skipped)) {
        setMsg(out.message || "Summary updated.", {
          key: toastKey,
          variant: out.settings_hint ? "warning" : "info",
        });
      }
      if (out.settings_hint && !quiet && isCurrent()) {
        showScreen("settings");
        // Soft cue into Settings → AI helpers (avoid importing settings.js — circular via load.js).
        const aiTab = document.querySelector('[data-settings-tab="ai"]');
        aiTab?.click();
        const aiBlock = $("ai_enabled");
        if (aiBlock) {
          try {
            aiBlock.focus({ preventScroll: true });
          } catch (_) {
            aiBlock.focus();
          }
        }
      }
    } catch (error) {
      if (!quiet && isCurrent()) {
        setMsg(error.message || "Could not summarise notes.", {
          key: toastKey,
          variant: "error",
        });
      }
    } finally {
      if (btn && isCurrent()) {
        btn.disabled = false;
        btn.textContent = "Summarise notes with AI";
      }
    }
  }

/**
 * After the list re-renders (live refresh, tab counts), keep the reader on the
 * same step when it is still listed; close it quietly when it is gone.
 */
export function reconcileNotesReader(root) {
    const reader = $("notes-reader");
    if (!reader || reader.hidden || !notesThreadId) return;
    const row = [...root.querySelectorAll("button[data-notes]")].find((el) => el.dataset.notes === notesThreadId);
    if (!row) {
      closeNotesReader({ restoreFocus: false });
      return;
    }
    const hadFocus = notesTrigger && document.activeElement === document.body;
    notesTrigger = row;
    row.setAttribute("aria-expanded", "true");
    if (hadFocus) row.focus({ preventScroll: true });
    const thread = (state.threadsCache || []).find((t) => t.id === notesThreadId);
    if (thread && !reader.querySelector(".overflow-menu[open]")) fillReaderActions(thread);
  }

async function openNotesReader(trigger) {
    const reader = $("notes-reader");
    const body = $("notes-reader-body");
    if (!reader || !body) return;
    const request = ++notesRequest;
    document.querySelectorAll("[data-notes][aria-expanded='true']").forEach((button) =>
      button.setAttribute("aria-expanded", "false")
    );
    notesTrigger = trigger;
    trigger.setAttribute("aria-expanded", "true");
    notesThreadId = trigger.dataset.notes || null;
    const thread = (state.threadsCache || []).find((t) => t.id === notesThreadId) || null;
    const status = thread
      ? thread.id === state.chosenId ? "In focus" : thread.status === "done" ? "Finished" : state.currentView === "stale" ? "Later" : "Open"
      : "";
    $("notes-reader-title").textContent = thread?.summary || "Saved context";
    $("notes-reader-meta").textContent = thread
      ? [projectTitleForSlug(thread.project_slug), status, `from ${threadSourceName(thread)}`].join(" · ")
      : "";
    fillReaderActions(thread || (notesThreadId ? { id: notesThreadId } : null));
    const wasOpen = !reader.hidden;
    reader.hidden = false;
    document.body.classList.add("notes-reader-open");
    // Keep an expanded reader expanded when moving between steps; phones always get the full sheet.
    const keepExpanded = wasOpen && reader.closest(".layout")?.classList.contains("notes-expanded");
    setNotesMode(keepExpanded || matchMedia("(max-width: 1099px)").matches ? "expanded" : "docked");
    body.textContent = "Loading notes…";
    try {
      const data = await api("/threads/" + encodeURIComponent(trigger.dataset.notes));
      if (request !== notesRequest) return;
      readerThread = data;
      body.innerHTML = data.progress_html || "<p class=\"notes-empty-hint\">No saved notes yet.</p>";
      if (!thread && data?.summary) {
        $("notes-reader-title").textContent = data.summary;
        $("notes-reader-meta").textContent = [projectTitleForSlug(data.project_slug), `from ${threadSourceName(data)}`].filter(Boolean).join(" · ");
        fillReaderActions(data);
      }
      wireNotesActions(body);
      // Move focus into the notes only if the person has not already moved on (e.g. into the ⋯ menu).
      const active = document.activeElement;
      if (!active || active === document.body || active === trigger) body.focus({ preventScroll: true });
      if (
        notesThreadId
        && aiAutoSummariseNotesEnabled()
        && data.notes_summary_needs_ai
      ) {
        summariseNotes({ mode: "ensure", quiet: true }).catch(() => {});
      }
      refreshOverlapCue(data, () => request === notesRequest && notesThreadId === data.id).catch(() => {});
    } catch (_) {
      if (request === notesRequest) body.textContent = "Could not load notes. Close and reopen to retry.";
    }
  }

function wireNotesReaderControls() {
    const reader = $("notes-reader");
    if (!reader || reader.dataset.wired) return;
    reader.dataset.wired = "true";
    $("btn-notes-summarise")?.addEventListener("click", () => {
      summariseNotes().catch((error) => setMsg(error.message));
    });
    $("btn-notes-focus")?.addEventListener("click", () => {
      const id = notesThreadId;
      if (!id) return;
      closeNotesReader({ restoreFocus: false });
      chooseThread(id).catch((error) => setMsg(error.message));
    });
    $("btn-notes-done")?.addEventListener("click", () => {
      const id = notesThreadId;
      if (!id) return;
      closeNotesReader({ restoreFocus: false });
      markDone(id).catch((error) => setMsg(error.message));
    });
    $("btn-notes-copy")?.addEventListener("click", () => {
      if (notesThreadId) copyReference(notesThreadId);
    });
    const overlapThread = () => readerThread || { id: notesThreadId };
    $("btn-notes-overlap")?.addEventListener("click", () => {
      openOverlapReview(overlapThread(), { force: true }).catch((error) => setMsg(error.message));
    });
    $("btn-overlap-cue")?.addEventListener("click", () => {
      openOverlapReview(overlapThread()).catch((error) => setMsg(error.message));
    });
    $("btn-notes-refresh-source")?.addEventListener("click", () => {
      if (notesThreadId) openSourceRefresh(notesThreadId);
    });
    $("btn-notes-rewrite-scan")?.addEventListener("click", () => {
      if (notesThreadId) rewriteScanLine(notesThreadId);
    });
    $("btn-notes-expand")?.addEventListener("click", () => {
      const expanded = $("btn-notes-expand").getAttribute("aria-pressed") === "true";
      setNotesMode(expanded ? "docked" : "expanded");
    });
    $("btn-notes-close")?.addEventListener("click", () => closeNotesReader());
    window.addEventListener("resize", syncNotesReaderHeight);
    window.visualViewport?.addEventListener("resize", syncNotesReaderHeight);
    // The docked reader is sticky, so let it grow to the full window height as the list scrolls.
    let readerHeightFrame = 0;
    window.addEventListener("scroll", () => {
      if (readerHeightFrame || reader.hidden) return;
      readerHeightFrame = requestAnimationFrame(() => {
        readerHeightFrame = 0;
        syncNotesReaderHeight();
      });
    }, { passive: true });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !reader.hidden && !document.querySelector("dialog[open]")) {
        event.preventDefault();
        closeNotesReader();
      }
    });
  }

export async function showThreadNotes(threadId) {
    if (!threadId) return;
    const existing = [...document.querySelectorAll("#threads button[data-notes]")].find(
      (button) => button.dataset.notes === threadId
    );
    if (existing) return openNotesReader(existing);
    const trigger = document.createElement("button");
    trigger.dataset.notes = threadId;
    return openNotesReader(trigger);
  }

export function wireNotes(root) {
    wireNotesReaderControls();
    root.querySelectorAll("button[data-notes]").forEach((button) => {
      if (button.dataset.notesWired) return;
      button.dataset.notesWired = "true";
      button.addEventListener("click", () => openNotesReader(button));
    });
  }
import { composeShareCaptureSummary } from "./share-capture.mjs";
export { composeShareCaptureSummary };

/** After auth: open capture when launched via share_target (`?share=1`). */
export function openShareCaptureIfRequested() {
    const params = new URLSearchParams(location.search);
    if (params.get("share") !== "1") return false;
    const summary = composeShareCaptureSummary(params);
    params.delete("share");
    params.delete("title");
    params.delete("text");
    params.delete("url");
    const query = params.toString();
    history.replaceState({}, "", location.pathname + (query ? `?${query}` : "") + location.hash);
    if (!summary) return false;
    $("capture-error").textContent = "";
    $("capture-summary").value = summary;
    $("capture-dialog").showModal();
    $("capture-summary").focus();
    return true;
  }

export async function captureStep(event) {
    event.preventDefault();
    const summary = $("capture-summary").value.trim();
    if (!summary) return;
    const asThread = $("capture-as-thread").checked;
    const button = $("quick-capture").querySelector('[type="submit"]');
    button.disabled = true;
    $("capture-error").textContent = "";
    try {
      if (asThread) {
        await api("/threads", { method: "POST", body: JSON.stringify({
          summary, project_slug: "unclassified", source_tool: "web",
        }) });
        setMsg("Saved as an open task in your inbox.");
      } else {
        await api("/progress", {
          method: "POST",
          body: JSON.stringify({
            project_slug: "unclassified",
            title: clipUtf16(summary, 80),
            content: `## Capture\n- ${summary}`,
            source_tool: "web",
            create_thread_if_missing: false,
          }),
        });
        setMsg("Thought saved to inbox notes (no open task).");
      }
      $("capture-summary").value = "";
      // Keep the screen the operator was on — mid-width layouts put Save thought
      // over Now's "finished this week" Progress shortcut, and a closing click
      // can fall through and switch views.
      const screen = state.activeScreen;
      closeModal($("capture-dialog"));
      if (state.activeScreen !== screen) {
        showScreen(screen, { focusHeading: false });
      }
      await loadOverview();
      if (state.activeScreen === "work") await loadThreads();
    } catch (error) {
      if ($("capture-dialog").open) $("capture-error").textContent = "Could not save your thought: " + error.message;
      else setMsg("Thought saved; could not refresh your list.");
    } finally { button.disabled = false; }
  }
const GREETINGS = [[5, "Good morning."], [12, "Good afternoon."], [18, "Good evening."]];

/** Date line and time-of-day greeting above the focus card. */
export function renderGreeting(now = new Date()) {
    const dateEl = $("now-date");
    const greetingEl = $("now-greeting");
    if (!dateEl || !greetingEl) return;
    try {
      dateEl.textContent = new Intl.DateTimeFormat(undefined, {
        timeZone: state.currentTz || undefined,
        weekday: "long",
        day: "numeric",
        month: "long",
      }).format(now);
    } catch (_) {
      dateEl.textContent = now.toDateString();
    }
    let hour = now.getHours();
    try {
      hour = Number(new Intl.DateTimeFormat("en-GB", {
        timeZone: state.currentTz || undefined, hour: "numeric", hourCycle: "h23",
      }).format(now));
    } catch (_) { /* browser clock */ }
    let text = "Hello.";
    for (const [from, label] of GREETINGS) if (hour >= from) text = label;
    if (hour < 5) text = "Hello.";
    greetingEl.textContent = text;
  }

function focusStageLabel() {
    if (pausing) return "Leave a note for later";
    if (state.focusState === "working") return "You’re on it";
    if (state.focusState === "paused") return "Welcome back";
    return "Your next step";
  }

function wireFocusMenu() {
    const menu = $("focus-menu");
    if (!menu || menu.dataset.wired) return;
    menu.dataset.wired = "true";
    wireOverflowMenu(menu);
    const run = (fn) => () => {
      menu.open = false;
      Promise.resolve(fn()).catch((error) => setMsg(error.message));
    };
    $("btn-choose-another").addEventListener("click", run(() => openWork()));
    $("btn-open-in-work").addEventListener("click", run(async () => {
      const slug = state.chosenThread?.project_slug || null;
      showScreen("work");
      renderDriftBanner();
      await selectProject(slug);
    }));
    $("btn-copy-agent-prompt").addEventListener("click", run(() => copyCodingAgentPrompt(state.chosenThread)));
    $("btn-menu-done").addEventListener("click", run(() => state.chosenThread && markDone(state.chosenThread.id)));
    menu.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && menu.open) {
        event.preventDefault();
        event.stopPropagation();
        menu.open = false;
        menu.querySelector("summary").focus();
      }
    });
  }

export function renderFocus() {
    const card = $("next-card");
    const thread = state.chosenThread;
    const menu = $("focus-menu");
    const meta = $("focus-meta");
    $("focus-title").setAttribute("tabindex", "-1");
    renderGreeting();
    wireFocusMenu();
    if (!thread) {
      pausing = false;
      menu.open = false;
      menu.hidden = true;
      meta.hidden = true;
      meta.textContent = "";
      $("focus-eyebrow").textContent = "Nothing chosen yet";
      $("focus-title").textContent = "What would you like to work on?";
      card.className = "next-card empty";
      card.innerHTML = `<p>${escapeHtml(state.nowMessage || "Choose one task. Everything else can wait.")}</p><div class="next-actions"><button type="button" class="primary" id="btn-choose-work">Choose a task</button><button type="button" class="ghost" id="btn-suggest">Help me choose</button>${state.chosenId ? '<button type="button" class="ghost" id="btn-retry-focus">Retry saved task</button>' : ""}</div><div id="suggestion" aria-live="polite"></div>`;
      $("btn-choose-work").addEventListener("click", () => openWork().catch((error) => setMsg(error.message)));
      $("btn-suggest").addEventListener("click", suggestThread);
      $("btn-retry-focus")?.addEventListener("click", loadChosenThread);
      updateFocusModeUi();
      return;
    }
    if (state.pauseTarget && state.pauseTarget !== thread.id) pausing = false;
    // Live refreshes re-render the card; keep a half-written note and its caret.
    const draftField = pausing ? $("pause-step") : null;
    const draft = draftField ? { value: draftField.value, focused: document.activeElement === draftField, at: draftField.selectionStart } : null;
    const working = state.focusState === "working";
    $("focus-eyebrow").textContent = focusStageLabel();
    $("focus-title").textContent = threadDisplayTitle(thread) || "Untitled step";
    const shortView = state.returnDensity === "short";
    const touched = formatRelative(thread.display_updated_at || thread.updated_at);
    meta.textContent = [projectTitleForSlug(thread.project_slug), touched && `last touched ${touched}`]
      .filter(Boolean)
      .join(" · ");
    meta.hidden = shortView;
    menu.hidden = false;
    // Done lives in the card while working; otherwise it waits in More actions.
    $("btn-menu-done").hidden = working && !pausing;
    card.className = "next-card has-item";
    const resumeBlock = usefulResumeText(thread)
      ? `<div class="resume-step"><p class="resume-label">Where you left off</p><div class="markdown-body">${thread.resume_step_html}</div></div>`
      : '<p class="start-cue">Start with the smallest part. You can leave a note for later whenever you stop.</p>';
    let actions;
    if (pausing) {
      actions = `<form id="pause-form" class="pause-form">
        <label for="pause-step">What’s the next tiny step?</label>
        <textarea id="pause-step" placeholder="Open the draft and write the first sentence" maxlength="2000" required></textarea>
        <div id="pause-cue" class="return-cue" hidden>
          <p id="pause-cue-hint" class="hint"></p>
          <p class="return-cue-pending hint" hidden></p>
          <div class="return-cue-actions">
            <button type="button" class="ghost" id="btn-use-cue" hidden>Use Focus</button>
            <button type="button" class="ghost" id="btn-undo-cue" hidden>Undo</button>
          </div>
        </div>
        <p id="pause-error" class="msg error" role="alert"></p>
        <div class="next-actions"><button type="submit" class="primary">Save and pause</button><button type="button" class="ghost" id="btn-cancel-pause">Keep working</button></div>
      </form>`;
    } else if (working) {
      actions = `<div class="next-actions">
        <button type="button" class="primary" data-done="${escapeHtml(thread.id)}">Mark step done</button>
        <button type="button" class="ghost" id="btn-pause">Pause and leave a note</button>
      </div>`;
    } else {
      actions = `<div class="next-actions">
        <button type="button" class="primary" id="btn-start">${state.focusState === "paused" ? "Resume" : "Start this step"}</button>
        <button type="button" class="ghost" id="btn-choose-work">Choose something else</button>
      </div>`;
    }
    const notesBlock = shortView
      ? ""
      : `<details class="progress-details"><summary>Project notes</summary><div class="markdown-body">${thread.progress_html || "<p>No project notes yet. Pause and leave a note to add one.</p>"}</div></details>`;
    card.innerHTML = `
      ${resumeBlock}
      ${actions}
      ${notesBlock}`;
    $("btn-start")?.addEventListener("click", () => {
      state.focusState = "working";
      rememberFocus();
      if (state.focusModeOn) startFocusSession();
      renderFocus();
      $("btn-pause")?.focus();
    });
    $("btn-pause")?.addEventListener("click", openPause);
    $("btn-choose-work")?.addEventListener("click", () => openWork().catch((error) => setMsg(error.message)));
    card.querySelector("[data-done]")?.addEventListener("click", () => markDone(thread.id).catch((error) => setMsg(error.message)));
    const pauseForm = $("pause-form");
    if (pauseForm) {
      const field = $("pause-step");
      if (draft) {
        field.value = draft.value;
        if (draft.focused) {
          field.focus();
          field.setSelectionRange(draft.at, draft.at);
        }
      } else {
        field.value = thread.resume_step || "";
      }
      mountReturnCue(thread);
      field.addEventListener("input", () => mountReturnCue(thread));
      pauseForm.addEventListener("submit", pauseHere);
      $("btn-cancel-pause").addEventListener("click", cancelPause);
      pauseForm.addEventListener("keydown", (event) => {
        if (event.key === "Escape") { event.preventDefault(); cancelPause(); }
      });
    }
    wireNotesActions(card);
    updateFocusModeUi();
  }
export async function markDone(id) {
    if (completing.has(id)) return;
    completing.add(id);
    const previousChosen = state.chosenId === id;
    const previousFocus = state.focusState;
    let marked = false;
    try {
      await api("/threads/mark-done", {
        method: "POST", body: JSON.stringify({ id, note: "Marked done from /ui" }),
      });
      marked = true;
      if (state.chosenId === id) {
        state.chosenId = null;
        state.chosenThread = null;
        state.focusState = "ready";
        state.nowMessage = "That’s done. You can stop here, or choose another when you’re ready.";
        rememberFocus();
        renderFocus();
      }
      celebrate();
      await loadAll();
    } finally {
      // Clear lock before Undo toast so a fast click cannot no-op in undoMarkDone.
      completing.delete(id);
      if (marked) {
        // _toastSetAction removes the toast before onClick; on failure recreate
        // the keyed toast with Retry. Undo-request failures retry undo; post-undo
        // reload failures retry reloads only (do not resend undo-done).
        const undoOpts = {
          restoreChoice: previousChosen,
          previousFocus,
        };
        const retryReload = () => {
          reloadAfterUndo(id, undoOpts).catch((error) => {
            setMsg(error.message, {
              key: `done-${id}`,
              duration: 8000,
              action: { label: "Retry", onClick: retryReload },
            });
          });
        };
        const retryUndo = () => {
          undoMarkDone(id, undoOpts).catch((error) => {
            const reloadOnly = error?.code === "UNDO_RELOAD_FAILED";
            setMsg(error.message, {
              key: `done-${id}`,
              duration: 8000,
              action: {
                label: "Retry",
                onClick: reloadOnly ? retryReload : retryUndo,
              },
            });
          });
        };
        setMsg("Done. That’s one less thing to hold in your head.", {
          key: `done-${id}`,
          duration: 8000,
          action: {
            label: "Undo",
            onClick: retryUndo,
          },
        });
      }
    }
  }

/** Post-undo UI restore + list reloads (no undo-done request). */
async function reloadAfterUndo(id, opts = {}) {
    // Undo replaces the keyed Done toast; also drop the rewards celebration so
    // "One step finished…" and "Restored…" never occupy the same bottom spot.
    dismissCelebration();
    if (opts.restoreChoice) {
      state.chosenId = id;
      state.focusState = opts.previousFocus || "ready";
      state.nowMessage = "";
      rememberFocus();
      // Re-fetch public thread (summary, resume HTML, notes meta) like choose.
      await loadChosenThread();
      showScreen("now");
    }
    setMsg("Restored. It’s open again.", { key: `done-${id}`, variant: "success" });
    await loadAll();
    if (opts.restoreChoice && state.chosenId === id) {
      await loadChosenThread();
    }
  }

/** Reopen a thread after mark-done (toast Undo). */
export async function undoMarkDone(id, opts = {}) {
    if (completing.has(id)) return;
    completing.add(id);
    // Drop celebration as soon as Undo starts (toast action already removed Done).
    dismissCelebration();
    let undone = false;
    try {
      await api("/threads/undo-done", {
        method: "POST",
        body: JSON.stringify({ id, note: "Undone from /ui" }),
      });
      undone = true;
      await reloadAfterUndo(id, opts);
    } catch (error) {
      if (undone) {
        const err = error instanceof Error ? error : new Error(String(error));
        err.code = "UNDO_RELOAD_FAILED";
        throw err;
      }
      throw error;
    } finally { completing.delete(id); }
  }
export function renderReminders(due, all) {
    const banner = $("reminder-banner");
    const strip = $("now-reminders");
    const dueList = due || [];
    // Only surface due reminders — snoozed/future items stay quiet until due.
    if (!dueList.length) {
      banner.hidden = true;
      banner.innerHTML = "";
      strip.hidden = true;
      strip.innerHTML = "";
      syncNowChecks();
      syncNeedsYou();
      return;
    }
    const reminderMeta = (r) => {
      const when = r.due_at ? formatRelative(r.due_at) : "";
      const label = r.kind === "daily" ? "Daily reminder" : "Reminder";
      return `${label}${when ? ` · due ${when}` : ""}`;
    };
    banner.hidden = false;
    banner.innerHTML = dueList
      .map((r) => `<div class="need" data-reminder="${escapeHtml(r.id)}">
          <div class="need-copy">
            <p class="need-title">${escapeHtml(r.message)}</p>
            <p class="need-detail">${escapeHtml(reminderMeta(r))}</p>
          </div>
          <div class="need-actions">
            <button type="button" class="ghost" data-snooze="${escapeHtml(r.id)}">Snooze 1 hour</button>
            <button type="button" class="link-button" data-dismiss-reminder="${escapeHtml(r.id)}">Dismiss</button>
          </div>
        </div>`)
      .join("");
    banner.querySelectorAll("[data-snooze]").forEach((btn) =>
      btn.addEventListener("click", () => snoozeReminder(btn.dataset.snooze))
    );
    banner.querySelectorAll("[data-dismiss-reminder]").forEach((btn) =>
      btn.addEventListener("click", () => dismissReminder(btn.dataset.dismissReminder))
    );
    if (state.activeScreen === "now") {
      strip.hidden = false;
      strip.innerHTML = dueList
        .slice(0, 3)
        .map((r) => {
          return `<div class="check-item" data-reminder="${escapeHtml(r.id)}">
            ${CHECK_ICONS.reminder}
            <div class="check-copy"><h3 class="check-title">${escapeHtml(r.message)}</h3><p class="check-meta">${escapeHtml(reminderMeta(r))}</p></div>
            <div class="check-actions">
              <button type="button" class="ghost" data-snooze="${escapeHtml(r.id)}">Snooze 1 hour</button>
              <button type="button" class="link-button" data-dismiss-reminder="${escapeHtml(r.id)}">Dismiss</button>
            </div>
          </div>`;
        })
        .join("");
      strip.querySelectorAll("[data-snooze]").forEach((btn) =>
        btn.addEventListener("click", () => snoozeReminder(btn.dataset.snooze))
      );
      strip.querySelectorAll("[data-dismiss-reminder]").forEach((btn) =>
        btn.addEventListener("click", () => dismissReminder(btn.dataset.dismissReminder))
      );
    } else {
      strip.hidden = true;
      strip.innerHTML = "";
    }
    syncNowChecks();
    syncNeedsYou();
  }

const CHECK_ICONS = {
  reminder: '<svg class="check-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2h-15z"/><path d="M10 20a2 2 0 0 0 4 0"/></svg>',
  triage: '<svg class="check-icon" viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M12 8v4l2.5 2"/></svg>',
};

/** Gentle checks wrapper shows only while a reminder or still-relevant row is visible. */
function syncNowChecks() {
    const wrap = $("now-checks");
    if (!wrap) return;
    wrap.hidden = $("now-reminders").hidden && $("now-triage").hidden;
  }

export function renderTriage(candidates) {
    const strip = $("now-triage");
    if (!strip) return;
    const items = (candidates || []).filter((t) => t && t.id && t.needs_triage !== false);
    if (!items.length || state.activeScreen !== "now") {
      strip.hidden = true;
      strip.innerHTML = "";
      syncNowChecks();
      return;
    }
    strip.hidden = false;
    strip.innerHTML = items
      .slice(0, 2)
      .map((t) => {
        const touched = formatRelative(t.display_updated_at || t.updated_at);
        const meta = [threadDisplayTitle(t) || t.summary || "Open step", touched && `last touched ${touched}`]
          .filter(Boolean)
          .join(" · ");
        return `<div class="check-item triage-item" data-triage="${escapeHtml(t.id)}">
        ${CHECK_ICONS.triage}
        <div class="triage-copy"><strong class="triage-title">Is this still on your list?</strong>
        <p class="check-meta">${escapeHtml(meta)}</p></div>
        <div class="check-actions triage-actions">
          <button type="button" class="ghost" data-triage-confirm="${escapeHtml(t.id)}">Yes, keep it</button>
          <button type="button" class="link-button" data-triage-snooze="${escapeHtml(t.id)}">Ask me next week</button>
        </div>
      </div>`;
      })
      .join("");
    strip.querySelectorAll("[data-triage-confirm]").forEach((btn) =>
      btn.addEventListener("click", () => confirmThreadTriage(btn.dataset.triageConfirm))
    );
    strip.querySelectorAll("[data-triage-snooze]").forEach((btn) =>
      btn.addEventListener("click", () => snoozeThreadTriage(btn.dataset.triageSnooze))
    );
    syncNowChecks();
  }

export async function confirmThreadTriage(id) {
    if (!id) return;
    try {
      await api(`/threads/${encodeURIComponent(id)}/triage/confirm`, {
        method: "POST",
        body: "{}",
      });
      setMsg("Marked still relevant. We’ll stay quiet for a bit.");
      await loadAll();
    } catch (e) {
      setMsg("Could not confirm triage: " + e.message);
    }
  }

export async function snoozeThreadTriage(id, days = 7) {
    if (!id) return;
    try {
      await api(`/threads/${encodeURIComponent(id)}/triage/snooze`, {
        method: "POST",
        body: JSON.stringify({ days }),
      });
      setMsg("We’ll ask again in about a week. The step stays open.");
      await loadAll();
    } catch (e) {
      setMsg("Could not snooze triage: " + e.message);
    }
  }

export function renderDriftBanner() {
    const el = $("drift-banner");
    if (!state.focusModeOn || state.activeScreen !== "work" || !state.chosenThread) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    el.hidden = false;
    el.innerHTML = `
      <p><strong>Focus mode is on.</strong> You’re working on ${escapeHtml(threadDisplayTitle(state.chosenThread) || "this step")}.</p>
      <button type="button" class="link-button" id="btn-return-focus">Back to Now</button>`;
    $("btn-return-focus").addEventListener("click", () => {
      showScreen("now");
      renderFocus();
    });
  }
export async function snoozeReminder(id) {
    try {
      await api(`/reminders/${encodeURIComponent(id)}/snooze`, {
        method: "POST",
        body: JSON.stringify({ minutes: 60 }),
      });
      setMsg("Reminder snoozed for an hour.");
      await loadOverview();
    } catch (e) {
      setMsg("Could not snooze reminder: " + e.message);
    }
  }
export async function dismissReminder(id) {
    try {
      await api(`/reminders/${encodeURIComponent(id)}/dismiss`, {
        method: "POST",
        body: "{}",
      });
      setMsg("Reminder dismissed.");
      await loadOverview();
    } catch (e) {
      setMsg("Could not dismiss reminder: " + e.message);
    }
  }
export function openReminderDialog() {
    $("reminder-error").textContent = "";
    $("reminder-message").value = "";
    $("reminder-kind").value = "once";
    const local = new Date(Date.now() + 60 * 60 * 1000);
    const pad = (n) => String(n).padStart(2, "0");
    $("reminder-due").value = `${local.getFullYear()}-${pad(local.getMonth() + 1)}-${pad(local.getDate())}T${pad(local.getHours())}:${pad(local.getMinutes())}`;
    toggleReminderDue();
    $("reminder-dialog").showModal();
    $("reminder-message").focus();
  }
export function toggleReminderDue() {
    const once = $("reminder-kind").value === "once";
    $("reminder-due").hidden = !once;
    $("reminder-due-label").hidden = !once;
    $("reminder-due").required = once;
  }
export async function saveReminder(event) {
    event.preventDefault();
    const message = $("reminder-message").value.trim();
    if (!message) return;
    const kind = $("reminder-kind").value;
    const payload = { message, kind };
    if (kind === "once") {
      const raw = $("reminder-due").value;
      if (!raw) {
        $("reminder-error").textContent = "Choose a due time.";
        return;
      }
      payload.due_at = new Date(raw).toISOString();
    }
    const button = $("reminder-form").querySelector('[type="submit"]');
    button.disabled = true;
    try {
      await api("/reminders", { method: "POST", body: JSON.stringify(payload) });
      $("reminder-dialog").close();
      setMsg("Reminder saved.");
      await loadOverview();
    } catch (e) {
      $("reminder-error").textContent = e.message;
    } finally {
      button.disabled = false;
    }
  }
export function startFocusSession() {
    const minutes = Number($("focus-minutes").value || 25);
    if (!minutes) {
      // "No timer": focus mode stays on without a countdown.
      clearFocusSession();
      return;
    }
    state.focusEndsAt = Date.now() + minutes * 60 * 1000;
    preferences.setItem("adhd_hub_focus_ends_at", String(state.focusEndsAt));
    if (state.focusTimerId) {
      clearInterval(state.focusTimerId);
      state.focusTimerId = null;
    }
    tickFocusSession();
  }
export function clearFocusSession() {
    state.focusEndsAt = 0;
    preferences.removeItem("adhd_hub_focus_ends_at");
    if (state.focusTimerId) {
      clearInterval(state.focusTimerId);
      state.focusTimerId = null;
    }
    const el = $("focus-session");
    el.hidden = true;
    el.textContent = "";
  }
export function tickFocusSession() {
    const el = $("focus-session");
    if (!state.focusModeOn || !state.focusEndsAt) {
      if (!state.focusModeOn) clearFocusSession();
      return;
    }
    const remaining = state.focusEndsAt - Date.now();
    if (remaining <= 0) {
      el.hidden = false;
      el.textContent = "Session complete. Pause and leave a note, or keep going gently.";
      if (state.focusTimerId) {
        clearInterval(state.focusTimerId);
        state.focusTimerId = null;
      }
      // Clear end marker so the next Start can begin a fresh session.
      state.focusEndsAt = 0;
      preferences.removeItem("adhd_hub_focus_ends_at");
      return;
    }
    const mins = Math.floor(remaining / 60000);
    const secs = Math.floor((remaining % 60000) / 1000);
    el.hidden = false;
    el.textContent = prefersReducedMotion()
      ? `About ${mins + (secs > 0 ? 1 : 0)} min left in this focus session.`
      : `Focus session · ${mins}:${String(secs).padStart(2, "0")} left`;
    if (!state.focusTimerId && !prefersReducedMotion()) {
      state.focusTimerId = setInterval(tickFocusSession, 1000);
    } else if (!state.focusTimerId && prefersReducedMotion()) {
      state.focusTimerId = setInterval(tickFocusSession, 15000);
    }
  }
export function updateFocusModeUi() {
    document.body.classList.toggle("focus-mode", state.focusModeOn);
    const btn = $("btn-focus-mode");
    btn.setAttribute("aria-checked", String(state.focusModeOn));
    $("focus-timer-wrap").hidden = !state.focusModeOn;
    // The switch belongs to working on a step; it stays reachable while focus mode is on.
    $("focus-mode-row").hidden = !(state.focusModeOn || (state.chosenThread && state.focusState === "working" && !pausing));
    $("focus-mode-hint").textContent = state.focusModeOn
      ? "My work will remind you to come back here."
      : "No timer, no rush.";
    if (state.focusModeOn) tickFocusSession();
    else clearFocusSession();
    renderDriftBanner();
  }

/** Sync body class + Settings radios for Short/Deep return view. */
export function updateReturnDensityUi() {
    applyReturnDensity(state.returnDensity);
    document.querySelectorAll("[data-return-density]").forEach((btn) => {
      const on = btn.getAttribute("data-return-density") === state.returnDensity;
      btn.setAttribute("aria-checked", String(on));
    });
  }

export function setReturnDensity(value) {
    state.returnDensity = value === "short" ? "short" : "deep";
    preferences.setItem("adhd_hub_return_density", state.returnDensity);
    updateReturnDensityUi();
    renderFocus();
  }

export function toggleFocusMode() {
    state.focusModeOn = !state.focusModeOn;
    preferences.setItem("adhd_hub_focus_mode", String(state.focusModeOn));
    if (state.focusModeOn) {
      if (state.focusState === "working") startFocusSession();
      else clearFocusSession();
      showScreen("now", { focusHeading: false });
    } else {
      clearFocusSession();
    }
    updateFocusModeUi();
    renderFocus();
  }
