// popup.js - controls the LinkedIn tab and shows the receiver's verdicts.

const DEFAULT_SETTINGS = {
  endpoint: "http://127.0.0.1:8765",
  maxJobs: 25,
  minDelay: 1200,
  maxDelay: 2800,
  autoSync: true,
  dryRun: false
};

const PHASE_LABEL = {
  idle: "idle",
  loading: "loading cards",
  scanning: "reading jobs",
  syncing: "syncing",
  done: "done",
  error: "error",
  cancelled: "stopped"
};

const $ = (id) => document.getElementById(id);

let settings = { ...DEFAULT_SETTINGS };
let currentState = null;
let saveTimer = null;

function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function normaliseEndpoint(raw) {
  let value = String(raw || DEFAULT_SETTINGS.endpoint).trim();
  if (!/^https?:\/\//i.test(value)) value = "http://" + value;
  return value.replace(/\/+$/, "");
}

async function loadSettings() {
  try {
    const stored = await chrome.storage.local.get("liSettings");
    settings = { ...DEFAULT_SETTINGS, ...(stored.liSettings || {}) };
  } catch (e) {
    settings = { ...DEFAULT_SETTINGS };
  }
  settings.endpoint = normaliseEndpoint(settings.endpoint);
  settings.maxJobs = Math.max(1, Math.min(100, Number(settings.maxJobs) || 25));
  settings.minDelay = Math.max(400, Math.min(15000, Number(settings.minDelay) || 1200));
  settings.maxDelay = Math.max(settings.minDelay, Math.min(20000, Number(settings.maxDelay) || 2800));
  settings.autoSync = Boolean(settings.autoSync);
  settings.dryRun = Boolean(settings.dryRun);

  $("endpoint").value = settings.endpoint;
  $("maxJobs").value = settings.maxJobs;
  $("minDelay").value = settings.minDelay;
  $("maxDelay").value = settings.maxDelay;
  $("autoSync").checked = settings.autoSync;
  $("dryRun").checked = settings.dryRun;
}

function queueSaveSettings() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    settings = {
      endpoint: normaliseEndpoint($("endpoint").value),
      maxJobs: Math.max(1, Math.min(100, Number($("maxJobs").value) || 25)),
      minDelay: Math.max(400, Math.min(15000, Number($("minDelay").value) || 1200)),
      maxDelay: Math.max(400, Math.min(20000, Number($("maxDelay").value) || 2800)),
      autoSync: $("autoSync").checked,
      dryRun: $("dryRun").checked
    };
    if (settings.maxDelay < settings.minDelay) settings.maxDelay = settings.minDelay;
    $("endpoint").value = settings.endpoint;
    $("maxJobs").value = settings.maxJobs;
    $("minDelay").value = settings.minDelay;
    $("maxDelay").value = settings.maxDelay;
    try {
      await chrome.storage.local.set({ liSettings: settings });
    } catch (e) {}
    pingReceiver();
  }, 450);
}

async function activeTab() {
  try {
    const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
    return tabs && tabs[0] ? tabs[0] : null;
  } catch (e) {
    return null;
  }
}

function isLinkedInJobs(tab) {
  return Boolean(tab && tab.url && /^https:\/\/www\.linkedin\.com\/jobs\//i.test(tab.url));
}

async function sendToTab(message) {
  const tab = await activeTab();
  if (!tab || !tab.id) throw new Error("No active tab found.");
  if (!isLinkedInJobs(tab)) {
    throw new Error("Open a LinkedIn Jobs tab first (Recommended or a jobs search page).");
  }
  try {
    return await chrome.tabs.sendMessage(tab.id, message);
  } catch (e) {
    const text = String(e && e.message ? e.message : e);
    if (/Receiving end does not exist|Could not establish connection|message port closed/i.test(text)) {
      await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["content.js"] });
      return await chrome.tabs.sendMessage(tab.id, message);
    }
    throw e;
  }
}

function showError(message) {
  const el = $("errorBanner");
  el.textContent = message || "";
  el.classList.toggle("show", Boolean(message));
}

function showSyncError(message) {
  const el = $("syncBanner");
  el.textContent = message || "";
  el.classList.toggle("show", Boolean(message));
}

function showOk(message) {
  const el = $("okBanner");
  el.textContent = message || "";
  el.classList.toggle("show", Boolean(message));
}

function clearBanners() {
  showError("");
  showSyncError("");
  showOk("");
}

function setReceiver(online, text) {
  const dot = $("receiverDot");
  dot.classList.toggle("on", online === true);
  dot.classList.toggle("off", online === false);
  $("receiverText").textContent = text || (online ? "online" : "offline");
}

async function pingReceiver() {
  try {
    const res = await chrome.runtime.sendMessage({ type: "PING_RECEIVER" });
    if (res && res.ok) {
      const ready = res.data && res.data.ready !== false;
      setReceiver(true, ready ? "online" : "warming");
    } else {
      setReceiver(false, "offline");
    }
  } catch (e) {
    setReceiver(false, "offline");
  }
}

