// sidepanel.js - Clean, Event-Driven UI for Jobhunt LinkedIn Assistant
// 2 tabs (Run & Settings), 1 primary Start button, zero polling lag.

const DEFAULT_BRIDGE = "http://127.0.0.1:8765";

const DEFAULT_QUERIES = [
  "business analyst",
  "data analyst",
  "associate business analyst",
  "product analyst",
  "bi analyst",
];

const DEFAULT_RUN_CONFIG = {
  mode: "auto_roles",
  queries: DEFAULT_QUERIES.join(", "),
  location: "India",
  dateRange: "Past 7 days",
  maxJobs: 40,
  maxJobs200Ready: true,
  delayMs: 2200,
  filterExperience: true,
  autoSubmit: true,
  enableRoleFilter: false,
  targetRoles: "Analyst, Business Analyst, Data Analyst, Product Analyst, BI Analyst, Consultant",
  dryRun: false,
  easyApplyOnly: false,
  entryLevelOnly: false,
  eaEasyApplyOnly: true,
  eaEntryLevelOnly: true,
  scanOnly: false,
  requireAnalystResponsibilities: false,
  eaConfigV2Ready: true,
  endpoint: DEFAULT_BRIDGE,
};

const DEFAULT_PROFILE = {
  firstName: "",
  lastName: "",
  fullName: "",
  email: "",
  phone: "",
  location: "",
  ctc: "",
  notice: "",
  linkedIn: "",
  portfolio: "",
  skills: "",
  currentCompany: "",
  currentTitle: "",
  college: "",
  degree: "",
  branch: "",
};

const DEFAULT_QA = [];

const DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b";
const RETIRED_NVIDIA_MODEL_MAP = {
  "nvidia/nemotron-3-nano-30b-a3b": "nvidia/nemotron-3.5-lightning-30b-a3b",
  "nvidia/nvidia-nemotron-nano-9b-v2": "nvidia/nemotron-3.5-bolt-e4b",
  "nvidia/llama-3.3-nemotron-super-49b-v1.5": "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "nvidia/nemotron-3-super-120b-a12b": "nvidia/nemotron-3.5-super-vl-120b-a12b",
};

const MAX_LOG_ENTRIES = 120;

const el = {
  bridgePill: document.getElementById("bridgePill"),
  statusPill: document.getElementById("statusPill"),
  statusBanner: document.getElementById("statusBanner"),
  settingsBanner: document.getElementById("settingsBanner"),

  scopeAutoBtn: document.getElementById("scopeAutoBtn"),
  scopeCurrentBtn: document.getElementById("scopeCurrentBtn"),
  scopeSummaryText: document.getElementById("scopeSummaryText"),
  boundTabBadge: document.getElementById("boundTabBadge"),
  btnGoSettings: document.getElementById("btnGoSettings"),

  eaBanner: document.getElementById("eaBanner"),
  btnStartEasyApply: document.getElementById("btnStartEasyApply"),
  eaRunControlsRow: document.getElementById("eaRunControlsRow"),
  eaPause: document.getElementById("eaPause"),
  eaResume: document.getElementById("eaResume"),
  eaStop: document.getElementById("eaStop"),
  eaProgressText: document.getElementById("eaProgressText"),
  cfgEasyApplyOnly: document.getElementById("cfgEasyApplyOnly"),
  cfgEntryLevelOnly: document.getElementById("cfgEntryLevelOnly"),
  cfgScanOnly: document.getElementById("cfgScanOnly"),
  cfgRequireAnalyst: document.getElementById("cfgRequireAnalyst"),
  statEaEligible: document.getElementById("statEaEligible"),
  statEaNewApplied: document.getElementById("statEaNewApplied"),
  statEaAlreadyApplied: document.getElementById("statEaAlreadyApplied"),
  statEaReview: document.getElementById("statEaReview"),
  eaStatScanned: document.getElementById("eaStatScanned"),
  eaStatSkipped: document.getElementById("eaStatSkipped"),
  eaStatIssues: document.getElementById("eaStatIssues"),
  eaHistoryList: document.getElementById("eaHistoryList"),

  btnStartUnified: document.getElementById("btnStartUnified"),
  runControlsRow: document.getElementById("runControlsRow"),
  btnPause: document.getElementById("btnPause"),
  btnResume: document.getElementById("btnResume"),
  btnStop: document.getElementById("btnStop"),
  btnApplyCurrent: document.getElementById("btnApplyCurrent"),
  btnDiagnose: document.getElementById("btnDiagnose"),

  runPhase: document.getElementById("runPhase"),
  progressFill: document.getElementById("progressFill"),
  progressText: document.getElementById("progressText"),
  statScanned: document.getElementById("statScanned"),
  statApplied: document.getElementById("statApplied"),
  statEaFailed: document.getElementById("statEaFailed"),
  statSavedExt: document.getElementById("statSavedExt"),
  statSkipped: document.getElementById("statSkipped"),
  statDupes: document.getElementById("statDupes"),
  pendingSyncText: document.getElementById("pendingSyncText"),
  runHistoryList: document.getElementById("runHistoryList"),

  logBox: document.getElementById("logBox"),
  btnClearLog: document.getElementById("btnClearLog"),
  oppCount: document.getElementById("oppCount"),
  oppList: document.getElementById("oppList"),
  btnRetrySync: document.getElementById("btnRetrySync"),
  btnExportJsonl: document.getElementById("btnExportJsonl"),
  btnClearOpps: document.getElementById("btnClearOpps"),

  // Settings
  btnLoadWorkspaceQueries: document.getElementById("btnLoadWorkspaceQueries"),
  cfgQueries: document.getElementById("cfgQueries"),
  cfgLocation: document.getElementById("cfgLocation"),
  cfgDateRange: document.getElementById("cfgDateRange"),
  cfgMaxJobs: document.getElementById("cfgMaxJobs"),
  cfgDelay: document.getElementById("cfgDelay"),
  cfgFilterExperience: document.getElementById("cfgFilterExperience"),
  cfgAutoSubmit: document.getElementById("cfgAutoSubmit"),
  cfgEnableRoleFilter: document.getElementById("cfgEnableRoleFilter"),
  roleFilterWrap: document.getElementById("roleFilterWrap"),
  cfgTargetRoles: document.getElementById("cfgTargetRoles"),
  cfgDryRun: document.getElementById("cfgDryRun"),

  resumeSearch: document.getElementById("resumeSearch"),
  resumeSelect: document.getElementById("resumeSelect"),
  resumeCount: document.getElementById("resumeCount"),
  nvidiaKey: document.getElementById("nvidiaKey"),
  nvidiaModel: document.getElementById("nvidiaModel"),
  customInstructions: document.getElementById("customInstructions"),

  profFirst: document.getElementById("profFirst"),
  profLast: document.getElementById("profLast"),
  profEmail: document.getElementById("profEmail"),
  profPhone: document.getElementById("profPhone"),
  profLocation: document.getElementById("profLocation"),
  profCtc: document.getElementById("profCtc"),
  profNotice: document.getElementById("profNotice"),
  profLinkedIn: document.getElementById("profLinkedIn"),
  profPortfolio: document.getElementById("profPortfolio"),
  profSkills: document.getElementById("profSkills"),
  cfgEndpoint: document.getElementById("cfgEndpoint"),
  btnSaveSettings: document.getElementById("btnSaveSettings"),

  btnExportLinkedInData: document.getElementById("btnExportLinkedInData"),
  btnSyncBridgeAnswers: document.getElementById("btnSyncBridgeAnswers"),
  newQaQ: document.getElementById("newQaQ"),
  newQaA: document.getElementById("newQaA"),
  btnAddQa: document.getElementById("btnAddQa"),
  qaList: document.getElementById("qaList"),
  qaCount: document.getElementById("qaCount"),
};

