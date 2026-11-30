import { state, preferences, $, setMsg, initRepoLinks } from './state.js';
import { api } from './api.js';
import { handleLogin, loadAuthStatus, logout, openPasswordDialog, savePassword, setLoginMode, showLogin, tryAuth } from './auth.js';
import { closeModal, fillTimezoneSelect, positionOverflowMenu, toggleNeedsYou, wireMenu } from './dom.js';
import { loadAll, loadOverview } from './load.js';
import { captureStep, chooseThread, loadChosenThread, openReminderDialog, openShareCaptureIfRequested, renderDriftBanner, renderReminders, saveReminder, setReturnDensity, showThreadNotes, startFocusSession, toggleFocusMode, toggleReminderDue, updateFocusModeUi, updateReturnDensityUi } from './now.js';
import { bindCompletionCalendar, openSharePreview, saveRewardPreferences } from './progress.js';
import { showScreen } from './screens.js';
import { approveCliConnect, approveOpenClawPair, cancelOpenClawPair, copyOpenClawPrompt, exportBackup, importBackup, importForgeInbox, loadCliSessions, loadForge, loadOpenClaw, loadPrefs, loadAiConfig, loadSampleData, offerPendingConnect, refreshCliSessionHealth, refreshSampleDataStatus, removeSampleData, saveConnectAgents, saveAiConfig, saveForge, saveOpenClaw, saveSettings, scanForgeImport, selectSettingsTab, showSettingsIndex, startOpenClawPair, applyAiBaseUrlPreset, syncAiBaseUrlPreset, syncAiLoadModelsButton, syncForge, testAndLoadAiModels, testOpenClaw, addForgeProfile, CONNECT_COMPANION_IDS, syncSelectAllCompanions, syncConnectCommands } from './settings.js';
import { bindThemeControls } from './theme.js';
import { archiveProject, deleteProject, fillProjectForm, applyOrgNorepoUi, loadThreads, onProjectSearchChange, onTagFilterChange, openOrganiseDialog, applyOrganiseSelection, openProjectDialog, renameProject, restoreProject, rewriteAllProjectScanLines, saveProject, scheduleSearch, selectAllProjectsFromRail, selectProject, suggestProjectForgeConnection, syncProjectForge, toggleProjectFilters, wireProjectsDrawer } from './work.js';
import { bindLiveInvalidation, startLiveInvalidation } from './live.js';
import { refreshSyncHealth, retryForgeSync } from './sync-health.js';
import { registerPwaUpdates } from './pwa-update.js';
import { bindOverlapReview, setOverlapHooks } from './overlap.js';
import { bindClockOff } from './clock-off.js';
import { bindBacklog, openBacklog, refreshBacklogAvailability, loadThreadSources } from './backlog.js';

initRepoLinks();
setOverlapHooks({
  openThreadNotes: async (id) => {
    showScreen("work", { focusHeading: false });
    await showThreadNotes(id);
  },
  onChanged: () => loadAll(),
});
bindOverlapReview();
bindBacklog();
bindLiveInvalidation();
$("btn-retry-forge-sync")?.addEventListener("click", () =>
  retryForgeSync().catch((e) => setMsg(e.message))
);
$("btn-notes-sources")?.addEventListener("click", () => {
  const id =
    document.querySelector('#threads button[data-notes][aria-expanded="true"]')?.dataset.notes ||
    document.querySelector("#notes-reader")?.dataset.threadId ||
    "";
  if (!id) {
    setMsg("Open a step first.");
    return;
  }
  openBacklog({ projectSlug: state.projectFilter })
    .then(() => loadThreadSources(id))
    .catch((error) => setMsg(error.message, { error: true }));
});

const OPENCLAW_SECURE_PROMPT_STUB = [
  "Start OpenClaw pairing to generate a one-time pairing code and secure setup prompt.",
  "OpenClaw must provision hooks.token through a protected runtime SecretRef or supported gateway service environment injection.",
  "Never print, echo, reveal, or paste the hook token into chat, command arguments, config files, or tool output.",
].join("\n");

