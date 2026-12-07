// sidepanel.js - Dedicated UI Controller for LinkedIn Easy Apply Bot & Harvester

const BRIDGE_URL = "http://127.0.0.1:8765";

const DEFAULT_PROFILE = {
  firstName: "Manthanraj",
  lastName: "Patil",
  fullName: "Manthanraj Patil",
  email: "patilmanthanraje@gmail.com",
  phone: "+917038991421",
  location: "Pune, Maharashtra, India",
  ctc: "12",
  notice: "15",
  linkedIn: "https://linkedin.com/in/manthanraj-patil-a887a5255",
  portfolio: "https://github.com/manthan27503",
  skills: "SQL (PostgreSQL, MySQL), Python (Pandas, NumPy), Power BI (DAX), Tableau, Excel, Looker Studio, Google Analytics 4, A/B Testing, ETL"
};

const DEFAULT_QA = [
  { id: "qa-1", question: "Are you legally authorized to work in India?", answer: "Yes" },
  { id: "qa-2", question: "Will you now or in the future require visa sponsorship?", answer: "No" },
  { id: "qa-3", question: "How many years of experience do you have?", answer: "1" },
  { id: "qa-4", question: "What is your notice period in days?", answer: "15" },
  { id: "qa-5", question: "Are you open to relocate or work hybrid/onsite?", answer: "Yes" }
];

const el = {
  statusPill: document.getElementById("statusPill"),
  bridgePill: document.getElementById("bridgePill"),
  btnStartBatch: document.getElementById("btnStartBatch"),
  btnApplyCurrent: document.getElementById("btnApplyCurrent"),
  btnStop: document.getElementById("btnStop"),
  btnDiagnose: document.getElementById("btnDiagnose"),
  btnClearLog: document.getElementById("btnClearLog"),
  logContainer: document.getElementById("logContainer"),
  liFilterExperience: document.getElementById("liFilterExperience"),
  liAutoSubmit: document.getElementById("liAutoSubmit"),
  liEnableRoleFilter: document.getElementById("liEnableRoleFilter"),
  liRoleKeywordsGroup: document.getElementById("liRoleKeywordsGroup"),
  liTargetRoles: document.getElementById("liTargetRoles"),
  liDelay: document.getElementById("liDelay"),
  liMaxJobs: document.getElementById("liMaxJobs"),
  liResumeSearch: document.getElementById("liResumeSearch"),
  liResumeSelect: document.getElementById("liResumeSelect"),
  liResumeCount: document.getElementById("liResumeCount"),
  statScanned: document.getElementById("statScanned"),
  statSkipped: document.getElementById("statSkipped"),
  statApplied: document.getElementById("statApplied"),
  statSaved: document.getElementById("statSaved"),
  oppListContainer: document.getElementById("oppListContainer"),
  oppCountBadge: document.getElementById("oppCountBadge"),
  btnExportJsonl: document.getElementById("btnExportJsonl"),
  btnClearOpps: document.getElementById("btnClearOpps"),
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
  nvidiaKey: document.getElementById("nvidiaKey"),
  nvidiaModel: document.getElementById("nvidiaModel"),
  liCustomInstructions: document.getElementById("liCustomInstructions"),
  btnSaveProfile: document.getElementById("btnSaveProfile"),
  btnSyncBridgeAnswers: document.getElementById("btnSyncBridgeAnswers"),
  newQaQ: document.getElementById("newQaQ"),
  newQaA: document.getElementById("newQaA"),
  btnAddQa: document.getElementById("btnAddQa"),
  qaList: document.getElementById("qaList"),
  qaCount: document.getElementById("qaCount"),
  qaReplaceOnSave: document.getElementById("qaReplaceOnSave")
};

let userProfile = { ...DEFAULT_PROFILE };
let qaMemory = [...DEFAULT_QA];
let currentOpportunities = [];

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(btn.dataset.tab).classList.add("active");
  });
});

el.liEnableRoleFilter.addEventListener("change", () => {
  el.liRoleKeywordsGroup.style.display = el.liEnableRoleFilter.checked ? "block" : "none";
});

function appendLog(text, level = "info") {
  if (!text) return;
  const div = document.createElement("div");
  div.className = `log-entry ${level}`;
  const time = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  div.textContent = `[${time}] ${text}`;
  el.logContainer.appendChild(div);
  el.logContainer.scrollTop = el.logContainer.scrollHeight;
}

let uiRunToken = 0;