let runConfig = { ...DEFAULT_RUN_CONFIG };
let userProfile = { ...DEFAULT_PROFILE };
let qaMemory = [...DEFAULT_QA];
let currentOpportunities = [];
let allResumes = [];
let resumesLoaded = false;
let resumeFilterTimer = null;
let lastOppHash = "";
let pendingSyncCount = 0;
let wasBridgeOnline = false;
let unifiedStartPending = false;
let easyApplyStartPending = false;
let unifiedRunActive = false;
let settingsPopulated = false;

function esc(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

// Validate URL to only allow safe schemes (http/https) and block unsafe ones
function isSafeUrl(url) {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    // Only allow http/https schemes; block javascript:, data:, mailto:, etc.
    if (!/^https?:$/i.test(parsed.protocol)) return false;
    return true;
  } catch (e) {
    return false;
  }
}

function resolveNvidiaModel(model) {
  const m = String(model || "").trim();
  return RETIRED_NVIDIA_MODEL_MAP[m] || m || DEFAULT_NVIDIA_MODEL;
}

function showBanner(targetEl, msg, kind = "info") {
  if (!targetEl) return;
  if (!msg) {
    targetEl.textContent = "";
    targetEl.className = "banner";
    return;
  }
  targetEl.textContent = msg;
  targetEl.className = `banner show ${kind}`;
}

function appendLog(text, level = "info", ts = null) {
  if (!text || !el.logBox) return;
  const div = document.createElement("div");
  div.className = `log-entry ${level}`;
  const time = new Date(ts || Date.now()).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  div.textContent = `[${time}] ${text}`;
  el.logBox.appendChild(div);
  while (el.logBox.children.length > MAX_LOG_ENTRIES) {
    el.logBox.removeChild(el.logBox.firstElementChild);
  }
  el.logBox.scrollTop = el.logBox.scrollHeight;
}

function renderRunHistory(history = []) {
  const targets = [el.runHistoryList, el.eaHistoryList].filter(Boolean);
  if (!targets.length) return;
  const items = Array.isArray(history) ? history : [];
  const html = !items.length
    ? `<div class="hint" style="text-align:center; padding:8px;">No recorded runs yet.</div>`
    : items.slice(0, 10).map((r) => {
        const s = r.stats || {};
        const when = r.startedAt ? new Date(r.startedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
        const label = r.mode === "current_job"
          ? (r.current || "Open Job")
          : r.mode === "current_page"
            ? "Current Tab"
            : `${(r.queries || []).slice(0, 2).join(", ")}${(r.queries || []).length > 2 ? "…" : ""}`;
        const tagCls = r.phase === "done" ? "applied" : (r.phase === "error" || r.phase === "cancelled" ? "issue" : "ext");
        return `<div class="opp-item">
          <div style="display:flex; justify-content:space-between; gap:6px; align-items:center;">
            <strong style="color:#fff; font-size:11px;">${esc(label || "LinkedIn Scan")}</strong>
            <span class="tag ${tagCls}">${esc(r.phase || "idle")}</span>
          </div>
          <div class="hint" style="margin-top:3px;">${when ? `${esc(when)} · ` : ""}Scanned ${Number(s.scanned || 0)} · Eligible ${Number(s.eligible || 0)} · Applied ${Number(s.applied || 0)} · Prev Applied ${Number(s.alreadyApplied || 0)}</div>
          <div class="hint" style="margin-top:2px;">Needs Review ${Number(s.review || 0)} · Issues ${Number(s.eaFailed || 0)} · Ext ${Number(s.savedExternal || 0)} · Skipped ${Number(s.skipped || 0)}</div>
        </div>`;
      }).join("");
  for (const target of targets) {
    target.innerHTML = html;
  }
}

function switchTab(tabId) {
  document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.id === tabId));
  if (tabId === "tab-settings" && !resumesLoaded) {
    loadResumeCatalog();
  }
}

function parsedQueries() {
  return String(runConfig.queries || "")
    .split(/[,\n]+/)
    .map((q) => q.trim())
    .filter(Boolean);
}

function updateScopeUI() {
  const isAuto = runConfig.mode !== "current_page";
  el.scopeAutoBtn.classList.toggle("active", isAuto);
  el.scopeCurrentBtn.classList.toggle("active", !isAuto);
  const queries = parsedQueries();
  const perQuery = Number(runConfig.maxJobs || 40);
  el.scopeSummaryText.textContent = isAuto
    ? `${queries.length} role(s) · up to ${queries.length * perQuery} jobs · ${runConfig.location || "India"}`
    : `Current LinkedIn tab (up to ${perQuery} jobs)`;
}