async function loadOpenClawSecureStatus() {
  await loadOpenClaw();
  const pair = await api("/openclaw/pair").catch(() => null);
  const status = $("oc-pair-status");
  const prompt = $("oc-setup-prompt");
  if (pair?.status === "failed" && pair.error_code === "hooks_token_secretref_unsupported") {
    if (status) {
      status.textContent =
        "OpenClaw cannot securely provision hooks.token on this setup. Enable protected SecretRef or gateway environment support, then start pairing again. No hook token was saved.";
    }
    if (prompt) prompt.value = OPENCLAW_SECURE_PROMPT_STUB;
    return;
  }
  if ((!pair || pair.status === "none" || pair.status === "expired") && prompt) {
    prompt.value = OPENCLAW_SECURE_PROMPT_STUB;
  }
}

$("proj-all").addEventListener("click", () => selectAllProjectsFromRail().catch((e) => setMsg(e.message)));
$("project-search")?.addEventListener("input", onProjectSearchChange);
$("tag-filter")?.addEventListener("click", (event) => {
  const chip = event.target.closest("[data-tag]");
  if (chip) onTagFilterChange(chip.dataset.tag);
});
$("btn-toggle-project-filters")?.addEventListener("click", () => toggleProjectFilters());
$("project-search")?.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || $("project-search").value) return;
  event.stopPropagation();
  toggleProjectFilters(false);
  $("btn-toggle-project-filters")?.focus();
});
$("btn-toggle-needs")?.addEventListener("click", toggleNeedsYou);
$("btn-organise-projects")?.addEventListener("click", () =>
  openOrganiseDialog().catch((e) => setMsg(e.message))
);
document.querySelectorAll("#work-view details.overflow-menu").forEach((menu) => wireMenu(menu));
$("btn-organise-apply")?.addEventListener("click", () =>
  applyOrganiseSelection().catch((e) => setMsg(e.message))
);
$("btn-refresh").addEventListener("click", async () => {
  const button = $("btn-refresh");
  button.disabled = true;
  button.textContent = "Refreshing…";
  try { await loadAll(); setMsg("Up to date."); }
  catch (error) { setMsg("Could not refresh: " + error.message); }
  finally { button.disabled = false; button.textContent = "Refresh"; }
});
$("btn-cancel-source-refresh").addEventListener("click", () => $("source-refresh-dialog").close());
$("btn-settings").addEventListener("click", () => {
  loadForge().catch((error) => setMsg(error.message));
  loadOpenClawSecureStatus().catch((error) => setMsg(error.message));
  loadCliSessions().catch(() => {});
  loadPrefs().catch(() => {});
  loadAiConfig().catch(() => {});
  if (matchMedia("(max-width: 760px)").matches) showSettingsIndex();
  else selectSettingsTab("preferences");
  $("mcp-url").value = location.origin + "/mcp";
  syncConnectCommands();
  $("settings-msg").textContent = "";
  const agentsMsg = $("connect-agents-msg");
  if (agentsMsg) agentsMsg.textContent = "";
  showScreen("settings");
  api("/health").then((health) => {
    $("app-version").textContent = health.version ? `v${health.version}` : "Version unavailable";
  }).catch(() => { $("app-version").textContent = "Version unavailable"; });
});
$("btn-mobile-settings")?.addEventListener("click", () => $("btn-settings").click());
$("btn-save-connect-agents")?.addEventListener("click", () =>
  saveConnectAgents().catch((e) => setMsg(e.message))
);
$("ca_all")?.addEventListener("change", () => {
  if ($("ca_all").checked) {
    if ($("ca_cursor")) $("ca_cursor").checked = true;
    if ($("ca_codex")) $("ca_codex").checked = true;
    if ($("ca_claude")) $("ca_claude").checked = true;
  }
  syncConnectCommands();
});
["ca_cursor", "ca_codex", "ca_claude"].forEach((id) => {
  $(id)?.addEventListener("change", () => {
    if (!$(id).checked && $("ca_all")) $("ca_all").checked = false;
    syncConnectCommands();
  });
});
$("cc_all")?.addEventListener("change", () => {
  const on = !!$("cc_all")?.checked;
  CONNECT_COMPANION_IDS.forEach((id) => {
    if ($(id)) $(id).checked = on;
  });
});
CONNECT_COMPANION_IDS.forEach((id) => {
  $(id)?.addEventListener("change", syncSelectAllCompanions);
});
$("btn-settings-index-back")?.addEventListener("click", showSettingsIndex);
document.querySelectorAll("[data-settings-tab]").forEach((tab) => {
  tab.addEventListener("click", () => selectSettingsTab(tab.dataset.settingsTab));
  tab.addEventListener("keydown", (event) => {
    const tabs = [...document.querySelectorAll("[data-settings-tab]")];
    let index = tabs.indexOf(tab);
    if (event.key === "ArrowDown" || event.key === "ArrowRight") index = (index + 1) % tabs.length;
    else if (event.key === "ArrowUp" || event.key === "ArrowLeft") index = (index + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") index = 0;
    else if (event.key === "End") index = tabs.length - 1;
    else return;
    event.preventDefault(); selectSettingsTab(tabs[index].dataset.settingsTab, true);
  });
});
$("btn-share-progress").addEventListener("click", openSharePreview);
$("btn-close-share").addEventListener("click", () => $("share-dialog").close());
$("share-dialog").addEventListener("close", () => { ++state.shareVersion; state.shareFile = null; });
$("btn-download-card").addEventListener("click", () => {
  try {
    const link = document.createElement("a");
    link.download = "progress-hub.png"; link.href = $("share-card").toDataURL("image/png");
    document.body.append(link); link.click(); link.remove();
    $("share-msg").textContent = "Download ready. Share it wherever you like.";
  } catch (_) { $("share-msg").textContent = "Could not download the card. You can copy the text below."; }
});
$("btn-copy-progress").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("share-text").value); $("share-msg").textContent = "Progress text copied."; }
  catch (_) { $("share-text").focus(); $("share-text").select(); $("share-msg").textContent = "Select and copy the text above."; }
});
$("btn-native-share").addEventListener("click", async () => {
  if (!state.shareFile) return;
  try { await navigator.share({ files: [state.shareFile], title: "My Progress Hub", text: $("share-text").value }); }
  catch (error) { if (error.name !== "AbortError") $("share-msg").textContent = "Sharing unavailable. Download the PNG or copy the text instead."; }
});
$("btn-copy-mcp").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("mcp-url").value); setMsg("MCP URL copied."); }
  catch (_) { $("mcp-url").focus(); $("mcp-url").select(); setMsg("Select and copy the MCP URL above."); }
});
$("btn-copy-install").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("install-cmd").value); setMsg("Install command copied."); }
  catch (_) { $("install-cmd").focus(); $("install-cmd").select(); setMsg("Select and copy the install command above."); }
});
$("btn-copy-install-win").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("install-cmd-win").value); setMsg("Windows install command copied."); }
  catch (_) { $("install-cmd-win").focus(); $("install-cmd-win").select(); setMsg("Select and copy the Windows install command above."); }
});
$("btn-allow-cli").addEventListener("click", () =>
  approveCliConnect($("cli-connect-code-input").value, "cli-connect-msg").catch((e) => {
    $("cli-connect-msg").textContent = e.message;
  })
);
$("btn-refresh-cli-sessions")?.addEventListener("click", () =>
  refreshCliSessionHealth().catch((e) => setMsg(e.message || String(e)))
);
$("cli-connect-dialog").querySelector("form").addEventListener("submit", (event) => {
  if (event.submitter && event.submitter.value === "cancel") return;
  event.preventDefault();
  approveCliConnect($("cli-connect-code-label").textContent, "cli-connect-dialog-msg")
    .then((result) => {
      if (result) $("cli-connect-dialog").close();
    })
    .catch((e) => {
      $("cli-connect-dialog-msg").textContent = e.message;
    });
});
$("btn-logout").addEventListener("click", () => logout());
$("login-form").addEventListener("submit", (e) =>
  handleLogin(e).catch((err) => {
    $("login-error").textContent = String(err.message || err);
  }).then(() => {
    if (!$("app-shell").hidden) offerPendingConnect();
  })
);
// Appearance has no Save button: the time zone saves as soon as it changes.
$("timezone").addEventListener("change", () => saveSettings());
bindClockOff();
$("btn-save-ai")?.addEventListener("click", () =>
  saveAiConfig().catch((e) => {
    const msg = $("ai-msg");
    if (msg) msg.textContent = e.message;
    else setMsg(String(e));
  })
);
$("btn-load-ai-models")?.addEventListener("click", () =>
  testAndLoadAiModels().catch((e) => {
    const msg = $("ai-msg");
    if (msg) msg.textContent = e.message;
    else setMsg(String(e));
  })
);
$("ai_base_url_preset")?.addEventListener("change", () => applyAiBaseUrlPreset());
$("ai_base_url")?.addEventListener("input", () => {
  syncAiBaseUrlPreset();
  syncAiLoadModelsButton();
});
$("ai_base_url")?.addEventListener("change", () => {
  syncAiBaseUrlPreset();
  syncAiLoadModelsButton();
});
$("btn-save-forge").addEventListener("click", () =>
  saveForge().catch((e) => setMsg(String(e)))
);
$("btn-add-forge-profile")?.addEventListener("click", () => addForgeProfile());
$("p_repo_url")?.addEventListener("change", () => {
  suggestProjectForgeConnection().catch(() => {});
});
$("p_repo_url")?.addEventListener("blur", () => {
  suggestProjectForgeConnection().catch(() => {});
});
$("p_org_norepo")?.addEventListener("change", () => {
  applyOrgNorepoUi({ preserveValues: false });
});
$("btn-save-openclaw").addEventListener("click", () =>
  saveOpenClaw().catch((e) => { $("openclaw-msg").textContent = e.message; })
);
$("btn-test-openclaw").addEventListener("click", () =>
  testOpenClaw().catch((e) => { $("openclaw-msg").textContent = e.message; })
);
$("btn-copy-oc-prompt")?.addEventListener("click", () =>
  copyOpenClawPrompt().catch((e) => { $("openclaw-msg").textContent = e.message; })
);
$("btn-oc-pair-start")?.addEventListener("click", () =>
  startOpenClawPair().catch((e) => { $("openclaw-msg").textContent = e.message; })
);
$("btn-oc-pair-approve")?.addEventListener("click", () =>
  approveOpenClawPair().catch((e) => { $("openclaw-msg").textContent = e.message; })
);
$("btn-oc-pair-cancel")?.addEventListener("click", () =>
  cancelOpenClawPair().catch((e) => { $("openclaw-msg").textContent = e.message; })
);
$("btn-sync-forge").addEventListener("click", () =>
  syncForge().catch((e) => setMsg(String(e)))
);
$("btn-scan-forge").addEventListener("click", () =>
  scanForgeImport().catch((e) => setMsg(String(e)))
);
$("btn-import-inbox").addEventListener("click", () =>
  importForgeInbox().catch((e) => setMsg(String(e)))
);
$("btn-export").addEventListener("click", () =>
  exportBackup().catch((e) => setMsg(String(e)))
);
$("btn-sample-load")?.addEventListener("click", () =>
  loadSampleData().catch((e) => setMsg(String(e)))
);
$("btn-sample-remove")?.addEventListener("click", () =>
  removeSampleData().catch((e) => setMsg(String(e)))
);
$("import-file").addEventListener("change", (e) => {
  const file = e.target.files && e.target.files[0];
  e.target.value = "";
  if (file) importBackup(file).catch((err) => setMsg(String(err)));
});
$("project-form").addEventListener("submit", (event) => {
  event.preventDefault();
  saveProject().catch((e) => setMsg(String(e)));
});
$("btn-close-project").addEventListener("click", () => $("project-dialog").close());
// Every dialog's X button closes it as a cancel; "cancel" never counts as a confirm.
document.addEventListener("click", (event) => {
  const button = event.target.closest?.("[data-dialog-close]");
  if (button) closeModal(button.closest("dialog"), "cancel");
});
$("btn-edit-project").addEventListener("click", () => openProjectDialog(state.detailCache));
$("btn-rewrite-all-scan")?.addEventListener("click", () =>
  rewriteAllProjectScanLines().catch((e) => setMsg(String(e)))
);
$("btn-rename-project").addEventListener("click", () => renameProject());
$("btn-delete-project").addEventListener("click", () => deleteProject());
$("btn-archive-project").addEventListener("click", () => archiveProject().catch((e) => setMsg(String(e))));
$("btn-sync-project")?.addEventListener("click", () =>
  syncProjectForge().catch((e) => setMsg(String(e)))
);
$("btn-restore-project").addEventListener("click", () => restoreProject().catch((e) => setMsg(String(e))));
$("btn-focus-mode").addEventListener("click", toggleFocusMode);
$("focus-minutes").addEventListener("change", () => {
  if (state.focusModeOn && state.focusState === "working") startFocusSession();
});
$("btn-new-reminder").addEventListener("click", openReminderDialog);
$("btn-cancel-reminder").addEventListener("click", () => $("reminder-dialog").close());
$("reminder-kind").addEventListener("change", toggleReminderDue);
$("reminder-form").addEventListener("submit", (e) => saveReminder(e).catch((err) => setMsg(String(err))));
function openNewProject() {
  const newProject = {
    title: "",
    slug: "",
    repo_url: "",
    workspace_paths: [],
    unregistered: true,
  };
  fillProjectForm(newProject);
  $("p_slug").readOnly = false;
  const orgEl = $("p_org_norepo");
  if (orgEl) orgEl.checked = false;
  applyOrgNorepoUi({ preserveValues: true });
  setMsg("Creating a new project.");
  $("project-dialog").showModal();
  $("p_title").focus();
}
$("btn-new-project").addEventListener("click", openNewProject);
$("btn-new-project-rail")?.addEventListener("click", openNewProject);