function phaseLabel(phase) {
  return PHASE_LABEL[phase] || String(phase || "idle");
}

function progressPercent(state) {
  if (!state) return 0;
  if (state.phase === "loading") {
    return Math.min(100, Math.round(((state.totalCards || 0) / Math.max(settings.maxJobs * 2, 30)) * 100));
  }
  if (state.phase === "scanning") {
    return Math.min(100, Math.round(((state.scanned || 0) / Math.max(settings.maxJobs, 1)) * 100));
  }
  if (state.phase === "syncing") return 95;
  if (state.phase === "done" || state.phase === "error" || state.phase === "cancelled") {
    return state.jobsFound ? 100 : 0;
  }
  return 0;
}

function render(state) {
  currentState = state || currentState;
  const s = currentState || {};
  const phase = s.phase || "idle";
  const running = Boolean(s.running);
  const scanned = Number(s.scanned || 0);
  const added = Number(s.added || 0);
  const duplicates = Number(s.duplicates || 0);
  const rejected = Number(s.rejected || 0);
  const kept = Number(s.kept || added + duplicates);

  $("statScanned").textContent = scanned;
  $("statEasy").textContent = Number(s.easyApply || 0);
  $("statAdded").textContent = added;
  $("statDuplicates").textContent = duplicates;
  $("statRejected").textContent = rejected;
  $("statKept").textContent = kept;

  $("phase").textContent = phaseLabel(phase);
  const total = Number(s.totalCards || 0);
  $("progressText").textContent =
    phase === "loading" ? `${total} cards found` :
    phase === "scanning" ? `${scanned} / ${Math.max(settings.maxJobs, scanned)} read` :
    phase === "syncing" ? "sending to receiver" :
    phase === "done" ? (s.lastSync && s.lastSync.dryRun ? "dry run complete" : "complete") :
    phase === "cancelled" ? "stopped" :
    phase === "error" ? "stopped with an error" : "Ready";

  $("progressBar").style.width = `${progressPercent(s)}%`;
  $("current").textContent = s.current || (
    running ? "Working..." : "Open a LinkedIn Jobs tab and click Scan this tab."
  );

  showError(s.error || "");
  showSyncError(s.syncError || "");
  if (!s.error && !s.syncError && s.phase === "done" && s.lastSync) {
    if (s.lastSync.dryRun) {
      showOk(`Dry run: ${added} would be added, ${duplicates} duplicate, ${rejected} filtered. Nothing was saved.`);
    } else if (added > 0) {
      showOk(`Added ${added} verified opening${added === 1 ? "" : "s"} to the report.`);
    } else if (duplicates > 0) {
      showOk(`No new openings: ${duplicates} already in the report, ${rejected} filtered.`);
    } else {
      showOk(`Scan complete: ${rejected} filtered, nothing new to add.`);
    }
  } else {
    showOk("");
  }

  $("scanBtn").disabled = running;
  $("scanBtn").textContent = running ? "Scanning..." : "Scan this tab";
  $("stopBtn").disabled = !running;

  const results = Array.isArray(s.results) ? s.results : [];
  if (results.length) {
    $("results").innerHTML = results.map((row) => {
      const status = String(row.status || "").toLowerCase();
      const badge = status === "added"
        ? (s.lastSync && s.lastSync.dryRun ? "would add" : "added")
        : status === "duplicate" ? "duplicate" : "filtered";
      const title = `${row.company || "Company"} — ${row.title || "Role"}`;
      const reasons = Array.isArray(row.reasons) ? row.reasons.join("; ") : (row.reason || "");
      const why = reasons || (row.trust ? `Trust: ${row.trust}` : "");
      return `<div class="result ${escapeHtml(status)}">
        <div class="line1"><span class="badge">${escapeHtml(badge)}</span><span class="title">${escapeHtml(title)}</span></div>
        ${why ? `<div class="why">${escapeHtml(why)}</div>` : ""}
      </div>`;
    }).join("");
  } else {
    $("results").innerHTML = `<p class="hint">No sync yet. Kept jobs get a LinkedIn Opening card at the top of the report.</p>`;
  }

  if (s.lastSync && s.lastSync.at) {
    const when = new Date(s.lastSync.at);
    const stamp = Number.isNaN(when.getTime()) ? s.lastSync.at : when.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    $("lastSync").textContent = `${s.lastSync.dryRun ? "dry run" : "synced"} ${stamp}`;
  } else {
    $("lastSync").textContent = "no sync yet";
  }
}

async function refreshState() {
  try {
    const stored = await chrome.storage.local.get("liScanState");
    if (stored && stored.liScanState) render(stored.liScanState);
    else render(currentState || { phase: "idle" });
  } catch (e) {
    render(currentState || { phase: "idle" });
  }
}