function renderRunState(run) {
  const running = Boolean(run && run.running);
  unifiedRunActive = running;
  const paused = Boolean(run && run.paused);
  const phase = run?.phase || "idle";

  el.btnStartUnified.style.display = running ? "none" : "inline-flex";
  el.btnStartUnified.disabled = running || unifiedStartPending;
  el.runControlsRow.style.display = running ? "flex" : "none";
  el.btnPause.style.display = running && !paused ? "inline-flex" : "none";
  el.btnResume.style.display = running && paused ? "inline-flex" : "none";
  el.btnApplyCurrent.disabled = running;
  el.btnStartEasyApply.style.display = running ? "none" : "inline-flex";
  el.btnStartEasyApply.disabled = running || easyApplyStartPending;
  el.eaRunControlsRow.style.display = running ? "flex" : "none";
  el.eaPause.style.display = running && !paused ? "inline-flex" : "none";
  el.eaResume.style.display = running && paused ? "inline-flex" : "none";

  if (running) {
    el.statusPill.textContent = paused ? "Paused" : "Running";
    el.statusPill.className = `pill ${paused ? "paused" : "running"}`;
  } else {
    el.statusPill.textContent = phase === "done" ? "Done" : "Idle";
    el.statusPill.className = "pill";
  }

  el.runPhase.textContent = phase;
  el.progressText.textContent = run?.current || "Ready. Open LinkedIn Jobs and click Start.";
  el.eaProgressText.textContent = run?.current || "Ready. Open LinkedIn Jobs and click Start Easy Apply Scan.";
  el.boundTabBadge.textContent = run?.boundTabId && running ? `Tab #${run.boundTabId}` : "";

  const stats = run?.stats || {};
  el.statScanned.textContent = Number(stats.scanned || 0);
  el.statApplied.textContent = Number(stats.applied || 0);
  el.statEaFailed.textContent = Number(stats.eaFailed || 0);
  el.statSavedExt.textContent = Number(stats.savedExternal || 0);
  el.statSkipped.textContent = Number(stats.skipped || 0);
  el.statDupes.textContent = Number(stats.duplicates || 0);
  el.statEaEligible.textContent = Number(stats.eligible || 0);
  el.statEaNewApplied.textContent = Number(stats.newApplied || 0);
  el.statEaAlreadyApplied.textContent = Number(stats.alreadyApplied || 0);
  el.statEaReview.textContent = Number(stats.review || 0);
  el.eaStatScanned.textContent = Number(stats.scanned || 0);
  el.eaStatSkipped.textContent = Number(stats.skipped || 0);
  el.eaStatIssues.textContent = Number(stats.eaFailed || 0);

  const totalTarget = Math.max(1, Number(runConfig.maxJobs || 40) * (run?.mode === "auto_roles" ? Math.max(1, run?.queries?.length || 1) : 1));
  let pct = 0;
  if (phase === "done") pct = 100;
  else if (phase === "syncing") pct = 95;
  else if (running) pct = Math.min(92, Math.round((Number(stats.scanned || 0) / totalTarget) * 100));
  el.progressFill.style.width = `${pct}%`;
}

function updatePendingCount(count) {
  const n = Number(count || 0);
  pendingSyncCount = n;
  if (n > 0) {
    el.pendingSyncText.textContent = `Queued offline: ${n}`;
    el.btnRetrySync.style.display = "inline";
  } else {
    el.pendingSyncText.textContent = "";
    el.btnRetrySync.style.display = "none";
  }
}

function renderOpportunities(list = []) {
  currentOpportunities = Array.isArray(list) ? list : [];
  const hash = JSON.stringify(currentOpportunities.slice(0, 40).map((o) => `${o.id}|${o.status}|${o.reason || ""}`));
  if (hash === lastOppHash) return;
  lastOppHash = hash;

  el.oppCount.textContent = String(currentOpportunities.length);
  if (!currentOpportunities.length) {
    el.oppList.innerHTML = `<div class="hint" style="text-align:center; padding:8px;">No processed jobs yet.</div>`;
    return;
  }
  el.oppList.innerHTML = currentOpportunities.slice(0, 40).map((o) => {
    const isApplied = o.status === "APPLIED";
    const isEligible = o.status === "ELIGIBLE_SCAN_ONLY";
    const isScanError = o.status === "SCAN_ERROR";
    const isIssue = !isApplied && !isEligible && (isScanError || o.status === "EASY_APPLY_ISSUE" || o.easyApply);
    const cls = isApplied ? "applied" : (isIssue ? "issue" : "");
    const badge = isApplied
      ? `<span class="tag applied">✅ Applied</span>`
      : isEligible
        ? `<span class="tag ext">🎯 Eligible</span>`
        : isScanError
          ? `<span class="tag issue">⚠️ Skipped (Error)</span>`
          : isIssue
            ? `<span class="tag issue">⚠️ EA Issue</span>`
            : `<span class="tag ext">📌 External</span>`;
    return `<div class="opp-item ${cls}">
      <div style="display:flex; justify-content:space-between; gap:6px; align-items:flex-start;">
        <div style="min-width:0;">
          <strong style="color:#fff;">${esc(o.title)}</strong>
          <div class="hint">${esc(o.company)} · ${esc(o.location || "India")}</div>
        </div>
        ${badge}
      </div>
      ${o.reason ? `<div style="margin-top:4px; color:#fca5a5; font-size:10.5px;">${esc(o.reason)}</div>` : ""}
      ${o.url && isSafeUrl(o.url) ? `<div style="margin-top:4px;"><a href="${o.url}" target="_blank" style="color:var(--sky); font-size:10.5px;">Open Job ↗</a></div>` : o.url ? `<div style="margin-top:4px;">${esc(o.url)}</div>` : ""}
    </div>`;
  }).join("");
}