$("thread-search").addEventListener("input", () => scheduleSearch());
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => {
      t.classList.remove("active");
      t.setAttribute("aria-pressed", "false");
    });
    tab.classList.add("active");
    tab.setAttribute("aria-pressed", "true");
    state.currentView = tab.dataset.view;
    loadThreads().catch((e) => setMsg(String(e)));
  });
});

bindThemeControls();
bindCompletionCalendar();
wireProjectsDrawer();
$("rewards-enabled").checked = preferences.getItem("adhd_hub_rewards") === "true";
const savedGoal = preferences.getItem("adhd_hub_daily_goal") || "1";
$("daily-goal").value = ["1", "3", "5"].includes(savedGoal) ? savedGoal : "1";
$("rewards-enabled").addEventListener("change", saveRewardPreferences);
$("daily-goal").addEventListener("change", saveRewardPreferences);
document.querySelectorAll("[data-screen]").forEach((button) => {
  button.addEventListener("click", async () => {
    setMsg("");
    if (button.closest(".now-overview") && button.dataset.screen === "work") {
      state.projectFilter = null;
      state.tagFilter = null;
      state.currentView = "open";
      $("project-search").value = "";
      toggleProjectFilters(false);
      $("thread-search").value = "";
      document.querySelectorAll(".tab").forEach((tab) => {
        const active = tab.dataset.view === "open";
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-pressed", String(active));
      });
    }
    showScreen(button.dataset.screen);
    renderDriftBanner();
    try {
      if (state.activeScreen === "work") await selectProject(state.projectFilter);
      else if (state.activeScreen === "now") await loadChosenThread();
      else if (state.activeScreen === "progress") await loadOverview();
      else if (state.activeScreen === "backlog") await openBacklog({ projectSlug: state.projectFilter });
    } catch (error) { setMsg(error.message); }
  });
});
// "Turn them on in Settings" lands on the rewards switch itself.
$("rewards-off").querySelector("[data-screen]")?.addEventListener("click", () => {
  selectSettingsTab("preferences");
  $("rewards-enabled").focus();
});
updateFocusModeUi();
updateReturnDensityUi();
document.querySelectorAll("[data-return-density]").forEach((btn) => {
  btn.addEventListener("click", () => setReturnDensity(btn.getAttribute("data-return-density")));
});
$("btn-capture").addEventListener("click", () => {
  $("capture-error").textContent = "";
  $("capture-dialog").showModal();
  $("capture-summary").focus();
});
$("btn-cancel-capture").addEventListener("click", () => closeModal($("capture-dialog")));
$("btn-login-method").addEventListener("click", () => {
  setLoginMode(state.loginMode === "password" ? "token" : "password");
  $("login-token").value = "";
  $("login-error").textContent = "";
  $("login-token").focus();
});
$("btn-show-password").addEventListener("click", () => {
  const show = $("login-token").type === "password";
  $("login-token").type = show ? "text" : "password";
  $("btn-show-password").textContent = show ? "Hide" : "Show";
  $("btn-show-password").setAttribute("aria-pressed", String(show));
  $("btn-show-password").setAttribute("aria-label", `${show ? "Hide" : "Show"} ${state.loginMode === "password" ? "password" : "access token"}`);
});
$("btn-setup-password").addEventListener("click", openPasswordDialog);
$("btn-manage-password").addEventListener("click", openPasswordDialog);
$("password-form").addEventListener("submit", savePassword);
$("btn-cancel-password").addEventListener("click", () => $("password-dialog").close());
$("password-dialog").addEventListener("close", () => {
  $("password-form").reset();
  $("password-error").textContent = "";
});
$("quick-capture").addEventListener("submit", captureStep);
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  const openNotes = document.querySelector("details[data-notes][open]");
  if (!openNotes) return;
  if (document.querySelector("dialog[open]")) return;
  openNotes.open = false;
});
fillTimezoneSelect(state.currentTz);
registerPwaUpdates();
function requestedThreadId() {
  const params = new URLSearchParams(location.search);
  const id = (params.get("thread") || "").trim();
  if (!id || id.length > 200) return "";
  params.delete("thread");
  const query = params.toString();
  history.replaceState({}, "", location.pathname + (query ? `?${query}` : "") + location.hash);
  return id;
}

loadAuthStatus().then(() => tryAuth())
  .then(async (ok) => {
    if (!ok) return;
    await loadAll();
    refreshBacklogAvailability().catch(() => {});
    const threadId = requestedThreadId();
    if (threadId) await chooseThread(threadId);
    openShareCaptureIfRequested();
    startLiveInvalidation();
    refreshSyncHealth().catch(() => {});
  })
  .then(() => offerPendingConnect())
  .catch(() => showLogin("Could not reach your hub. Check your connection and try again."));

document.addEventListener("pointerdown", (event) => {
  document.querySelectorAll("details.overflow-menu[open], .focus-menu[open]").forEach((panel) => {
    if (!panel.contains(event.target)) panel.open = false;
  });
});
window.addEventListener("resize", () => {
  document.querySelectorAll("details.overflow-menu[open], .focus-menu[open]").forEach((panel) => {
    positionOverflowMenu(panel);
  });
});