function setRunningState(isRunning) {
  el.statusPill.textContent = isRunning ? "Running" : "Idle";
  el.statusPill.className = `status-pill ${isRunning ? "running" : "idle"}`;
  el.btnStartBatch.disabled = isRunning;
  el.btnApplyCurrent.disabled = isRunning;
  el.btnStop.disabled = !isRunning;
}

function updateStats(s = {}) {
  el.statScanned.textContent = s.scanned ?? 0;
  el.statSkipped.textContent = s.skipped ?? 0;
  el.statApplied.textContent = s.applied ?? 0;
  el.statSaved.textContent = s.saved ?? 0;
}

function esc(str) {
  return String(str || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function renderOpportunities(list = []) {
  currentOpportunities = list;
  el.oppCountBadge.textContent = `(${list.length})`;
  if (!list.length) {
    el.oppListContainer.innerHTML = `<div class="card" style="font-size:11px; color:var(--text-secondary); text-align:center;">No saved jobs yet.</div>`;
    return;
  }
  el.oppListContainer.innerHTML = list.map((o) => {
    const isApplied = o.status === "APPLIED";
    const statusBadge = isApplied ? `<span class="badge-applied">✅ Applied</span>` : `<span class="badge-opp">📌 Opportunity</span>`;
    const specialBadge = o.specialMention ? `<span class="special-badge">⭐ Special Mention</span>` : "";
    const skills = (o.matchedSkills || []).slice(0, 4).join(", ");
    return `<div class="opp-card ${o.specialMention ? "special-mention" : ""}">
      <div style="display:flex; justify-content:space-between; gap:6px; align-items:flex-start;">
        <div>
          <strong style="color:#fff;">${esc(o.title)}</strong>
          <div style="color:var(--text-secondary); font-size:10.5px;">${esc(o.company)} · ${esc(o.location || "India")}</div>
        </div>
        <div style="display:flex; flex-direction:column; align-items:flex-end; gap:2px;">${statusBadge}${specialBadge}</div>
      </div>
      ${skills ? `<div style="margin-top:4px; font-size:10.5px; color:#34d399;">Skills: ${esc(skills)} (${esc(o.matchScore || "85")}%)</div>` : ""}
      ${o.url ? `<div style="margin-top:4px;"><a href="${esc(o.url)}" target="_blank" style="color:var(--li-sky); font-size:10.5px;">Open Job ↗</a></div>` : ""}
    </div>`;
  }).join("");
}

function renderQaMemory() {
  el.qaCount.textContent = qaMemory.length;
  el.qaList.innerHTML = qaMemory.map((item, idx) => `
    <div style="display:flex; justify-content:space-between; align-items:center; background:var(--bg-primary); border:1px solid var(--border); border-radius:4px; padding:4px 6px; gap:6px;">
      <div style="overflow:hidden;">
        <div style="color:#93c5fd; font-weight:600; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(item.question)}</div>
        <div style="color:var(--text-primary);">${esc(item.answer)}</div>
      </div>
      <button data-qa-del="${idx}" class="btn btn-secondary btn-sm" style="padding:2px 6px;">✕</button>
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

function populateProfileInputs() {
  el.profFirst.value = userProfile.firstName || "";
  el.profLast.value = userProfile.lastName || "";
  el.profEmail.value = userProfile.email || "";
  el.profPhone.value = userProfile.phone || "";
  el.profLocation.value = userProfile.location || "";
  el.profCtc.value = userProfile.ctc || "12";
  el.profNotice.value = userProfile.notice || "15";
  el.profLinkedIn.value = userProfile.linkedIn || "";
  el.profPortfolio.value = userProfile.portfolio || "";
  el.profSkills.value = userProfile.skills || "";
}

let allBridgeResumes = [];

function renderResumeSelectOptions(filterText = "", selectedVal = "auto") {
  if (!el.liResumeSelect) return;
  const q = filterText.trim().toLowerCase();
  const filtered = allBridgeResumes.filter((r) =>
    !q || r.filename.toLowerCase().includes(q) || (r.company || "").toLowerCase().includes(q) || (r.role || "").toLowerCase().includes(q)
  );
  const current = selectedVal || el.liResumeSelect.value || "auto";
  const opts = [`<option value="auto">✨ Auto-Match Best PDF (${allBridgeResumes.length} jobhunt.run PDFs)</option>`];
  for (const r of filtered.slice(0, 250)) {
    const label = r.company && r.role ? `[${r.kind}] ${r.company} — ${r.role} (${r.filename})` : `[${r.kind}] ${r.filename}`;
    opts.push(`<option value="${esc(r.filename)}" ${current === r.filename ? "selected" : ""}>${esc(label)}</option>`);
  }
  el.liResumeSelect.innerHTML = opts.join("");
  if (current !== "auto") el.liResumeSelect.value = current;
}

async function loadResumeCatalog() {
  const stored = await chrome.storage.local.get(["preferredResumeFilename"]);
  const savedChoice = stored.preferredResumeFilename || "auto";
  try {
    const r = await fetch(`${BRIDGE_URL}/api/resumes?limit=900`);
    if (!r.ok) return;
    const data = await r.json();
    allBridgeResumes = data.resumes || [];
    if (el.liResumeCount) {
      el.liResumeCount.textContent = `${data.tailored_count || 0} tailored + ${data.base_count || 0} base`;
    }
    renderResumeSelectOptions(el.liResumeSearch?.value || "", savedChoice);
  } catch (e) {}
}

if (el.liResumeSearch) {
  el.liResumeSearch.addEventListener("input", () => {
    renderResumeSelectOptions(el.liResumeSearch.value, el.liResumeSelect?.value || "auto");
  });
}
if (el.liResumeSelect) {
  el.liResumeSelect.addEventListener("change", () => {
    chrome.storage.local.set({ preferredResumeFilename: el.liResumeSelect.value || "auto" });
  });
}

async function checkBridgeStatus() {
  try {
    const r = await fetch(`${BRIDGE_URL}/api/status`);
    if (r.ok) {
      const data = await r.json();
      el.bridgePill.textContent = `Bridge (${data.resumes_total || data.queued_feed || 0} PDFs)`;
      el.bridgePill.className = "status-pill online";
      return true;
    }
  } catch (e) {}
  el.bridgePill.textContent = "Bridge Off";
  el.bridgePill.className = "status-pill offline";
  return false;
}

async function syncAnswersFromBridge() {
  try {
    const r = await fetch(`${BRIDGE_URL}/api/feed?limit=1`);
    if (!r.ok) {
      appendLog("Jobhunt bridge offline on 127.0.0.1:8765.", "warn");
      return;
    }
    const data = await r.json();
    const bridgeAnswers = Array.isArray(data.answers) ? data.answers : [];
    let added = 0;
    for (const a of bridgeAnswers) {
      if (!a.question || !a.answer) continue;
      if (!qaMemory.some((x) => x.question.toLowerCase() === a.question.toLowerCase())) {
        qaMemory.push({ id: `br-${Date.now()}-${added}`, question: a.question, answer: a.answer });
        added++;
      }
    }
    await chrome.storage.local.set({ qaMemory });
    renderQaMemory();
    appendLog(`Loaded ${added} Q&A answer(s) from Jobhunt apply_answers.json.`, "success");
  } catch (e) {
    appendLog("Could not load Jobhunt Q&A: " + e.message, "warn");
  }
}

const DEFAULT_NVIDIA_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b";
const RETIRED_NVIDIA_MODEL_MAP = {
  "nvidia/nemotron-3-nano-30b-a3b": "nvidia/nemotron-3.5-lightning-30b-a3b",
  "nvidia/nvidia-nemotron-nano-9b-v2": "nvidia/nemotron-3.5-bolt-e4b",
  "nvidia/llama-3.3-nemotron-super-49b-v1.5": "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "nvidia/nemotron-3-super-120b-a12b": "nvidia/nemotron-3.5-super-vl-120b-a12b"
};

function resolveNvidiaModel(model) {
  const m = String(model || "").trim();
  return RETIRED_NVIDIA_MODEL_MAP[m] || m || DEFAULT_NVIDIA_MODEL;
}

async function init() {
  const data = await chrome.storage.local.get(["userProfile", "qaMemory", "nvidiaApiKey", "nvidiaModel", "savedOpportunities", "replaceQaOnSave"]);
  userProfile = data.userProfile ? { ...DEFAULT_PROFILE, ...data.userProfile } : { ...DEFAULT_PROFILE };
  qaMemory = Array.isArray(data.qaMemory) && data.qaMemory.length > 0 ? data.qaMemory : [...DEFAULT_QA];
  if (data.replaceQaOnSave !== undefined) el.qaReplaceOnSave.checked = Boolean(data.replaceQaOnSave);
  await chrome.storage.local.set({ userProfile, qaMemory });

  populateProfileInputs();
  if (data.nvidiaApiKey) el.nvidiaKey.value = data.nvidiaApiKey;
  let activeModel = resolveNvidiaModel(data.nvidiaModel);
  if (el.nvidiaModel && !Array.from(el.nvidiaModel.options).some((opt) => opt.value === activeModel)) {
    activeModel = DEFAULT_NVIDIA_MODEL;
  }
  el.nvidiaModel.value = activeModel;
  if (!data.nvidiaModel || data.nvidiaModel !== activeModel) {
    await chrome.storage.local.set({ nvidiaModel: activeModel });
  }
  if (data.liCustomInstructions !== undefined) el.liCustomInstructions.value = data.liCustomInstructions;

  renderQaMemory();
  renderOpportunities(data.savedOpportunities || []);
  checkBridgeStatus();
  loadResumeCatalog();
  chrome.runtime.sendMessage({ type: "GET_LINKEDIN_STATUS" }, (res) => {
    if (!chrome.runtime.lastError && res && typeof res.active === "boolean") {
      setRunningState(res.active);
    }
  });
}

function currentConfig() {
  return {
    filterExperience: el.liFilterExperience.checked,
    autoSubmit: el.liAutoSubmit.checked,
    enableRoleFilter: el.liEnableRoleFilter.checked,
    targetRoles: el.liTargetRoles.value.trim(),
    delay: parseInt(el.liDelay.value, 10) || 2500,
    maxJobs: parseInt(el.liMaxJobs.value, 10) || 30,
    nvidiaApiKey: el.nvidiaKey ? el.nvidiaKey.value.trim() : "",
    nvidiaModel: resolveNvidiaModel(el.nvidiaModel ? el.nvidiaModel.value : DEFAULT_NVIDIA_MODEL),
    liCustomInstructions: el.liCustomInstructions ? el.liCustomInstructions.value.trim() : "",
    replaceQaOnSave: el.qaReplaceOnSave ? el.qaReplaceOnSave.checked : true
  };
}

function triggerLinkedInStart(msgType, logText) {
  const token = ++uiRunToken;
  appendLog(logText, "info");
  setRunningState(true);
  chrome.runtime.sendMessage({
    type: msgType,
    payload: { config: currentConfig(), userProfile, qaMemory }
  }, (res) => {
    if (token !== uiRunToken) return;
    if (chrome.runtime.lastError || !res?.ok) {
      appendLog(res?.error || chrome.runtime.lastError?.message || "Failed to start.", "error");
      setRunningState(false);
    }
  });
}

el.btnStartBatch.addEventListener("click", () => {
  triggerLinkedInStart("START_LINKEDIN_BATCH", "Connecting to LinkedIn Jobs search tab...");
});

el.btnApplyCurrent.addEventListener("click", () => {
  triggerLinkedInStart("APPLY_CURRENT_JOB", "Triggering Easy Apply on current LinkedIn job...");
});

el.btnStop.addEventListener("click", () => {
  const token = ++uiRunToken;
  el.btnStop.disabled = true;
  chrome.runtime.sendMessage({ type: "STOP_LINKEDIN" }, () => {
    if (token === uiRunToken) setRunningState(false);
  });
});

el.btnDiagnose.addEventListener("click", () => {
  appendLog("Running LinkedIn DOM & Frame scan...", "info");
  chrome.runtime.sendMessage({ type: "DIAGNOSE_PAGE" }, (res) => {
    if (!res?.ok) {
      appendLog(`Scan failed: ${res?.error || "Make sure LinkedIn is open"}`, "error");
      return;
    }
    const d = res.diagnosis || {};
    const tc = d.tierCounts || {};
    appendLog(`URL: ${d.url}`, "info");
    appendLog(`TwoPane: ${d.twoPane} | LeftList: ${d.listRootFound} (${d.listScrollable || "-"}) | Cards: ${d.cardCount} [t1=${tc.t1 || 0}, t2=${tc.t2 || 0}, t3=${tc.t3 || 0}] | NextBtn: ${d.nextPageFound}`, "info");
    appendLog(`Detected Role: "${d.title}" at "${d.company}"`, "success");
    appendLog(`Easy Apply Control: ${d.easyApplyFound ? `${d.easyApplyBtnTag} "${d.easyApplyBtnText}" (inShadow=${d.easyApplyInShadow})` : "Not found on current view"}`, d.easyApplyFound ? "success" : "warn");
    appendLog(`Open Modal: ${d.modalOpen ? `${d.modalType} (${d.modalFieldsCount} fields)` : "None"}`, d.modalOpen ? "success" : "info");
    if (Array.isArray(res.frames) && res.frames.length > 1) {
      appendLog(`Frames scanned: ${res.frames.length} (modal frames: ${res.frames.filter((f) => f.hasModal).length})`, "info");
    }
  });
});

el.btnClearLog.addEventListener("click", () => {
  el.logContainer.innerHTML = `<div class="log-entry info">Log cleared.</div>`;
  updateStats({ scanned: 0, skipped: 0, applied: 0, saved: 0 });
});

el.btnSaveProfile.addEventListener("click", async () => {
  userProfile = {
    ...userProfile,
    firstName: el.profFirst.value.trim(),
    lastName: el.profLast.value.trim(),
    fullName: `${el.profFirst.value.trim()} ${el.profLast.value.trim()}`.trim(),
    email: el.profEmail.value.trim(),
    phone: el.profPhone.value.trim(),
    location: el.profLocation.value.trim(),
    ctc: el.profCtc.value.trim(),
    notice: el.profNotice.value.trim(),
    linkedIn: el.profLinkedIn.value.trim(),
    portfolio: el.profPortfolio.value.trim(),
    skills: el.profSkills.value.trim()
  };
  await chrome.storage.local.set({
    userProfile,
    nvidiaApiKey: el.nvidiaKey ? el.nvidiaKey.value.trim() : "",
    nvidiaModel: resolveNvidiaModel(el.nvidiaModel ? el.nvidiaModel.value : DEFAULT_NVIDIA_MODEL),
    liCustomInstructions: el.liCustomInstructions ? el.liCustomInstructions.value.trim() : ""
  });
  appendLog("Profile & AI settings saved!", "success");
});

el.btnAddQa.addEventListener("click", async () => {
  const q = el.newQaQ.value.trim();
  const a = el.newQaA.value.trim();
  if (!q || !a) return;
  const replaceOnSave = el.qaReplaceOnSave ? el.qaReplaceOnSave.checked : true;
  if (replaceOnSave) {
    const idx = qaMemory.findIndex((x) => x.question.toLowerCase() === q.toLowerCase());
    if (idx >= 0) {
      qaMemory[idx].answer = a;
      qaMemory[idx].timestamp = Date.now();
    } else {
      qaMemory.unshift({ id: `qa-${Date.now()}`, question: q, answer: a });
    }
  } else {
    qaMemory.unshift({ id: `qa-${Date.now()}`, question: q, answer: a });
  }
  await chrome.storage.local.set({ qaMemory });
  el.newQaQ.value = "";
  el.newQaA.value = "";
  renderQaMemory();
});

if (el.qaReplaceOnSave) {
  el.qaReplaceOnSave.addEventListener("change", async () => {
    await chrome.storage.local.set({ replaceQaOnSave: el.qaReplaceOnSave.checked });
  });
}

el.btnSyncBridgeAnswers.addEventListener("click", syncAnswersFromBridge);

el.btnExportJsonl.addEventListener("click", () => {
  if (!currentOpportunities.length) return;
  const lines = currentOpportunities.map((o) => JSON.stringify({
    job_id: o.id,
    company: o.company,
    role: o.title,
    location: o.location,
    url: o.url,
    result: o.status === "APPLIED" ? "applied" : "not_finished",
    how: o.easyApply ? "LinkedIn Easy Apply Extension" : "LinkedIn External Special Mention",
    special_mention: Boolean(o.specialMention)
  }));
  const blob = new Blob([lines.join("\n") + "\n"], { type: "application/jsonl" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `linkedin_applications_${Date.now()}.jsonl`;
  a.click();
});

el.btnClearOpps.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "CLEAR_OPPORTUNITIES" }, () => renderOpportunities([]));
});

chrome.runtime.onMessage.addListener((msg) => {
  if (msg.type === "LINKEDIN_LOG") {
    appendLog(msg.data?.text, msg.data?.level || "info");
  } else if (msg.type === "LINKEDIN_STATS" && msg.data) {
    updateStats(msg.data);
  } else if (msg.type === "LINKEDIN_FINISHED") {
    setRunningState(false);
  } else if (msg.type === "OPPORTUNITY_UPDATED") {
    renderOpportunities(msg.savedOpportunities || []);
  } else if (msg.type === "QA_UPDATED") {
    qaMemory = msg.qaMemory || [];
    renderQaMemory();
  }
});

init();