function renderQaMemory() {
  el.qaCount.textContent = String(qaMemory.length);
  el.qaList.innerHTML = qaMemory.map((item, idx) => `
    <div class="qa-row">
      <div style="min-width:0; flex:1;">
        <div style="color:#93c5fd; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(item.question)}</div>
        <div style="color:var(--text);">${esc(item.answer)}</div>
      </div>
      <button data-qa-del="${idx}" class="btn btn-secondary btn-sm" type="button" style="padding:2px 6px;">✕</button>
    </div>
  `).join("");
  el.qaList.querySelectorAll("[data-qa-del]").forEach((b) => {
    b.addEventListener("click", async () => {
      qaMemory.splice(Number(b.dataset.qaDel), 1);
      await chrome.storage.local.set({ qaMemory });
      renderQaMemory();
    });
  });
}

function populateSettingsUI() {
  el.cfgQueries.value = runConfig.queries || DEFAULT_QUERIES.join(", ");
  el.cfgLocation.value = runConfig.location || "India";
  el.cfgDateRange.value = runConfig.dateRange || "Past 7 days";
  el.cfgMaxJobs.value = runConfig.maxJobs || 40;
  el.cfgDelay.value = String(runConfig.delayMs || 2200);
  el.cfgFilterExperience.checked = runConfig.filterExperience !== false;
  el.cfgAutoSubmit.checked = runConfig.autoSubmit !== false;
  el.cfgEnableRoleFilter.checked = Boolean(runConfig.enableRoleFilter);
  el.roleFilterWrap.style.display = el.cfgEnableRoleFilter.checked ? "flex" : "none";
  el.cfgTargetRoles.value = runConfig.targetRoles || DEFAULT_RUN_CONFIG.targetRoles;
  el.cfgDryRun.checked = Boolean(runConfig.dryRun);
  el.cfgEndpoint.value = runConfig.endpoint || DEFAULT_BRIDGE;
  el.cfgEasyApplyOnly.checked = runConfig.eaEasyApplyOnly !== false;
  el.cfgEntryLevelOnly.checked = runConfig.eaEntryLevelOnly !== false;
  el.cfgScanOnly.checked = Boolean(runConfig.scanOnly);
  el.cfgRequireAnalyst.checked = Boolean(runConfig.requireAnalystResponsibilities);

  el.profFirst.value = userProfile.firstName || "";
  el.profLast.value = userProfile.lastName || "";
  el.profEmail.value = userProfile.email || "";
  el.profPhone.value = userProfile.phone || "";
  el.profLocation.value = userProfile.location || "";
  el.profCtc.value = userProfile.ctc || "";
  el.profNotice.value = userProfile.notice || "";
  el.profLinkedIn.value = userProfile.linkedIn || "";
  el.profPortfolio.value = userProfile.portfolio || "";
  el.profSkills.value = userProfile.skills || "";
  settingsPopulated = true;
  updateScopeUI();
}

function syncUserProfileFromUI() {
  if (!settingsPopulated) return userProfile;
  const firstName = (el.profFirst?.value || "").trim();
  const lastName = (el.profLast?.value || "").trim();
  userProfile = {
    ...userProfile,
    firstName,
    lastName,
    fullName: `${firstName} ${lastName}`.trim(),
    email: (el.profEmail?.value || "").trim(),
    phone: (el.profPhone?.value || "").trim(),
    location: (el.profLocation?.value || "").trim(),
    ctc: (el.profCtc?.value || "").trim(),
    notice: (el.profNotice?.value || "").trim(),
    linkedIn: (el.profLinkedIn?.value || "").trim(),
    portfolio: (el.profPortfolio?.value || "").trim(),
    skills: (el.profSkills?.value || "").trim(),
  };
  return userProfile;
}

async function persistProfileAndAiFromUI() {
  if (!settingsPopulated) return;
  syncUserProfileFromUI();
  await chrome.storage.local.set({
    userProfile,
    nvidiaApiKey: (el.nvidiaKey?.value || "").trim(),
    nvidiaModel: resolveNvidiaModel(el.nvidiaModel?.value),
    liCustomInstructions: (el.customInstructions?.value || "").trim(),
  });
}

async function persistRunConfigFromUI() {
  runConfig = {
    ...runConfig,
    queries: el.cfgQueries.value.trim() || DEFAULT_QUERIES.join(", "),
    location: el.cfgLocation.value.trim() || "India",
    dateRange: el.cfgDateRange.value || "Past 7 days",
    maxJobs: Math.max(1, Math.min(200, parseInt(el.cfgMaxJobs.value || "40", 10))),
    maxJobs200Ready: true,
    delayMs: Math.max(800, parseInt(el.cfgDelay.value || "2200", 10)),
    filterExperience: el.cfgFilterExperience.checked,
    autoSubmit: el.cfgAutoSubmit.checked,
    eaEasyApplyOnly: el.cfgEasyApplyOnly.checked,
    eaEntryLevelOnly: el.cfgEntryLevelOnly.checked,
    scanOnly: el.cfgScanOnly.checked,
    requireAnalystResponsibilities: el.cfgRequireAnalyst.checked,
    eaConfigV2Ready: true,
    enableRoleFilter: el.cfgEnableRoleFilter.checked,
    targetRoles: el.cfgTargetRoles.value.trim(),
    dryRun: el.cfgDryRun.checked,
    endpoint: el.cfgEndpoint.value.trim() || DEFAULT_BRIDGE,
  };
  updateScopeUI();
  await chrome.storage.local.set({
    liRunConfig: runConfig,
    liSearchSettings: { endpoint: runConfig.endpoint, dryRun: runConfig.dryRun },
  });
}

function baseUrl() {
  let v = String(runConfig.endpoint || DEFAULT_BRIDGE).trim();
  if (!/^https?:\/\//i.test(v)) v = "http://" + v;
  return v.replace(/\/+$/, "");
}

async function fetchWithTimeout(url, timeoutMs = 3000) {
  const ctrl = new AbortController();
  const t = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetch(url, { signal: ctrl.signal });
  } finally {
    clearTimeout(t);
  }
}