async function scan() {
  clearBanners();
  const tab = await activeTab();
  if (!isLinkedInJobs(tab)) {
    showError("Open LinkedIn Recommended jobs first, then click Scan this tab. Use Open Recommended if needed.");
    return;
  }
  render({ ...(currentState || {}), running: true, phase: "loading", current: "Starting scan..." });
  try {
    // Deliberately not awaited: a 25-card scan can take minutes and the popup
    // may close. The content script keeps running and writes progress to storage.
    sendToTab({ type: "START_SCAN", options: settings }).then((res) => {
      if (res && !res.ok) showError(res.error || "The scan failed.");
      refreshState();
    }).catch((e) => {
      showError(String(e && e.message ? e.message : e));
      render({ ...(currentState || {}), running: false, phase: "error" });
    });
  } catch (e) {
    showError(String(e && e.message ? e.message : e));
  }
}

async function stopScan() {
  try {
    await sendToTab({ type: "CANCEL_SCAN" });
    showSyncError("Stopping after the current card...");
  } catch (e) {
    showError(String(e && e.message ? e.message : e));
  }
}

async function syncLast() {
  clearBanners();
  try {
    const res = await sendToTab({ type: "SYNC_LAST", options: settings });
    if (!res || !res.ok) {
      showError((res && res.error) || "Sync failed.");
      return;
    }
    if (res.state) render(res.state);
  } catch (e) {
    showError(String(e && e.message ? e.message : e));
  }
}

async function openRecommended() {
  try {
    await chrome.tabs.create({ url: "https://www.linkedin.com/jobs/collections/recommended/" });
  } catch (e) {
    showError("Could not open the LinkedIn tab.");
  }
}

async function openReport() {
  const url = `${settings.endpoint}/report`;
  try {
    await chrome.tabs.create({ url });
  } catch (e) {
    showError("Could not open the report. Is the receiver running?");
  }
}

function renderProviders(providers, error) {
  const box = $("providers");
  if (!providers || !providers.length) {
    box.innerHTML = `<p class="hint">${escapeHtml(error || "No providers reported. Start the receiver and refresh.")}</p>`;
    return;
  }
  box.innerHTML = providers.map((p) => {
    const configured = Boolean(p.configured);
    return `<div class="provider ${configured ? "on" : ""}">
      <span class="dot ${configured ? "on" : ""}"></span>
      <b>${escapeHtml(p.label || p.id)}</b>
      <span class="state">${configured ? "configured" : "add key"}</span>
      ${p.signup ? `<a href="${escapeHtml(p.signup)}" target="_blank" rel="noreferrer">key</a>` : ""}
    </div>`;
  }).join("");
}

async function loadProviders() {
  try {
    const res = await chrome.runtime.sendMessage({ type: "GET_PROVIDERS" });
    if (res && res.ok) renderProviders(res.data.providers || [], res.data.error || "");
    else renderProviders([], (res && res.error) || "Receiver offline.");
  } catch (e) {
    renderProviders([], "Receiver offline.");
  }
}

async function exportLast() {
  clearBanners();
  try {
    const stored = await chrome.storage.local.get("liLastPayload");
    const payload = stored && stored.liLastPayload;
    if (!payload || !Array.isArray(payload.jobs) || !payload.jobs.length) {
      showError("No saved scan to export. Run a scan first.");
      return;
    }
    const stamp = new Date().toISOString().slice(0, 10);
    const name = `linkedin_jobs_${stamp}.json`;
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = name;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    showOk(`Exported ${payload.jobs.length} jobs to ${name}.`);
  } catch (e) {
    showError(String(e && e.message ? e.message : e));
  }
}

function bind() {
  $("scanBtn").addEventListener("click", scan);
  $("stopBtn").addEventListener("click", stopScan);
  $("syncLastBtn").addEventListener("click", syncLast);
  $("openRecommendedBtn").addEventListener("click", openRecommended);
  $("openReportLink").addEventListener("click", (event) => { event.preventDefault(); openReport(); });
  $("exportLink").addEventListener("click", (event) => { event.preventDefault(); exportLast(); });
  $("receiverLink").addEventListener("click", async (event) => {
    event.preventDefault();
    try { await chrome.tabs.create({ url: `${settings.endpoint}/api/status` }); } catch (e) {}
  });
  $("refreshProviders").addEventListener("click", (event) => {
    event.preventDefault();
    event.stopPropagation();
    loadProviders();
  });

  for (const id of ["endpoint", "maxJobs", "minDelay", "maxDelay", "autoSync", "dryRun"]) {
    $(id).addEventListener("change", queueSaveSettings);
    $(id).addEventListener("input", queueSaveSettings);
  }
}

chrome.runtime.onMessage.addListener((message) => {
  if (message && message.type === "SCAN_PROGRESS" && message.state) render(message.state);
  return false;
});

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && changes.liScanState && changes.liScanState.newValue) {
    render(changes.liScanState.newValue);
  }
});

async function init() {
  await loadSettings();
  bind();
  await Promise.all([refreshState(), pingReceiver(), loadProviders()]);
  setInterval(refreshState, 1200);
  setInterval(pingReceiver, 15000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", init);
} else {
  init();
}