async function checkBridgeStatus() {
  const base = baseUrl();
  el.bridgePill.href = `${base}/report`;
  try {
    const r = await fetchWithTimeout(`${base}/api/status`, 8000);
    if (r.ok) {
      const data = await r.json();
      const caps = Array.isArray(data.capabilities) ? data.capabilities : [];
      if (!caps.includes("easy_apply_outcome")) {
        wasBridgeOnline = false;
        el.bridgePill.textContent = "Bridge Outdated";
        el.bridgePill.className = "pill offline";
        showBanner(el.statusBanner, "Running bridge server is outdated (missing Easy Apply report route). Restart start_sync_server.bat.", "warn");
        return false;
      }
      el.bridgePill.textContent = data.ready === false ? "Bridge Warming" : `Bridge (${data.resumes_total || 0} PDFs)`;
      el.bridgePill.className = "pill online";
      if ((!wasBridgeOnline || pendingSyncCount > 0) && data.ready !== false) {
        wasBridgeOnline = true;
        chrome.runtime.sendMessage({ type: "FLUSH_PENDING_SYNCS" }).then((res) => {
          if (res) updatePendingCount(res.remaining || 0);
        }).catch(() => {});
      } else {
        wasBridgeOnline = true;
      }
      return true;
    }
  } catch (e) {}
  wasBridgeOnline = false;
  el.bridgePill.textContent = "Bridge Off";
  el.bridgePill.className = "pill offline";
  return false;
}

function renderResumeOptions(filter = "", selectedVal = "auto") {
  const q = filter.trim().toLowerCase();
  const filtered = allResumes.filter((r) =>
    !q || r.filename.toLowerCase().includes(q) || (r.company || "").toLowerCase().includes(q) || (r.role || "").toLowerCase().includes(q)
  );
  const current = selectedVal || el.resumeSelect.value || "auto";
  const opts = [`<option value="auto">✨ Auto-Match Best PDF (${allResumes.length} PDFs)</option>`];
  for (const r of filtered.slice(0, 200)) {
    const label = r.company && r.role ? `[${r.kind}] ${r.company} — ${r.role}` : `[${r.kind}] ${r.filename}`;
    opts.push(`<option value="${esc(r.filename)}" ${current === r.filename ? "selected" : ""}>${esc(label)}</option>`);
  }
  el.resumeSelect.innerHTML = opts.join("");
  if (current !== "auto") el.resumeSelect.value = current;
}

async function loadResumeCatalog() {
  resumesLoaded = true;
  const stored = await chrome.storage.local.get(["preferredResumeFilename"]);
  const saved = stored.preferredResumeFilename || "auto";
  try {
    const r = await fetchWithTimeout(`${baseUrl()}/api/resumes?limit=900`, 3500);
    if (!r.ok) return;
    const data = await r.json();
    allResumes = data.resumes || [];
    el.resumeCount.textContent = `${data.tailored_count || 0} tailored + ${data.base_count || 0} base`;
    renderResumeOptions(el.resumeSearch.value || "", saved);
  } catch (e) {
    resumesLoaded = false;
  }
}

async function syncWorkspaceDefaults({ overwriteQueries = false } = {}) {
  try {
    const res = await chrome.runtime.sendMessage({ type: "GET_RECEIVER_SETTINGS" });
    if (!res || !res.ok || !res.data?.defaults) return false;
    const defs = res.data.defaults;
    if (Array.isArray(defs.default_queries) && defs.default_queries.length) {
      if (overwriteQueries || !runConfig.queriesCustomized) {
        runConfig.queries = defs.default_queries.join(", ");
        el.cfgQueries.value = runConfig.queries;
        updateScopeUI();
        await chrome.storage.local.set({ liRunConfig: runConfig });
      }
    }
    return true;
  } catch (e) {
    return false;
  }
}

async function syncAnswersFromBridge() {
  try {
    const r = await fetchWithTimeout(`${baseUrl()}/api/feed?limit=1`, 4000);
    if (!r.ok) {
      showBanner(el.settingsBanner, "Bridge offline on 127.0.0.1:8765.", "warn");
      return;
    }
    const data = await r.json();
    const bridgeAnswers = Array.isArray(data.answers) ? data.answers : [];
    let added = 0;
    for (const a of bridgeAnswers) {
      const phrases = Array.isArray(a.question_contains) ? a.question_contains.filter(Boolean) : [];
      const q = phrases[0] || a.question;
      const ans = a.answer;
      if (!q || !ans) continue;
      if (!qaMemory.some((x) => x.question.toLowerCase() === String(q).toLowerCase())) {
        qaMemory.push({ id: `br-${Date.now()}-${added}`, question: String(q), phrases, answer: String(ans) });
        added++;
      }
    }
    await chrome.storage.local.set({ qaMemory });
    renderQaMemory();
    showBanner(el.settingsBanner, `Loaded ${added} answer(s) from apply_answers.json.`, "ok");
  } catch (e) {
    showBanner(el.settingsBanner, `Could not load Q&A: ${e.message}`, "warn");
  }
}

async function startUnifiedRun() {
  if (unifiedStartPending) return;
  unifiedStartPending = true;
  el.btnStartUnified.disabled = true;
  try {
    await startUnifiedRunRequest();
  } finally {
    unifiedStartPending = false;
    el.btnStartUnified.disabled = el.runControlsRow.style.display === "flex";
  }
}

async function startUnifiedRunRequest() {
  await persistProfileAndAiFromUI();
  if (!userProfile.firstName || !userProfile.lastName || !userProfile.email || !userProfile.phone) {
    showBanner(el.statusBanner, "Please complete your profile (name, email, phone) in Settings before starting.", "error");
    return;
  }
  showBanner(el.statusBanner, "");
  await persistRunConfigFromUI();
  const queries = parsedQueries();
  if (runConfig.mode !== "current_page" && !queries.length) {
    showBanner(el.statusBanner, "Add at least one search query in Settings.", "error");
    return;
  }
  const bridgeOnline = await checkBridgeStatus();
  if (!bridgeOnline) {
    showBanner(el.statusBanner, "Bridge server is offline — jobs will queue locally until you run start_sync_server.bat.", "warn");
  }

  appendLog(
    runConfig.mode === "current_page"
      ? "Starting Unified Scan & Easy Apply on current LinkedIn tab..."
      : `Starting Unified Search & Easy Apply across ${queries.length} role(s)...`,
    "info"
  );

  let res;
  try {
    res = await chrome.runtime.sendMessage({
      type: "START_UNIFIED_RUN",
      queries,
      config: {
        ...runConfig,
        easyApplyOnly: false,
        entryLevelOnly: false,
        scanOnly: false,
        requireAnalystResponsibilities: false,
      },
      userProfile,
      qaMemory,
    });
  } catch (err) {
    const msg = err?.message || "Extension background worker unavailable.";
    showBanner(el.statusBanner, msg, "error");
    appendLog(`Start failed: ${msg}`, "error");
    return;
  }

  if (!res || !res.ok) {
    showBanner(el.statusBanner, res?.error || "Failed to start run.", "error");
    appendLog(`Start failed: ${res?.error || "Unknown error"}`, "error");
    return;
  }
  renderRunState(res.run);
}

async function startEasyApplyRun() {
  if (easyApplyStartPending) return;
  easyApplyStartPending = true;
  el.btnStartEasyApply.disabled = true;
  try {
    await startEasyApplyRunRequest();
  } finally {
    easyApplyStartPending = false;
    el.btnStartEasyApply.disabled = el.eaRunControlsRow.style.display === "flex";
  }
}

async function startEasyApplyRunRequest() {
  await persistProfileAndAiFromUI();
  if (!userProfile.firstName || !userProfile.lastName || !userProfile.email || !userProfile.phone) {
    showBanner(el.eaBanner, "Please complete your profile (name, email, phone) in Settings before starting.", "error");
    return;
  }
  showBanner(el.eaBanner, "");
  await persistRunConfigFromUI();
  const queries = parsedQueries();
  if (!queries.length) {
    showBanner(el.eaBanner, "Add at least one search query in Settings.", "error");
    return;
  }
  const bridgeOnline = await checkBridgeStatus();
  if (!bridgeOnline) {
    showBanner(el.eaBanner, "Bridge server is offline — jobs will queue locally until you run start_sync_server.bat.", "warn");
  }
  appendLog("Starting Easy Apply scan...", "info");
  try {
    const res = await chrome.runtime.sendMessage({
      type: "START_UNIFIED_RUN",
      queries,
      config: {
        ...runConfig,
        mode: "auto_roles",
        easyApplyOnly: el.cfgEasyApplyOnly.checked,
        entryLevelOnly: el.cfgEntryLevelOnly.checked,
        scanOnly: el.cfgScanOnly.checked,
        requireAnalystResponsibilities: el.cfgRequireAnalyst.checked,
      },
      userProfile,
      qaMemory,
    });
    if (!res || !res.ok) {
      showBanner(el.eaBanner, res?.error || "Failed to start Easy Apply run.", "error");
      appendLog(`Easy Apply start failed: ${res?.error || "Unknown error"}`, "error");
      return;
    }
    renderRunState(res.run);
  } catch (err) {
    const msg = err?.message || "Extension background worker unavailable.";
    showBanner(el.eaBanner, msg, "error");
    appendLog(`Easy Apply start failed: ${msg}`, "error");
  }
}

async function applyCurrentJob() {
  await persistProfileAndAiFromUI();
  if (!userProfile.firstName || !userProfile.lastName || !userProfile.email || !userProfile.phone) {
    showBanner(el.statusBanner, "Please complete your profile (name, email, phone) in Settings before applying.", "error");
    return;
  }
  showBanner(el.statusBanner, "");
  await persistRunConfigFromUI();
  appendLog("Applying to currently opened LinkedIn job...", "info");
  try {
    const res = await chrome.runtime.sendMessage({
      type: "APPLY_CURRENT_JOB",
      payload: { config: runConfig, userProfile, qaMemory },
    });
    if (!res || !res.ok) {
      showBanner(el.statusBanner, res?.error || "Could not reach LinkedIn tab.", "error");
      appendLog(`Failed: ${res?.error || "No response"}`, "error");
    }
  } catch (err) {
    const msg = err?.message || "Extension background worker unavailable.";
    showBanner(el.statusBanner, msg, "error");
    appendLog(`Failed: ${msg}`, "error");
  }
}

function attachHandlers() {
  document.querySelectorAll(".tab-btn").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });
  el.btnGoSettings.addEventListener("click", () => switchTab("tab-settings"));

  el.scopeAutoBtn.addEventListener("click", async () => {
    runConfig.mode = "auto_roles";
    updateScopeUI();
    await chrome.storage.local.set({ liRunConfig: runConfig });
  });
  el.scopeCurrentBtn.addEventListener("click", async () => {
    runConfig.mode = "current_page";
    updateScopeUI();
    await chrome.storage.local.set({ liRunConfig: runConfig });
  });

  el.btnStartUnified.addEventListener("click", startUnifiedRun);
  el.btnPause.addEventListener("click", async () => {
    try {
      const res = await chrome.runtime.sendMessage({ type: "PAUSE_UNIFIED_RUN" });
      if (res?.run) renderRunState(res.run);
    } catch (e) {
      appendLog(`Pause failed: ${e?.message || e}`, "error");
    }
  });
  el.eaPause.addEventListener("click", () => el.btnPause.click());
  el.btnResume.addEventListener("click", async () => {
    try {
      const res = await chrome.runtime.sendMessage({ type: "RESUME_UNIFIED_RUN" });
      if (res?.run) renderRunState(res.run);
    } catch (e) {
      appendLog(`Resume failed: ${e?.message || e}`, "error");
    }
  });
  el.eaResume.addEventListener("click", () => el.btnResume.click());
  el.btnStop.addEventListener("click", async () => {
    el.btnStop.disabled = true;
    el.eaStop.disabled = true;
    try {
      await chrome.runtime.sendMessage({ type: "STOP_UNIFIED_RUN" });
      const st = await chrome.runtime.sendMessage({ type: "GET_UNIFIED_STATE" });
      renderRunState(st?.run || null);
      if (Array.isArray(st?.runHistory)) renderRunHistory(st.runHistory);
    } catch (e) {
      appendLog(`Stop failed: ${e?.message || e}`, "error");
    } finally {
      el.btnStop.disabled = false;
      el.eaStop.disabled = false;
    }
  });
  el.eaStop.addEventListener("click", () => el.btnStop.click());

  el.btnApplyCurrent.addEventListener("click", applyCurrentJob);
  el.btnDiagnose.addEventListener("click", async () => {
    appendLog("Inspecting LinkedIn page DOM...", "info");
    try {
      const res = await chrome.runtime.sendMessage({ type: "DIAGNOSE_PAGE" });
      if (!res?.ok) {
        appendLog(`Scan failed: ${res?.error || "Open LinkedIn Jobs first"}`, "error");
        return;
      }
      const d = res.diagnosis || {};
      appendLog(`TwoPane=${d.twoPane} | Cards=${d.cardCount} | NextPage=${d.nextPageFound} | Role="${d.title || "-"}" | EasyApply=${d.easyApplyFound} | Modal=${d.modalOpen}`, "info");
      if (d.domSummary) appendLog(`[DOM Diag] ${d.domSummary}`, "info");
    } catch (e) {
      appendLog(`Scan failed: ${e?.message || e}`, "error");
    }
  });

  el.btnClearLog.addEventListener("click", () => {
    el.logBox.innerHTML = `<div class="log-entry info">Log cleared.</div>`;
    chrome.runtime.sendMessage({ type: "CLEAR_RUN_LOGS" }).catch(() => {});
  });

  el.btnRetrySync.addEventListener("click", async () => {
    try {
      const res = await chrome.runtime.sendMessage({ type: "FLUSH_PENDING_SYNCS" });
      updatePendingCount(res?.remaining || 0);
      if (res?.flushed) showBanner(el.statusBanner, `Synced ${res.flushed} queued item(s) to report.`, "ok");
    } catch (e) {
      showBanner(el.statusBanner, `Retry sync failed: ${e?.message || e}`, "error");
    }
  });

  el.btnExportJsonl.addEventListener("click", () => {
    if (!currentOpportunities.length) return;
    const lines = currentOpportunities.map((o) => JSON.stringify({
      job_id: o.id,
      company: o.company,
      role: o.title,
      location: o.location,
      url: o.url,
      result: o.status === "APPLIED" ? "applied" : "needs_manual_action",
      reason: o.reason || "",
    }));
    const blob = new Blob([lines.join("\n") + "\n"], { type: "application/jsonl" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `linkedin_activity_${Date.now()}.jsonl`;
    a.click();
  });

  el.btnClearOpps.addEventListener("click", () => {
    chrome.runtime.sendMessage({ type: "CLEAR_OPPORTUNITIES" }, () => renderOpportunities([]));
  });

  el.btnStartEasyApply.addEventListener("click", startEasyApplyRun);

  // Settings auto-save & controls
  el.cfgEnableRoleFilter.addEventListener("change", () => {
    el.roleFilterWrap.style.display = el.cfgEnableRoleFilter.checked ? "flex" : "none";
    persistRunConfigFromUI();
  });
  el.cfgQueries.addEventListener("input", () => {
    runConfig.queriesCustomized = true;
    persistRunConfigFromUI();
  });
  for (const field of [el.cfgLocation, el.cfgDateRange, el.cfgMaxJobs, el.cfgDelay, el.cfgFilterExperience, el.cfgAutoSubmit, el.cfgTargetRoles, el.cfgDryRun, el.cfgEndpoint, el.cfgEasyApplyOnly, el.cfgEntryLevelOnly, el.cfgScanOnly, el.cfgRequireAnalyst]) {
    field.addEventListener("change", persistRunConfigFromUI);
  }
  for (const field of [
    el.profFirst,
    el.profLast,
    el.profEmail,
    el.profPhone,
    el.profLocation,
    el.profCtc,
    el.profNotice,
    el.profLinkedIn,
    el.profPortfolio,
    el.profSkills,
    el.nvidiaKey,
    el.nvidiaModel,
    el.customInstructions,
  ]) {
    if (field) field.addEventListener("change", persistProfileAndAiFromUI);
  }

  el.btnLoadWorkspaceQueries.addEventListener("click", async () => {
    runConfig.queriesCustomized = false;
    const ok = await syncWorkspaceDefaults({ overwriteQueries: true });
    showBanner(el.settingsBanner, ok ? "Loaded default queries from Jobhunt .env." : "Bridge offline — using built-in analyst queries.", ok ? "ok" : "warn");
  });

  el.resumeSearch.addEventListener("input", () => {
    clearTimeout(resumeFilterTimer);
    resumeFilterTimer = setTimeout(() => {
      renderResumeOptions(el.resumeSearch.value, el.resumeSelect.value || "auto");
    }, 150);
  });
  el.resumeSelect.addEventListener("change", () => {
    chrome.storage.local.set({ preferredResumeFilename: el.resumeSelect.value || "auto" });
  });

  el.btnSaveSettings.addEventListener("click", async () => {
    await persistRunConfigFromUI();
    await persistProfileAndAiFromUI();
    showBanner(el.settingsBanner, "Settings saved.", "ok");
  });

  el.btnSyncBridgeAnswers.addEventListener("click", syncAnswersFromBridge);
  el.btnExportLinkedInData.addEventListener("click", async () => {
    const stored = await chrome.storage.local.get([
      "userProfile",
      "qaMemory",
      "liCustomInstructions",
      "nvidiaModel",
      "preferredResumeFilename",
      "nvidiaApiKey"
    ]);
    const includeKey = Boolean(stored.nvidiaApiKey) && confirm("Include your saved NVIDIA API key in this JSON export so Autopilot AI imports it automatically?");
    const bundle = {
      source: "linkedin-agent-extension",
      exportedAt: new Date().toISOString(),
      userProfile: stored.userProfile || userProfile,
      qaMemory: Array.isArray(stored.qaMemory) && stored.qaMemory.length ? stored.qaMemory : qaMemory,
      liCustomInstructions: stored.liCustomInstructions || "",
      nvidiaModel: stored.nvidiaModel || "",
      preferredResumeFilename: stored.preferredResumeFilename || "auto",
      ...(includeKey ? { nvidiaApiKey: stored.nvidiaApiKey } : {})
    };
    const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `linkedin_agent_saved_data_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    showBanner(el.settingsBanner, "Exported LinkedIn Assistant profile & Q&A memory JSON.", "ok");
  });
  el.btnAddQa.addEventListener("click", async () => {
    const q = el.newQaQ.value.trim();
    const a = el.newQaA.value.trim();
    if (!q || !a) return;
    const idx = qaMemory.findIndex((x) => x.question.toLowerCase() === q.toLowerCase());
    if (idx >= 0) qaMemory[idx].answer = a;
    else qaMemory.unshift({ id: `qa-${Date.now()}`, question: q, answer: a });
    await chrome.storage.local.set({ qaMemory });
    el.newQaQ.value = "";
    el.newQaA.value = "";
    renderQaMemory();
  });

  // Event-driven updates from background (zero polling; ignore tab-broadcast duplicates)
  chrome.runtime.onMessage.addListener((msg, sender) => {
    if (!msg || !msg.type || sender?.tab) return;
    if (msg.type === "UNIFIED_PROGRESS" && msg.run) {
      renderRunState(msg.run);
    } else if (msg.type === "UNIFIED_LOG" && msg.data) {
      appendLog(msg.data.text, msg.data.level || "info");
    } else if (msg.type === "UNIFIED_FINISHED") {
      if (msg.run) renderRunState(msg.run);
      chrome.runtime.sendMessage({ type: "GET_UNIFIED_STATE" }).then((st) => {
        if (!st) return;
        if (st.run) renderRunState(st.run);
        if (Array.isArray(st.runHistory)) renderRunHistory(st.runHistory);
        if (Array.isArray(st.opportunities)) renderOpportunities(st.opportunities);
        if (st.pendingCount !== undefined) updatePendingCount(st.pendingCount || 0);
      }).catch(() => {});
    } else if (msg.type === "OPPORTUNITY_UPDATED") {
      renderOpportunities(msg.savedOpportunities || []);
    } else if (msg.type === "RUN_HISTORY_UPDATED") {
      renderRunHistory(msg.runHistory || []);
    } else if (msg.type === "QA_UPDATED") {
      qaMemory = msg.qaMemory || [];
      renderQaMemory();
    } else if (msg.type === "PENDING_SYNC_CHANGED") {
      updatePendingCount(msg.count || 0);
    }
  });
}

async function init() {
  // 1. Attach event listeners immediately so clicks & tab switches never block
  attachHandlers();

  // 2. Restore stored configuration & state
  try {
    const stored = await chrome.storage.local.get([
      "liRunConfig",
      "userProfile",
      "qaMemory",
      "nvidiaApiKey",
      "nvidiaModel",
      "liCustomInstructions",
      "savedOpportunities",
      "pendingLiSyncs",
      "liUnifiedRun",
      "liRunHistory",
      "liRunLogs",
    ]);

    if (stored.liRunConfig) {
      runConfig = { ...DEFAULT_RUN_CONFIG, ...stored.liRunConfig };
      let migrated = false;
      if (!stored.liRunConfig.maxJobs200Ready && Number(runConfig.maxJobs) === 20) {
        runConfig.maxJobs = 40;
        runConfig.maxJobs200Ready = true;
        migrated = true;
      }
      if (!stored.liRunConfig.eaConfigV2Ready) {
        runConfig.requireAnalystResponsibilities = false;
        runConfig.easyApplyOnly = false;
        runConfig.eaConfigV2Ready = true;
        migrated = true;
      }
      if (migrated) {
        chrome.storage.local.set({ liRunConfig: runConfig }).catch(() => {});
      }
    }
    userProfile = stored.userProfile ? { ...DEFAULT_PROFILE, ...stored.userProfile } : { ...DEFAULT_PROFILE };
    if (Array.isArray(stored.qaMemory) && stored.qaMemory.length) qaMemory = stored.qaMemory;
    if (stored.nvidiaApiKey) el.nvidiaKey.value = stored.nvidiaApiKey;
    el.nvidiaModel.value = resolveNvidiaModel(stored.nvidiaModel);
    if (stored.liCustomInstructions !== undefined) el.customInstructions.value = stored.liCustomInstructions;

    populateSettingsUI();
    renderQaMemory();
    renderOpportunities(stored.savedOpportunities || []);
    renderRunHistory(stored.liRunHistory || []);
    if (Array.isArray(stored.liRunLogs) && stored.liRunLogs.length) {
      el.logBox.innerHTML = "";
      for (const entry of stored.liRunLogs.slice(-MAX_LOG_ENTRIES)) {
        appendLog(entry.text, entry.level || "info", entry.ts);
      }
    }
    updatePendingCount((stored.pendingLiSyncs || []).length);
    renderRunState(stored.liUnifiedRun || null);
  } catch (e) {
    appendLog(`Settings load error: ${e.message}`, "error");
  }

  // 3. Non-blocking background sync (3s timeout)
  checkBridgeStatus().then((online) => {
    if (online && !runConfig.queriesCustomized) {
      syncWorkspaceDefaults({ overwriteQueries: false });
    }
  });
  chrome.runtime.sendMessage({ type: "GET_UNIFIED_STATE" }).then((st) => {
    if (st && st.ok) {
      if (st.run) renderRunState(st.run);
      if (Array.isArray(st.runHistory)) renderRunHistory(st.runHistory);
      if (Array.isArray(st.opportunities)) renderOpportunities(st.opportunities);
      updatePendingCount(st.pendingCount || 0);
    }
  }).catch(() => {});

  setInterval(() => {
    if (unifiedRunActive || !wasBridgeOnline || pendingSyncCount > 0) {
      checkBridgeStatus();
    }
  }, 25000);
}

init();
