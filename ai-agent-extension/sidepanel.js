// sidepanel.js - Controller for Autopilot AI (Personal Chat, Tab Autopilot, Dual NVIDIA+Gemini, Merged Profile & Job Apply)

const DEFAULT_PERSONAL_NOTES = `• College: IIT (ISM) Dhanbad (B.Tech Environmental Engineering, Oct 2022 - May 2026, CGPA 7.23/10.00).
• Current Role: Growth Marketing Associate at Predis.ai (June 2026 - Present, Pune): SEO strategy, controlled A/B tests across 10->30+ pages (+25% average ranking improvement), LLM SEO automation, Looker Studio & Google Sheets KPI dashboards, Lovable dashboards.
• Projects: Pizza Sales Analysis (SQL, Power BI - github.com/manthan27503/Pizza_Sales-SQL-Power-BI-), Spotify Data Analytics (20,000+ tracks, PostgreSQL CTEs/window functions - github.com/manthan27503/Spotify-Data-Analysis.git), Netflix Content Analytics (7,000+ titles, Python Pandas/NumPy - github.com/manthan27503/Netflix-Data-Analytics-Project), Data Cleaning Project (MySQL - github.com/manthan27503/Data-Cleaning-Project), Excel Purchase Behavior Dashboard (github.com/manthan27503/Excel-Dashboard).
• Certifications: Udemy Data Analyst Bootcamp, Deloitte Data Analytics Job Simulation, Accenture Consulting Job Simulation.
• Leadership & Honors: Public Relations Head at Srijan'25 (30-member team), Top-10 MathBee Concetto'23, Organizer Concetto'24 & Srijan'24, JEE Advanced 2022 AIR 2036 (Gen-EWS).
• Languages: English, Hindi. Target cities: India (Pune, Bengaluru, Mumbai, Hyderabad, Gurgaon, Noida, Delhi, Remote).`;

// 👤 Merged Verified Candidate Profile (Autopilot Agent + LinkedIn Assistant + Workspace Facts)
const DEFAULT_PROFILE = {
  firstName: "Manthanraj",
  lastName: "Patil",
  fullName: "Manthanraj Patil",
  email: "patilmanthanraje@gmail.com",
  phone: "+91-7038991421",
  location: "Pune, Maharashtra, India",
  college: "IIT (ISM) Dhanbad",
  degree: "B.Tech",
  branch: "Environmental Engineering",
  education: "B.Tech in Environmental Engineering, IIT (ISM) Dhanbad (Oct 2022 - May 2026, GPA: 7.23/10.00)",
  currentTitle: "Growth Marketing Associate (SEO & Analytics) at Predis.ai (June 2026 - Present)",
  currentCompany: "Predis.ai",
  experienceYears: "0.5",
  experienceMonths: "6",
  graduationYear: "2026",
  gpa: "7.23",
  jobSummary: "Developed SEO & content strategy scaled across 30+ pages, improving average ranking position by 25%. Designed and executed A/B experiments on recommendation logic. Integrated LLM-driven analysis and built reporting dashboards in Looker Studio and Google Sheets for KPI tracking.",
  skills: "SQL (PostgreSQL, MySQL), Python (Pandas, NumPy), Power BI (DAX), Tableau, Excel (Pivot Tables, Power Query), Looker Studio, Google Analytics 4, A/B Testing, ETL, SaaS Metrics",
  linkedIn: "https://linkedin.com/in/manthanraj-patil-a887a5255",
  portfolio: "https://github.com/manthan27503",
  workAuth: "Authorized to work in India (Open to relocation / remote roles)",
  noticePeriod: "15 days (Not an immediate joiner)",
  notice: "15",
  expectedCtc: "13 LPA",
  ctc: "12",
  currentCtc: "",
  bio: "B.Tech from IIT (ISM) Dhanbad with hands-on experience turning data into business decisions. Growth Marketing Associate at Predis.ai with proven track record improving organic ranking by 25% via LLM-driven analysis and structured A/B testing. Proficient in SQL, Python, Power BI, Tableau, and Excel, analyzing datasets of 20,000+ records to surface actionable business insights.",
  personalNotes: DEFAULT_PERSONAL_NOTES
};

const DEFAULT_QA_MEMORY = [
  { id: "qa-0", question: "What is your total years of experience?", answer: "0.5", source: "user", timestamp: Date.now() },
  { id: "qa-1", question: "Are you legally authorized to work in India?", answer: "Yes", source: "user", timestamp: Date.now() },
  { id: "qa-2", question: "Will you now or in the future require visa sponsorship?", answer: "No", source: "user", timestamp: Date.now() },
  { id: "qa-3", question: "What is your current notice period?", answer: "15 days", source: "user", timestamp: Date.now() },
  { id: "qa-4", question: "What is your notice period in days?", answer: "15", source: "user", timestamp: Date.now() },
  { id: "qa-5", question: "What are your desired salary expectations?", answer: "13 LPA (11 LPA for remote)", source: "user", timestamp: Date.now() },
  { id: "qa-6", question: "Are you open to relocate or work hybrid/onsite?", answer: "Yes", source: "user", timestamp: Date.now() },
  { id: "qa-7", question: "How did you hear about this job opportunity?", answer: "LinkedIn", source: "user", timestamp: Date.now() },
  { id: "qa-li-1", question: "College / University / Institute Name", answer: "Indian Institute of Technology (ISM), Dhanbad", source: "user", timestamp: Date.now() },
  { id: "qa-li-2", question: "Degree & Branch / Major", answer: "B.Tech in Environmental Engineering", source: "user", timestamp: Date.now() },
  { id: "qa-li-3", question: "Graduation Year & CGPA", answer: "2026 (CGPA: 7.23 / 10.00)", source: "user", timestamp: Date.now() },
  { id: "qa-li-4", question: "Current Company & Job Title", answer: "Growth Marketing Associate at Predis.ai", source: "user", timestamp: Date.now() },
  { id: "qa-li-5", question: "Languages Known", answer: "English, Hindi", source: "user", timestamp: Date.now() }
];

// Elements
const tabButtons = document.querySelectorAll(".tab-btn");
const tabPanes = document.querySelectorAll(".tab-pane");
const uiToastBanner = document.getElementById("uiToastBanner");
const statusPill = document.getElementById("statusPill");
const providerBadge = document.getElementById("providerBadge");

// Chat Elements
const chatActiveTabBadge = document.getElementById("chatActiveTabBadge");
const chatProviderSelect = document.getElementById("chatProviderSelect");
const chatSessionSelect = document.getElementById("chatSessionSelect");
const btnNewChat = document.getElementById("btnNewChat");
const btnClearChat = document.getElementById("btnClearChat");
const chatKeyBanner = document.getElementById("chatKeyBanner");
const btnChatOpenSettings = document.getElementById("btnChatOpenSettings");
const chatMessages = document.getElementById("chatMessages");
const chatWelcome = document.getElementById("chatWelcome");
const chatApprovalCard = document.getElementById("chatApprovalCard");
const chatApprovalSummary = document.getElementById("chatApprovalSummary");
const btnApproveChatAction = document.getElementById("btnApproveChatAction");
const btnRejectChatAction = document.getElementById("btnRejectChatAction");
let pendingApprovalSessionId = null;
const chkChatReadTab = document.getElementById("chkChatReadTab");
const chkChatPersonalData = document.getElementById("chkChatPersonalData");
const chkChatScreenshot = document.getElementById("chkChatScreenshot");
const btnReadPageNow = document.getElementById("btnReadPageNow");
const btnReviewPageNow = document.getElementById("btnReviewPageNow");
const pageInspectorDrawer = document.getElementById("pageInspectorDrawer");
const pageInspectorSummary = document.getElementById("pageInspectorSummary");
const pageInspectorText = document.getElementById("pageInspectorText");
const btnAskAboutPageData = document.getElementById("btnAskAboutPageData");
const btnCloseInspector = document.getElementById("btnCloseInspector");
const chatInput = document.getElementById("chatInput");
const btnSendChat = document.getElementById("btnSendChat");
const btnStopChat = document.getElementById("btnStopChat");

// Apply / Feed Elements
const btnAutoFill = document.getElementById("btnAutoFill");
const btnRunFeed = document.getElementById("btnRunFeed");
const btnStopAgent = document.getElementById("btnStopAgent");
const btnSkipJob = document.getElementById("btnSkipJob");
const btnSaveApplied = document.getElementById("btnSaveApplied");
let currentFeedItemId = null;
const btnClearLog = document.getElementById("btnClearLog");
const logContainer = document.getElementById("logContainer");
const taskPrompt = document.getElementById("taskPrompt");
const resumeSearchInput = document.getElementById("resumeSearchInput");
const resumeSelect = document.getElementById("resumeSelect");
const resumeCountBadge = document.getElementById("resumeCountBadge");
const btnRefreshBridge = document.getElementById("btnRefreshBridge");

// Cover Letter Elements
const btnReadAndGenerateCL = document.getElementById("btnReadAndGenerateCL");
const clCustomInstructions = document.getElementById("clCustomInstructions");
const clTargetRole = document.getElementById("clTargetRole");
const clCompany = document.getElementById("clCompany");
const clDescription = document.getElementById("clDescription");
const btnGenerateCoverLetter = document.getElementById("btnGenerateCoverLetter");
const clResultArea = document.getElementById("clResultArea");
const clOutput = document.getElementById("clOutput");
const btnDownloadPDF = document.getElementById("btnDownloadPDF");
const btnCopyCoverLetter = document.getElementById("btnCopyCoverLetter");
const btnPasteCoverLetter = document.getElementById("btnPasteCoverLetter");

// Q&A Memory Elements
const qaList = document.getElementById("qaList");
const qaCountBadge = document.getElementById("qaCountBadge");
const searchQA = document.getElementById("searchQA");
const btnSanitizeQA = document.getElementById("btnSanitizeQA");
const btnNewQA = document.getElementById("btnNewQA");
const qaEditor = document.getElementById("qaEditor");
const qaEditorTitle = document.getElementById("qaEditorTitle");
const qaQuestion = document.getElementById("qaQuestion");
const qaAnswer = document.getElementById("qaAnswer");
const btnSaveQA = document.getElementById("btnSaveQA");
const btnCancelQA = document.getElementById("btnCancelQA");
const btnImportDataMem = document.getElementById("btnImportDataMem");
const btnExportDataMem = document.getElementById("btnExportDataMem");
const btnSyncWorkspaceMem = document.getElementById("btnSyncWorkspaceMem");
const importDataFile = document.getElementById("importDataFile");
const lessonsCountBadge = document.getElementById("lessonsCountBadge");
const btnClearLessons = document.getElementById("btnClearLessons");
const lessonsList = document.getElementById("lessonsList");

// Profile Elements
const btnSaveVault = document.getElementById("btnSaveVault");
const profileInputs = {
  firstName: document.getElementById("vaultFirstName"),
  lastName: document.getElementById("vaultLastName"),
  email: document.getElementById("vaultEmail"),
  phone: document.getElementById("vaultPhone"),
  location: document.getElementById("vaultLocation"),
  college: document.getElementById("vaultCollege"),
  degreeBranch: document.getElementById("vaultDegreeBranch"),
  education: document.getElementById("vaultEducation"),
  currentTitle: document.getElementById("vaultCurrentTitle"),
  experienceYears: document.getElementById("vaultExperienceYears"),
  experienceMonths: document.getElementById("vaultExperienceMonths"),
  noticePeriod: document.getElementById("vaultNoticePeriod"),
  expectedCtc: document.getElementById("vaultExpectedCtc"),
  jobSummary: document.getElementById("vaultJobSummary"),
  skills: document.getElementById("vaultSkills"),
  linkedIn: document.getElementById("vaultLinkedIn"),
  portfolio: document.getElementById("vaultPortfolio"),
  workAuth: document.getElementById("vaultWorkAuth"),
  bio: document.getElementById("vaultBio"),
  personalNotes: document.getElementById("vaultPersonalNotes")
};

// Settings Elements
const aiProviderModeSelect = document.getElementById("aiProviderMode");
const nvidiaApiKeyInput = document.getElementById("nvidiaApiKey");
const apiKeyInput = document.getElementById("apiKey");
const btnTestAiKeys = document.getElementById("btnTestAiKeys");
const testKeysResult = document.getElementById("testKeysResult");
const aiModelSelect = document.getElementById("aiModel");
const aiEffortSelect = document.getElementById("aiEffort");
const nvidiaModelSelect = document.getElementById("nvidiaModel");
const nvidiaDeepModelSelect = document.getElementById("nvidiaDeepModel");
const confirmRiskyActionsChk = document.getElementById("confirmRiskyActions");
const globalCustomInstructions = document.getElementById("globalCustomInstructions");
const maxStepsInput = document.getElementById("maxSteps");
const stepDelayInput = document.getElementById("stepDelay");
const btnImportDataSettings = document.getElementById("btnImportDataSettings");
const btnExportDataSettings = document.getElementById("btnExportDataSettings");
const btnSaveSettings = document.getElementById("btnSaveSettings");

let activeEditingQAId = null;
let currentQAMemory = [];
let currentLearnedLessons = [];
let lastReadPageSnapshot = null;
let chatSessions = [];
let activeChatSessionId = "";
let activeChatPendingBubble = null;
let activeChatPendingSteps = [];
let isChatTurnActive = false;

// Tab Navigation
tabButtons.forEach((btn) => {
  btn.addEventListener("click", () => {
    tabButtons.forEach((b) => b.classList.remove("active"));
    tabPanes.forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    const target = document.getElementById(btn.dataset.tab);
    if (target) target.classList.add("active");
  });
});

function switchToTab(tabId) {
  const btn = document.querySelector(`.tab-btn[data-tab="${tabId}"]`);
  if (btn) btn.click();
}

function appendLog(text, level = "info") {
  const entry = document.createElement("div");
  entry.className = `log-entry ${level}`;
  const timestamp = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  entry.innerText = `[${timestamp}] ${text}`;
  logContainer.appendChild(entry);
  logContainer.scrollTop = logContainer.scrollHeight;
}

btnClearLog.addEventListener("click", () => {
  logContainer.innerHTML = "";
});

// Keep MV3 service worker awake while sidepanel is open
let swKeepalivePort = null;
function ensureBackgroundKeepalive() {
  if (!chrome.runtime?.connect) return;
  try {
    swKeepalivePort = chrome.runtime.connect({ name: "autopilot-keepalive" });
    swKeepalivePort.onDisconnect?.addListener(() => {
      swKeepalivePort = null;
      setTimeout(ensureBackgroundKeepalive, 1500);
    });
  } catch (e) {
    swKeepalivePort = null;
  }
}

// Startup Load
document.addEventListener("DOMContentLoaded", async () => {
  ensureBackgroundKeepalive();
  await loadSettings();
  await loadProfile();
  await loadQAMemory();
  await loadLearnedLessons();
  await loadSavedInstructions();
  await loadChatSessions();
  setupInstructionChips();
  refreshActiveTabBadge();
  loadBridgeResumes();
  chrome.runtime.sendMessage({ type: "GET_AGENT_STATUS" }, (res) => {
    if (!chrome.runtime.lastError && res) {
      if (res.status) setRunningState(res.status === "running", res.feedItemId);
      if (res.chatStatus) setChatRunningState(res.chatStatus === "running");
      if (res.pendingApproval?.summary) {
        showApprovalCard(res.pendingApproval.summary);
      }
    }
  });
  checkCurrentTabSubmission(false);
});

chrome.tabs?.onActivated?.addListener?.(() => refreshActiveTabBadge());
chrome.tabs?.onUpdated?.addListener?.((_tabId, changeInfo) => {
  if (changeInfo?.title || changeInfo?.status === "complete") refreshActiveTabBadge();
});

let toastTimer = null;
function showToast(text, level = "info", durationMs = 3600) {
  if (!uiToastBanner || !text) return;
  uiToastBanner.textContent = String(text);
  uiToastBanner.className = `ui-toast ${level}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    uiToastBanner.classList.add("hidden");
  }, durationMs);
}

async function getActiveBrowserTab() {
  if (!chrome.tabs?.query) return null;
  try {
    const curTabs = await chrome.tabs.query({ active: true, currentWindow: true });
    const curHttp = (curTabs || []).find((t) => t?.url && /^https?:/i.test(t.url));
    if (curHttp) return curHttp;
    const lastTabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    const lastHttp = (lastTabs || []).find((t) => t?.url && /^https?:/i.test(t.url));
    if (lastHttp) return lastHttp;
    const allInWin = await chrome.tabs.query({ lastFocusedWindow: true }).catch(() => []);
    return (allInWin || []).find((t) => t?.url && /^https?:/i.test(t.url)) || curTabs?.[0] || lastTabs?.[0] || null;
  } catch (e) {
    return null;
  }
}

async function refreshActiveTabBadge() {
  if (!chatActiveTabBadge || !chrome.tabs?.query) return;
  try {
    const tab = await getActiveBrowserTab();
    if (!tab) {
      chatActiveTabBadge.textContent = "🌐 No active tab";
      return;
    }
    let host = "";
    try {
      host = new URL(tab.url || "").hostname.replace(/^www\./, "");
    } catch (e) {}
    const title = (tab.title || host || "Tab").slice(0, 36);
    chatActiveTabBadge.textContent = host ? `🌐 ${host} — ${title}` : `🌐 ${title}`;
    chatActiveTabBadge.title = `${tab.title || ""}\n${tab.url || ""}`;
  } catch (e) {
    chatActiveTabBadge.textContent = "🌐 Active tab";
  }
}

async function checkCurrentTabSubmission(manualForce = false) {
  try {
    const [activeTab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (!activeTab?.id || !/^https?:\/\//i.test(activeTab.url || "")) {
      if (manualForce) appendLog("Open a job page tab first to save an application.", "warn");
      return;
    }
    if (manualForce && btnSaveApplied) btnSaveApplied.disabled = true;
    chrome.runtime.sendMessage(
      { type: "CHECK_AND_SAVE_MANUAL_SUBMISSION", payload: { tabId: activeTab.id, manualForce } },
      (res) => {
        if (manualForce && btnSaveApplied) btnSaveApplied.disabled = false;
        if (chrome.runtime.lastError) {
          if (manualForce) appendLog(chrome.runtime.lastError.message || "Failed to check tab submission.", "error");
          return;
        }
        if (res?.recorded && !res?.duplicate) {
          const label = [res.company, res.role].filter(Boolean).join(" — ") || res.url || "Manual job";
          appendLog(`Saved applied job to Jobhunt: ${label}`, "success");
        } else if (res?.queued) {
          appendLog("Bridge offline — submission queued locally for Jobhunt sync.", "warn");
        } else if (manualForce) {
          if (res?.duplicate) {
            appendLog("This application is already saved in Jobhunt.", "info");
          } else {
            appendLog(res?.error || "Could not save this page to Jobhunt.", "error");
          }
        }
      }
    );
  } catch (err) {
    if (manualForce && btnSaveApplied) btnSaveApplied.disabled = false;
    if (manualForce) appendLog(err?.message || "Failed to save applied job.", "error");
  }
}

let bridgeResumes = [];

function renderBridgeResumeOptions(filter = "", selected = "auto") {
  if (!resumeSelect) return;
  const q = filter.trim().toLowerCase();
  const filtered = bridgeResumes.filter((r) =>
    !q || r.filename.toLowerCase().includes(q) || (r.company || "").toLowerCase().includes(q) || (r.role || "").toLowerCase().includes(q)
  );
  const current = selected || resumeSelect.value || "auto";
  const opts = [`<option value="auto">✨ Auto-Match Best PDF (${bridgeResumes.length} jobhunt.run PDFs)</option>`];
  const slice = filtered.slice(0, 250);
  if (current !== "auto" && !slice.some((r) => r.filename === current)) {
    const pinned = bridgeResumes.find((r) => r.filename === current);
    if (pinned) slice.unshift(pinned);
    else opts.push(`<option value="${escapeHtml(current)}" selected>[pinned] ${escapeHtml(current)}</option>`);
  }
  for (const r of slice) {
    const lbl = r.company && r.role ? `[${r.kind}] ${r.company} — ${r.role} (${r.filename})` : `[${r.kind}] ${r.filename}`;
    opts.push(`<option value="${escapeHtml(r.filename)}" ${current === r.filename ? "selected" : ""}>${escapeHtml(lbl)}</option>`);
  }
  resumeSelect.innerHTML = opts.join("");
  if (current !== "auto") {
    resumeSelect.value = current;
    resumeSelect.title = `Pinned resume override active: ${current} (choose Auto-Match to use job-specific DB resumes)`;
  } else {
    resumeSelect.title = "Auto-Match selects each job's tailored PDF from the Jobhunt database";
  }
}

let bridgeRetryTimer = null;

async function loadBridgeResumes(attempt = 0) {
  if (bridgeRetryTimer) {
    clearTimeout(bridgeRetryTimer);
    bridgeRetryTimer = null;
  }
  const { preferredResumeFilename = "auto" } = await chrome.storage.local.get(["preferredResumeFilename"]);
  try {
    const resp = await fetch("http://127.0.0.1:8765/api/resumes?limit=900");
    if (!resp.ok) throw new Error("offline");
    const data = await resp.json();
    bridgeResumes = data.resumes || [];
    if (resumeCountBadge) {
      resumeCountBadge.textContent = `${data.total || bridgeResumes.length} PDFs`;
      resumeCountBadge.style.color = "#93c5fd";
    }
    renderBridgeResumeOptions(resumeSearchInput?.value || "", preferredResumeFilename);
    if (bridgeResumes.length === 0 && attempt < 4) {
      bridgeRetryTimer = setTimeout(() => loadBridgeResumes(attempt + 1), 1500);
    }
  } catch (e) {
    if (resumeCountBadge) {
      resumeCountBadge.textContent = "Server off";
      resumeCountBadge.style.color = "#fca5a5";
    }
    if (attempt < 5) {
      bridgeRetryTimer = setTimeout(() => loadBridgeResumes(attempt + 1), 3000);
    }
  }
}

if (btnRefreshBridge) {
  btnRefreshBridge.addEventListener("click", () => {
    if (resumeCountBadge) resumeCountBadge.textContent = "...";
    loadBridgeResumes(0);
  });
}

if (resumeSearchInput) {
  resumeSearchInput.addEventListener("input", () => {
    renderBridgeResumeOptions(resumeSearchInput.value, resumeSelect?.value || "auto");
  });
}
if (resumeSelect) {
  resumeSelect.addEventListener("change", () => {
    chrome.storage.local.set({ preferredResumeFilename: resumeSelect.value || "auto" });
  });
}

// Restore saved instructions & merge LinkedIn + Autopilot defaults non-destructively
async function migrateNonImmediateNoticeData() {
  const { migratedNonImmediateNoticeV1, qaMemory, savedTaskPrompt, savedCLInstructions, globalCustomInstructions: savedGlobal, userProfile } =
    await chrome.storage.local.get([
      "migratedNonImmediateNoticeV1",
      "qaMemory",
      "savedTaskPrompt",
      "savedCLInstructions",
      "globalCustomInstructions",
      "userProfile"
    ]);
  if (migratedNonImmediateNoticeV1) return;

  const updates = { migratedNonImmediateNoticeV1: true };
  if (Array.isArray(qaMemory)) {
    updates.qaMemory = qaMemory
      .filter((item) => {
        const q = (item?.question || "").toLowerCase();
        const a = (item?.answer || "").toLowerCase();
        const isMsgField = /\b(message\s+to\s+(company|hiring|recruiter|team)|note\s+to\s+(company|hiring)|cover\s*letter|why\s+(do\s+you\s+)?want\s+to\s+join|why\s+this\s+role|additional\s+(comments|information|notes))\b/i.test(q);
        if (isMsgField) return false;
        if (/\bimmediate(?:ly)?\b/i.test(a) && !/\bnotice|join|start|availab/i.test(q)) return false;
        return true;
      })
      .map((item) => {
        const q = (item?.question || "").toLowerCase();
        const a = (item?.answer || "").trim();
        if (/\b(notice|join|start|availab)/i.test(q) && (/^\s*0\s*$/.test(a) || /\bimmediate(?:ly)?\b|\b0\s*days?\b/i.test(a))) {
          return { ...item, answer: /\bin\s*days\b|\bnumeric|number\b/i.test(q) ? "15" : "15 days", timestamp: Date.now() };
        }
        return item;
      });
  }
  const cleanImmediateLine = (txt) => String(txt || "")
    .split(/\r?\n/)
    .filter((ln) => !/available\s+to\s+join\s+immediately|immediate\s+joiner/i.test(ln))
    .join("\n")
    .trim();
  if (savedTaskPrompt) updates.savedTaskPrompt = cleanImmediateLine(savedTaskPrompt);
  if (savedGlobal) updates.globalCustomInstructions = cleanImmediateLine(savedGlobal);
  if (savedCLInstructions && /relocate\s+immediately/i.test(savedCLInstructions)) {
    updates.savedCLInstructions = savedCLInstructions.replace(/relocate\s+immediately/gi, "open to relocation");
  }
  if (userProfile && typeof userProfile === "object") {
    updates.userProfile = { ...userProfile, noticePeriod: userProfile.noticePeriod || "15 days (Not an immediate joiner)" };
  }
  await chrome.storage.local.set(updates);
}

async function migrateMergedLinkedInData() {
  const { migratedMergedLinkedinV1, qaMemory, userProfile } = await chrome.storage.local.get([
    "migratedMergedLinkedinV1",
    "qaMemory",
    "userProfile"
  ]);
  if (migratedMergedLinkedinV1) return;
  const existingQa = Array.isArray(qaMemory) ? [...qaMemory] : [];
  const normCompact = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]/g, "");
  const seen = new Set(existingQa.map((x) => normCompact(x?.question)));
  for (const defItem of DEFAULT_QA_MEMORY) {
    const c = normCompact(defItem.question);
    if (c && !seen.has(c)) {
      seen.add(c);
      existingQa.push({ ...defItem, timestamp: Date.now() });
    }
  }
  const mergedProfile = {
    ...DEFAULT_PROFILE,
    ...(userProfile || {})
  };
  if (!mergedProfile.personalNotes) mergedProfile.personalNotes = DEFAULT_PERSONAL_NOTES;
  await chrome.storage.local.set({
    migratedMergedLinkedinV1: true,
    qaMemory: existingQa.slice(0, 350),
    userProfile: mergedProfile
  });
}

async function loadSavedInstructions() {
  await migrateNonImmediateNoticeData();
  await migrateMergedLinkedInData();
  const { savedTaskPrompt, savedCLInstructions } = await chrome.storage.local.get([
    "savedTaskPrompt",
    "savedCLInstructions"
  ]);
  if (savedTaskPrompt !== undefined && taskPrompt) taskPrompt.value = savedTaskPrompt;
  if (savedCLInstructions !== undefined && clCustomInstructions) clCustomInstructions.value = savedCLInstructions;

  taskPrompt?.addEventListener("input", () => {
    chrome.storage.local.set({ savedTaskPrompt: taskPrompt.value });
  });

  clCustomInstructions?.addEventListener("input", () => {
    chrome.storage.local.set({ savedCLInstructions: clCustomInstructions.value });
  });
}

function setupInstructionChips() {
  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const targetId = chip.dataset.target;
      const targetEl = document.getElementById(targetId);
      if (targetEl) {
        const text = chip.dataset.text;
        if (targetEl.value.trim()) {
          targetEl.value = `${targetEl.value.trim()}\n• ${text}`;
        } else {
          targetEl.value = `• ${text}`;
        }
        targetEl.dispatchEvent(new Event("input"));
        targetEl.focus();
      }
    });
  });
}

function updateProviderBadges(mode = "auto") {
  const m = String(mode || "auto").toLowerCase();
  if (providerBadge) {
    providerBadge.textContent = m === "nvidia" ? "NVIDIA" : (m === "gemini" ? "Gemini" : "Auto");
  }
  if (chatProviderSelect && chatProviderSelect.value !== m) {
    chatProviderSelect.value = m;
  }
  if (aiProviderModeSelect && aiProviderModeSelect.value !== m) {
    aiProviderModeSelect.value = m;
  }
}

function refreshKeyBanner(geminiKey, nvidiaKey) {
  if (!chatKeyBanner) return;
  const hasAny = Boolean(String(geminiKey || "").trim() || String(nvidiaKey || "").trim());
  chatKeyBanner.classList.toggle("hidden", hasAny);
}

// Settings
const RETIRED_SIDE_GEMINI_MODELS = new Set([
  "gemini-2.0-flash",
  "gemini-2.0-flash-lite",
  "gemini-2.5-flash-lite",
  "gemini-flash-lite-latest",
  "gemini-1.5-flash",
  "gemini-1.5-pro"
]);

function normalizeUiGeminiModel(model) {
  const m = String(model || "").replace(/^models\//i, "").trim();
  if (!m || RETIRED_SIDE_GEMINI_MODELS.has(m)) return "gemini-3.8-flash";
  return m;
}

async function loadSettings() {
  const data = await chrome.storage.local.get([
    "geminiApiKey",
    "nvidiaApiKey",
    "aiProviderMode",
    "aiModel",
    "aiEffort",
    "nvidiaModel",
    "nvidiaDeepModel",
    "confirmRiskyActions",
    "maxSteps",
    "stepDelay",
    "globalCustomInstructions"
  ]);

  const activeGeminiKey = String(data.geminiApiKey || "").trim();
  const activeNvidiaKey = String(data.nvidiaApiKey || "").trim();
  const activeMode = data.aiProviderMode || "auto";
  const activeModel = normalizeUiGeminiModel(data.aiModel);
  const activeEffort = data.aiEffort === "fast" ? "fast" : "high";
  if (data.aiModel && activeModel !== data.aiModel) {
    await chrome.storage.local.set({ aiModel: activeModel });
  }
  const activeNvidiaFast = data.nvidiaModel || "nvidia/nemotron-3.5-lightning-30b-a3b";
  const activeNvidiaDeep = data.nvidiaDeepModel || "nvidia/nemotron-3-ultra-550b-a55b";
  const confirmRisky = data.confirmRiskyActions !== undefined ? Boolean(data.confirmRiskyActions) : true;

  if (apiKeyInput) apiKeyInput.value = activeGeminiKey;
  if (nvidiaApiKeyInput) nvidiaApiKeyInput.value = activeNvidiaKey;
  if (aiModelSelect) aiModelSelect.value = activeModel;
  if (aiEffortSelect) aiEffortSelect.value = activeEffort;
  if (nvidiaModelSelect) nvidiaModelSelect.value = activeNvidiaFast;
  if (nvidiaDeepModelSelect) nvidiaDeepModelSelect.value = activeNvidiaDeep;
  if (confirmRiskyActionsChk) confirmRiskyActionsChk.checked = confirmRisky;
  updateProviderBadges(activeMode);
  refreshKeyBanner(activeGeminiKey, activeNvidiaKey);

  if (data.globalCustomInstructions && globalCustomInstructions) {
    globalCustomInstructions.value = data.globalCustomInstructions;
  }
  if (data.maxSteps && maxStepsInput) maxStepsInput.value = data.maxSteps;
  if (data.stepDelay && stepDelayInput) stepDelayInput.value = data.stepDelay;

  if (globalCustomInstructions) {
    globalCustomInstructions.addEventListener("input", () => {
      chrome.storage.local.set({ globalCustomInstructions: globalCustomInstructions.value });
    });
  }
}

chatProviderSelect?.addEventListener("change", async () => {
  const mode = chatProviderSelect.value || "auto";
  updateProviderBadges(mode);
  await chrome.storage.local.set({ aiProviderMode: mode });
});

btnChatOpenSettings?.addEventListener("click", () => switchToTab("tab-settings"));

btnTestAiKeys?.addEventListener("click", () => {
  const geminiKey = apiKeyInput?.value.trim() || "";
  const nvidiaKey = nvidiaApiKeyInput?.value.trim() || "";
  if (!geminiKey && !nvidiaKey) {
    testKeysResult.textContent = "Enter at least one key first.";
    testKeysResult.style.color = "#fbbf24";
    return;
  }
  testKeysResult.textContent = "Testing...";
  testKeysResult.style.color = "#93c5fd";
  btnTestAiKeys.disabled = true;
  chrome.runtime.sendMessage(
    {
      type: "TEST_AI_KEYS",
      payload: {
        geminiApiKey: geminiKey,
        nvidiaApiKey: nvidiaKey,
        geminiModel: aiModelSelect?.value,
        nvidiaModel: nvidiaModelSelect?.value
      }
    },
    (res) => {
      btnTestAiKeys.disabled = false;
      if (chrome.runtime.lastError || !res) {
        testKeysResult.textContent = "Test failed.";
        testKeysResult.style.color = "#fca5a5";
        return;
      }
      const parts = [];
      if (!res.gemini?.skipped) {
        parts.push(res.gemini?.ok ? `Gemini: ✅ (${res.gemini.model})` : `Gemini: ❌ (${res.gemini?.error || "error"})`);
      }
      if (!res.nvidia?.skipped) {
        parts.push(res.nvidia?.ok ? `NVIDIA: ✅ (${res.nvidia.model})` : `NVIDIA: ❌ (${res.nvidia?.error || "error"})`);
      }
      testKeysResult.textContent = parts.join("  |  ");
      testKeysResult.style.color = parts.every((p) => p.includes("✅")) ? "#6ee7b7" : "#fbbf24";
    }
  );
});

btnSaveSettings?.addEventListener("click", async () => {
  const geminiApiKey = apiKeyInput?.value.trim() || "";
  const nvidiaApiKey = nvidiaApiKeyInput?.value.trim() || "";
  const aiProviderMode = aiProviderModeSelect?.value || "auto";
  await chrome.storage.local.set({
    geminiApiKey,
    nvidiaApiKey,
    aiProviderMode,
    aiModel: normalizeUiGeminiModel(aiModelSelect?.value),
    aiEffort: aiEffortSelect?.value === "fast" ? "fast" : "high",
    nvidiaModel: nvidiaModelSelect?.value || "nvidia/nemotron-3.5-lightning-30b-a3b",
    nvidiaDeepModel: nvidiaDeepModelSelect?.value || "nvidia/nemotron-3-ultra-550b-a55b",
    confirmRiskyActions: confirmRiskyActionsChk ? confirmRiskyActionsChk.checked : true,
    globalCustomInstructions: globalCustomInstructions ? globalCustomInstructions.value.trim() : "",
    maxSteps: parseInt(maxStepsInput?.value, 10) || 20,
    stepDelay: parseInt(stepDelayInput?.value, 10) || 700
  });
  updateProviderBadges(aiProviderMode);
  refreshKeyBanner(geminiApiKey, nvidiaApiKey);
  appendLog("Settings saved.", "success");
  showToast("Settings saved!", "success");
});

// Profile Vault
async function loadProfile() {
  let { userProfile } = await chrome.storage.local.get(["userProfile"]);
  if (!userProfile || !userProfile.email) {
    userProfile = { ...DEFAULT_PROFILE };
    await chrome.storage.local.set({ userProfile });
  } else {
    const merged = { ...DEFAULT_PROFILE, ...userProfile };
    if (!merged.personalNotes) merged.personalNotes = DEFAULT_PERSONAL_NOTES;
    if (JSON.stringify(merged) !== JSON.stringify(userProfile)) {
      userProfile = merged;
      await chrome.storage.local.set({ userProfile });
    }
  }

  profileInputs.firstName.value = userProfile.firstName || "";
  profileInputs.lastName.value = userProfile.lastName || "";
  profileInputs.email.value = userProfile.email || "";
  profileInputs.phone.value = userProfile.phone || "";
  profileInputs.location.value = userProfile.location || "";
  if (profileInputs.college) profileInputs.college.value = userProfile.college || "IIT (ISM) Dhanbad";
  if (profileInputs.degreeBranch) {
    profileInputs.degreeBranch.value = [userProfile.degree || "B.Tech", userProfile.branch || "Environmental Engineering"].filter(Boolean).join(" — ");
  }
  profileInputs.education.value = userProfile.education || "";
  profileInputs.currentTitle.value = userProfile.currentTitle || "";
  if (profileInputs.experienceYears) profileInputs.experienceYears.value = userProfile.experienceYears || "0.5";
  if (profileInputs.experienceMonths) profileInputs.experienceMonths.value = userProfile.experienceMonths || "6";
  if (profileInputs.noticePeriod) profileInputs.noticePeriod.value = userProfile.noticePeriod || "15 days";
  if (profileInputs.expectedCtc) profileInputs.expectedCtc.value = userProfile.expectedCtc || "13 LPA";
  profileInputs.jobSummary.value = userProfile.jobSummary || "";
  profileInputs.skills.value = userProfile.skills || "";
  profileInputs.linkedIn.value = userProfile.linkedIn || "";
  profileInputs.portfolio.value = userProfile.portfolio || "";
  profileInputs.workAuth.value = userProfile.workAuth || "";
  profileInputs.bio.value = userProfile.bio || "";
  if (profileInputs.personalNotes) profileInputs.personalNotes.value = userProfile.personalNotes || DEFAULT_PERSONAL_NOTES;
}

btnSaveVault.addEventListener("click", async () => {
  const { userProfile: prevProfile = {} } = await chrome.storage.local.get(["userProfile"]);
  const expYrs = (profileInputs.experienceYears?.value || "0.5").trim();
  const expMos = (profileInputs.experienceMonths?.value || String(Math.round((parseFloat(expYrs) || 0.5) * 12))).trim();
  const degBranchRaw = (profileInputs.degreeBranch?.value || "").split(/[-—]/).map((s) => s.trim()).filter(Boolean);
  const userProfile = {
    ...DEFAULT_PROFILE,
    ...prevProfile,
    firstName: profileInputs.firstName.value.trim(),
    lastName: profileInputs.lastName.value.trim(),
    fullName: `${profileInputs.firstName.value.trim()} ${profileInputs.lastName.value.trim()}`.trim(),
    email: profileInputs.email.value.trim(),
    phone: profileInputs.phone.value.trim(),
    location: profileInputs.location.value.trim(),
    college: (profileInputs.college?.value || prevProfile.college || DEFAULT_PROFILE.college).trim(),
    degree: degBranchRaw[0] || prevProfile.degree || DEFAULT_PROFILE.degree,
    branch: degBranchRaw[1] || prevProfile.branch || DEFAULT_PROFILE.branch,
    education: profileInputs.education.value.trim(),
    currentTitle: profileInputs.currentTitle.value.trim(),
    experienceYears: expYrs,
    experienceMonths: expMos,
    noticePeriod: (profileInputs.noticePeriod?.value || prevProfile.noticePeriod || DEFAULT_PROFILE.noticePeriod).trim(),
    expectedCtc: (profileInputs.expectedCtc?.value || prevProfile.expectedCtc || DEFAULT_PROFILE.expectedCtc).trim(),
    jobSummary: profileInputs.jobSummary.value.trim(),
    skills: profileInputs.skills.value.trim(),
    linkedIn: profileInputs.linkedIn.value.trim(),
    portfolio: profileInputs.portfolio.value.trim(),
    workAuth: profileInputs.workAuth.value.trim(),
    bio: profileInputs.bio.value.trim(),
    personalNotes: (profileInputs.personalNotes?.value || "").trim()
  };
  await chrome.storage.local.set({ userProfile });
  appendLog("Profile Vault updated.", "success");
  showToast("Profile saved!", "success");
});

// -------------------------------------------------------------
// 💬 CLAUDE-STYLE PERSONAL AI CHAT & TAB AUTOPILOT CONTROLLER
// -------------------------------------------------------------
function escapeHtml(str) {
  if (str === undefined || str === null) return "";
  return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function renderMarkdownSafe(rawText) {
  const escaped = escapeHtml(rawText || "");
  const lines = escaped.split(/\r?\n/);
  const blocks = [];
  let listItems = [];

  const flushList = () => {
    if (listItems.length > 0) {
      blocks.push(`<ul>${listItems.map((li) => `<li>${li}</li>`).join("")}</ul>`);
      listItems = [];
    }
  };

  const formatInline = (txt) => {
    return txt
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      flushList();
      continue;
    }
    const bulletMatch = line.match(/^(?:[-*•]|\d+\.)\s+(.*)$/);
    if (bulletMatch) {
      listItems.push(formatInline(bulletMatch[1]));
    } else {
      flushList();
      blocks.push(`<p>${formatInline(line)}</p>`);
    }
  }
  flushList();
  return blocks.join("") || `<p>${escaped}</p>`;
}

function getActiveSession() {
  return chatSessions.find((s) => s.id === activeChatSessionId) || chatSessions[0] || null;
}

async function saveChatSessions() {
  const trimmed = chatSessions.slice(0, 15).map((s) => ({
    ...s,
    messages: (s.messages || []).slice(-40)
  }));
  chatSessions = trimmed;
  await chrome.storage.local.set({ chatSessions: trimmed, activeChatSessionId });
}

function renderChatSessionSelector() {
  if (!chatSessionSelect) return;
  chatSessionSelect.innerHTML = chatSessions.map((s) =>
    `<option value="${escapeHtml(s.id)}" ${s.id === activeChatSessionId ? "selected" : ""}>${escapeHtml(s.title || "New Chat")}</option>`
  ).join("");
}

function buildStepsHtml(steps = []) {
  if (!Array.isArray(steps) || steps.length === 0) return "";
  const rows = steps.map((st) => {
    const cls = st.status === "thought" ? "thought" : (st.status === "warn" ? "warn" : "");
    return `<div class="chat-step-row ${cls}"><span>${escapeHtml(st.icon || "•")}</span><span>${escapeHtml(st.label || "")}</span></div>`;
  }).join("");
  return `<div class="chat-steps">${rows}</div>`;
}

function renderChatThread() {
  if (!chatMessages) return;
  const session = getActiveSession();
  const msgs = session?.messages || [];

  chatMessages.innerHTML = "";
  if (msgs.length === 0) {
    if (chatWelcome) {
      chatWelcome.classList.remove("hidden");
      chatMessages.appendChild(chatWelcome);
    }
    return;
  }

  msgs.forEach((m, idx) => {
    const wrap = document.createElement("div");
    wrap.className = `chat-msg ${m.role === "user" ? "user" : "assistant"}`;
    if (m.role === "user") {
      wrap.innerHTML = `<div class="chat-bubble">${escapeHtml(m.text)}</div>`;
    } else {
      const modelBadge = m.model
        ? `<div class="chat-meta-row"><span class="chat-model-tag">${escapeHtml((m.provider || "AI").toUpperCase())} • ${escapeHtml(m.model)}</span></div>`
        : "";
      const stepsHtml = buildStepsHtml(m.steps);
      const savedBadge = m.feedbackNote
        ? `<span class="fb-saved-note">✓ Noted: ${escapeHtml(m.feedbackNote.slice(0, 34))}${m.feedbackNote.length > 34 ? "…" : ""}</span>`
        : "";
      const fbHtml = `<div class="chat-feedback-row">
        <button type="button" class="btn-fb ${m.feedback === "up" ? "active-up" : ""}" data-fb="up" data-idx="${idx}" title="Helpful / Good choice">👍</button>
        <button type="button" class="btn-fb ${m.feedback === "down" ? "active-down" : ""}" data-fb="down" data-idx="${idx}" title="Give feedback, correct output & teach a rule">💬 Feedback / Fix</button>
        ${savedBadge}
      </div>
      <div class="chat-inline-feedback hidden" data-fb-box="${idx}">
        <textarea class="fb-note-input" rows="2" placeholder="Describe what was wrong or what rule/instruction to follow...">${escapeHtml(m.feedbackNote || "")}</textarea>
        <div class="chat-inline-feedback-actions">
          <button type="button" class="btn btn-sm btn-primary btn-fb-apply" data-idx="${idx}">🔧 Apply Fix Now</button>
          <button type="button" class="btn btn-sm btn-secondary btn-fb-save" data-idx="${idx}">💾 Save Rule Only</button>
          <button type="button" class="btn btn-sm btn-secondary btn-fb-cancel" data-idx="${idx}">✕ Cancel</button>
        </div>
      </div>`;
      wrap.innerHTML = `<div class="chat-bubble">${modelBadge}${stepsHtml}<div class="chat-bubble-body">${renderMarkdownSafe(m.text)}</div>${fbHtml}</div>`;
    }
    chatMessages.appendChild(wrap);
  });

  const submitMsgFeedback = async (idx, rating, note, applyFixNow = false) => {
    const sess = getActiveSession();
    const targetMsg = sess?.messages?.[idx];
    if (!targetMsg || targetMsg.role !== "assistant") return;
    const cleanNote = String(note || "").trim();

    targetMsg.feedback = rating;
    if (cleanNote) targetMsg.feedbackNote = cleanNote;
    await saveChatSessions();
    renderChatThread();

    chrome.runtime.sendMessage(
      {
        type: "SUBMIT_CHAT_FEEDBACK",
        payload: {
          rating,
          note: cleanNote,
          url: targetMsg.url || lastReadPageSnapshot?.url || "",
          provider: targetMsg.provider || "",
          model: targetMsg.model || "",
          assistantMessage: (targetMsg.text || "").slice(0, 300)
        }
      },
      (res) => {
        if (Array.isArray(res?.learnedLessons)) {
          currentLearnedLessons = res.learnedLessons;
          renderLearnedLessons(currentLearnedLessons);
        }
      }
    );

    if (rating === "up") {
      showToast("Thanks! Marked helpful.", "success", 2200);
    } else if (applyFixNow && !isChatTurnActive) {
      const ruleText = cleanNote || "Previous output did not match my instructions.";
      showToast("Feedback saved! Applying fix on tab now...", "info", 2800);
      sendChatPrompt(`Follow my feedback and fix your previous output: ${ruleText}\nRe-read the opened tab, obey my exact instructions, verify all DOM changes, and report clearly.`);
    } else if (cleanNote) {
      showToast("Feedback rule saved to Auto-Learned memory!", "success", 2600);
    }
  };

  chatMessages.querySelectorAll(".btn-fb").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.dataset.idx, 10);
      const rating = btn.dataset.fb === "down" ? "down" : "up";
      if (rating === "up") {
        submitMsgFeedback(idx, "up", "", false);
        return;
      }
      const box = chatMessages.querySelector(`.chat-inline-feedback[data-fb-box="${idx}"]`);
      if (box) {
        box.classList.toggle("hidden");
        if (!box.classList.contains("hidden")) {
          const ta = box.querySelector(".fb-note-input");
          ta?.focus();
        }
      }
    });
  });

  chatMessages.querySelectorAll(".btn-fb-cancel").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.dataset.idx, 10);
      const box = chatMessages.querySelector(`.chat-inline-feedback[data-fb-box="${idx}"]`);
      box?.classList.add("hidden");
    });
  });

  chatMessages.querySelectorAll(".btn-fb-save").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.dataset.idx, 10);
      const box = chatMessages.querySelector(`.chat-inline-feedback[data-fb-box="${idx}"]`);
      const note = box?.querySelector(".fb-note-input")?.value?.trim() || "Follow user instructions accurately and verify page output.";
      submitMsgFeedback(idx, "down", note, false);
    });
  });

  chatMessages.querySelectorAll(".btn-fb-apply").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = parseInt(btn.dataset.idx, 10);
      const box = chatMessages.querySelector(`.chat-inline-feedback[data-fb-box="${idx}"]`);
      const note = box?.querySelector(".fb-note-input")?.value?.trim() || "Follow user instructions accurately and fix previous output.";
      submitMsgFeedback(idx, "down", note, true);
    });
  });

  chatMessages.scrollTop = chatMessages.scrollHeight;
}

async function loadChatSessions() {
  const data = await chrome.storage.local.get(["chatSessions", "activeChatSessionId"]);
  chatSessions = Array.isArray(data.chatSessions) ? data.chatSessions : [];
  if (chatSessions.length === 0) {
    const first = { id: `chat-${Date.now()}`, title: "New Chat", messages: [] };
    chatSessions = [first];
    activeChatSessionId = first.id;
  } else {
    activeChatSessionId = data.activeChatSessionId && chatSessions.some((s) => s.id === data.activeChatSessionId)
      ? data.activeChatSessionId
      : chatSessions[0].id;
  }
  renderChatSessionSelector();
  renderChatThread();
}

function createPendingAssistantBubble() {
  if (!chatMessages) return null;
  if (chatWelcome && chatWelcome.parentElement === chatMessages) {
    chatWelcome.remove();
  }
  const wrap = document.createElement("div");
  wrap.className = "chat-msg assistant";
  wrap.innerHTML = `<div class="chat-bubble"><div class="chat-meta-row"><span class="chat-model-tag">Working on tab...</span></div><div class="chat-steps hidden"></div><div class="chat-bubble-body"><p>Reading page &amp; planning...</p></div></div>`;
  chatMessages.appendChild(wrap);
  chatMessages.scrollTop = chatMessages.scrollHeight;
  activeChatPendingBubble = wrap;
  activeChatPendingSteps = [];
  return wrap;
}

function showApprovalCard(summary, sessionId = null) {
  if (!chatApprovalCard || !chatApprovalSummary) return;
  chatApprovalSummary.textContent = summary || "Confirm final action on the opened tab.";
  chatApprovalCard.classList.remove("hidden");
  if (sessionId) pendingApprovalSessionId = sessionId;
}

function hideApprovalCard() {
  chatApprovalCard?.classList.add("hidden");
}

function setChatRunningState(running) {
  isChatTurnActive = Boolean(running);
  if (btnSendChat) btnSendChat.disabled = isChatTurnActive;
  if (btnStopChat) btnStopChat.classList.toggle("hidden", !isChatTurnActive);
  if (statusPill) {
    statusPill.textContent = isChatTurnActive ? "Running" : "Idle";
    statusPill.className = isChatTurnActive ? "status-pill running" : "status-pill idle";
  }
}

async function sendChatPrompt(overrideText = null) {
  const text = (overrideText !== null ? String(overrideText) : (chatInput?.value || "")).trim();
  if (!text || isChatTurnActive) return;

  const {
    geminiApiKey,
    nvidiaApiKey,
    aiProviderMode,
    aiEffort,
    aiModel,
    nvidiaModel,
    nvidiaDeepModel,
    confirmRiskyActions,
    userProfile,
    qaMemory,
    globalCustomInstructions: savedGlobal,
    maxSteps,
    stepDelay
  } = await chrome.storage.local.get([
    "geminiApiKey",
    "nvidiaApiKey",
    "aiProviderMode",
    "aiEffort",
    "aiModel",
    "nvidiaModel",
    "nvidiaDeepModel",
    "confirmRiskyActions",
    "userProfile",
    "qaMemory",
    "globalCustomInstructions",
    "maxSteps",
    "stepDelay"
  ]);

  if (!geminiApiKey && !nvidiaApiKey) {
    showToast("Add your NVIDIA NIM and/or Gemini API key in ⚙️ Settings first!", "warn");
    switchToTab("tab-settings");
    return;
  }

  hideApprovalCard();
  if (overrideText === null && chatInput) chatInput.value = "";

  let session = getActiveSession();
  if (!session) {
    session = { id: `chat-${Date.now()}`, title: text.slice(0, 28), messages: [] };
    chatSessions.unshift(session);
    activeChatSessionId = session.id;
  }
  if (!session.messages.length) {
    session.title = text.slice(0, 28) || "Chat";
    renderChatSessionSelector();
  }

  const historyForModel = session.messages.slice(-10).map((m) => ({
    role: m.role,
    text: m.text
  }));

  session.messages.push({ role: "user", text, ts: Date.now() });
  await saveChatSessions();
  renderChatThread();
  createPendingAssistantBubble();
  setChatRunningState(true);

  const activeTabObj = await getActiveBrowserTab();
  const activeTabId = activeTabObj?.id || null;

  const liveProviderMode = chatProviderSelect?.value || aiProviderMode || "auto";
  const attachShot = Boolean(chkChatScreenshot?.checked);
  if (chkChatScreenshot) chkChatScreenshot.checked = false;

  chrome.runtime.sendMessage(
    {
      type: "START_CHAT_TURN",
      payload: {
        sessionId: session.id,
        prompt: text,
        history: historyForModel,
        tabId: activeTabId,
        readTab: chkChatReadTab ? chkChatReadTab.checked : true,
        usePersonalData: chkChatPersonalData ? chkChatPersonalData.checked : true,
        attachScreenshot: attachShot,
        userProfile: { ...DEFAULT_PROFILE, ...(userProfile || {}) },
        qaMemory: qaMemory || [],
        globalInstructions: globalCustomInstructions?.value?.trim() || savedGlobal || "",
        maxSteps: parseInt(maxSteps || maxStepsInput?.value, 10) || 18,
        stepDelay: parseInt(stepDelay || stepDelayInput?.value, 10) || 600,
        config: {
          geminiApiKey,
          nvidiaApiKey,
          providerMode: liveProviderMode,
          effort: aiEffort || aiEffortSelect?.value || "high",
          model: normalizeUiGeminiModel(aiModel || aiModelSelect?.value),
          nvidiaModel: nvidiaModel || nvidiaModelSelect?.value,
          nvidiaDeepModel: nvidiaDeepModel || nvidiaDeepModelSelect?.value,
          confirmRiskyActions: confirmRiskyActions !== undefined ? Boolean(confirmRiskyActions) : true
        }
      }
    },
    (res) => {
      if (chrome.runtime.lastError || res?.started === false) {
        setChatRunningState(false);
        const errText = res?.error || chrome.runtime.lastError?.message || "Failed to start AI chat.";
        session.messages.push({ role: "assistant", text: `Error: ${errText}`, ts: Date.now() });
        saveChatSessions();
        renderChatThread();
      }
    }
  );
}

btnSendChat?.addEventListener("click", () => sendChatPrompt());
chatInput?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    sendChatPrompt();
  }
});

btnStopChat?.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "STOP_CHAT_AGENT" }, () => {
    setChatRunningState(false);
    hideApprovalCard();
  });
});

btnNewChat?.addEventListener("click", async () => {
  if (isChatTurnActive) {
    chrome.runtime.sendMessage({ type: "STOP_CHAT_AGENT" }, () => {});
    setChatRunningState(false);
  }
  const newSess = { id: `chat-${Date.now()}`, title: "New Chat", messages: [] };
  chatSessions.unshift(newSess);
  activeChatSessionId = newSess.id;
  activeChatPendingBubble = null;
  activeChatPendingSteps = [];
  hideApprovalCard();
  pageInspectorDrawer?.classList.add("hidden");
  lastReadPageSnapshot = null;
  await saveChatSessions();
  renderChatSessionSelector();
  renderChatThread();
  chatInput?.focus();
  showToast("Started a fresh chat thread.", "info", 2200);
});

btnClearChat?.addEventListener("click", async () => {
  if (isChatTurnActive) {
    chrome.runtime.sendMessage({ type: "STOP_CHAT_AGENT" }, () => {});
    setChatRunningState(false);
  }
  chrome.runtime.sendMessage({ type: "REJECT_CHAT_ACTION" }, () => {});
  let sess = getActiveSession();
  if (!sess) {
    sess = { id: `chat-${Date.now()}`, title: "New Chat", messages: [] };
    chatSessions.unshift(sess);
    activeChatSessionId = sess.id;
  } else {
    sess.messages = [];
    sess.title = "New Chat";
  }
  activeChatPendingBubble = null;
  activeChatPendingSteps = [];
  hideApprovalCard();
  pageInspectorDrawer?.classList.add("hidden");
  lastReadPageSnapshot = null;
  if (chatInput) chatInput.value = "";
  await saveChatSessions();
  renderChatSessionSelector();
  renderChatThread();
  chatInput?.focus();
  showToast("Chat cleared! Ready for new instructions.", "success", 2400);
});

chatSessionSelect?.addEventListener("change", async () => {
  activeChatSessionId = chatSessionSelect.value;
  hideApprovalCard();
  await saveChatSessions();
  renderChatThread();
});

document.querySelectorAll(".starter-chip").forEach((chip) => {
  chip.addEventListener("click", () => {
    if (chip.dataset.screenshot === "1" && chkChatScreenshot) {
      chkChatScreenshot.checked = true;
    }
    sendChatPrompt(chip.dataset.prompt || chip.textContent);
  });
});

btnApproveChatAction?.addEventListener("click", () => {
  const sessionId = pendingApprovalSessionId;
  hideApprovalCard();
  pendingApprovalSessionId = null;
  createPendingAssistantBubble();
  setChatRunningState(true);
  chrome.runtime.sendMessage({ type: "APPROVE_CHAT_ACTION", sessionId }, () => {});
});

btnRejectChatAction?.addEventListener("click", () => {
  const sessionId = pendingApprovalSessionId;
  hideApprovalCard();
  pendingApprovalSessionId = null;
  chrome.runtime.sendMessage({ type: "REJECT_CHAT_ACTION", sessionId }, () => {});
});

function formatInspectorSnapshot(res) {
  const pc = res?.pageContent || {};
  const rev = res?.review || {};
  const parts = [];
  if (res?.url) parts.push(`URL: ${res.url}`);
  if (pc.selectedText) parts.push(`Selected: ${pc.selectedText}`);
  if (Array.isArray(pc.visibleResults) && pc.visibleResults.length) {
    parts.push(`\n--- Visible Results / Cards (${pc.visibleResults.length}) ---`);
    pc.visibleResults.slice(0, 12).forEach((r, i) => {
      parts.push(`${i + 1}. ${r.title || r.text?.slice(0, 80) || "Card"}${r.link ? ` [${r.link}]` : ""}\n   ${(r.snippet || r.text || "").slice(0, 180)}`);
    });
  }
  if (Array.isArray(rev.filledFields) && rev.filledFields.length) {
    parts.push(`\n--- Filled Inputs (${rev.filledFields.length}) ---`);
    rev.filledFields.slice(0, 12).forEach((f) => parts.push(`• ${f.question || f.label || "Field"}: ${f.value}`));
  }
  if (Array.isArray(rev.missingRequired) && rev.missingRequired.length) {
    parts.push(`\n--- Missing Required (${rev.missingRequired.length}) ---`);
    rev.missingRequired.forEach((f) => parts.push(`⚠ ${f.question || f.label || "Field"} (${f.reason || f.type || "empty"})`));
  }
  if (Array.isArray(rev.alerts) && rev.alerts.length) {
    parts.push(`\n--- Validation Alerts ---\n${rev.alerts.join("\n")}`);
  }
  if (pc.mainText) {
    parts.push(`\n--- Page Readable Text ---\n${pc.mainText}`);
  }
  if (Array.isArray(res?.iframeContents) && res.iframeContents.length) {
    res.iframeContents.forEach((fr, idx) => {
      parts.push(`\n--- Embedded Frame ${idx + 1} (${fr.frameUrl || ""}) ---\n${(fr.mainText || "").slice(0, 3000)}`);
    });
  }
  return parts.join("\n");
}

btnReadPageNow?.addEventListener("click", async () => {
  if (!pageInspectorDrawer) return;
  btnReadPageNow.disabled = true;
  btnReadPageNow.textContent = "⏳ Reading...";
  const tabObj = await getActiveBrowserTab();
  const tabId = tabObj?.id || null;
  chrome.runtime.sendMessage({ type: "READ_ACTIVE_TAB_DATA", payload: { tabId } }, (res) => {
    btnReadPageNow.disabled = false;
    btnReadPageNow.textContent = "📖 Read Page";
    pageInspectorDrawer.classList.remove("hidden");
    if (chrome.runtime.lastError || !res?.ok) {
      lastReadPageSnapshot = null;
      if (pageInspectorSummary) pageInspectorSummary.textContent = res?.error || chrome.runtime.lastError?.message || "Could not read tab.";
      if (pageInspectorText) pageInspectorText.textContent = "Make sure an http/https webpage is active, then click Read Page again.";
      return;
    }
    lastReadPageSnapshot = res;
    const resCount = res.pageContent?.visibleResults?.length || 0;
    const fillCount = res.review?.filledFields?.length || 0;
    const missCount = res.review?.missingRequired?.length || 0;
    const textLen = (res.pageContent?.mainText || "").length;
    if (pageInspectorSummary) {
      pageInspectorSummary.textContent = `${(res.title || "Opened Tab").slice(0, 28)} • ${textLen} chars • ${resCount} cards • ${fillCount} filled${missCount ? ` • ${missCount} missing` : ""}`;
    }
    if (pageInspectorText) {
      pageInspectorText.textContent = formatInspectorSnapshot(res) || "(No readable text detected on this page)";
    }
  });
});

btnCloseInspector?.addEventListener("click", () => {
  pageInspectorDrawer?.classList.add("hidden");
});

btnAskAboutPageData?.addEventListener("click", () => {
  if (!lastReadPageSnapshot) {
    sendChatPrompt("Read all content, cards, and form fields on this opened tab and summarize what is here.");
    return;
  }
  const digest = formatInspectorSnapshot(lastReadPageSnapshot).slice(0, 5000);
  sendChatPrompt(`Here is the extracted page data from the opened tab:\n\n${digest}\n\nAnalyze this content, highlight the best matching results or required fields for my profile, and tell me what to do next.`);
});

btnReviewPageNow?.addEventListener("click", () => {
  sendChatPrompt("Review all current selections, form values, and visible output on this opened page against my profile & rules. Report any mismatches, missing required fields, or validation errors, and fix them.");
});

// ✍️ 1-Click Auto-Read Job from Webpage & Generate Cover Letter
btnReadAndGenerateCL.addEventListener("click", async () => {
  const { geminiApiKey, nvidiaApiKey, aiProviderMode, aiEffort, aiModel, nvidiaModel, userProfile, globalCustomInstructions: savedGlobal } = await chrome.storage.local.get([
    "geminiApiKey",
    "nvidiaApiKey",
    "aiProviderMode",
    "aiEffort",
    "aiModel",
    "nvidiaModel",
    "userProfile",
    "globalCustomInstructions"
  ]);

  if (!geminiApiKey && !nvidiaApiKey) {
    alert("Please enter your NVIDIA NIM and/or Google Gemini API Key in the Settings tab first!");
    switchToTab("tab-settings");
    return;
  }

  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) {
    alert("No active webpage found.");
    return;
  }

  btnReadAndGenerateCL.disabled = true;
  btnReadAndGenerateCL.innerText = "📖 Reading Job Posting from Page...";

  try {
    await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      files: ["content.js"]
    }).catch(() => {});

    const details = await chrome.tabs.sendMessage(tab.id, { type: "GET_JOB_DETAILS" });
    if (!details) throw new Error("Could not read details from this page.");

    clTargetRole.value = details.title || "";
    clCompany.value = details.company || "";
    clDescription.value = details.description || "";

    btnReadAndGenerateCL.innerText = "✍️ Tailoring Cover Letter...";

    const customInstructions = clCustomInstructions.value.trim();
    chrome.runtime.sendMessage(
      {
        type: "GENERATE_COVER_LETTER",
        payload: {
          role: details.title,
          company: details.company,
          description: details.description,
          customInstructions: customInstructions,
          userProfile: userProfile || DEFAULT_PROFILE,
          config: {
            apiKey: geminiApiKey,
            geminiApiKey,
            nvidiaApiKey,
            providerMode: aiProviderMode || "auto",
            effort: aiEffort || aiEffortSelect?.value || "high",
            model: normalizeUiGeminiModel(aiModel || aiModelSelect?.value),
            nvidiaModel: nvidiaModel || nvidiaModelSelect?.value,
            globalInstructions: savedGlobal || ""
          }
        }
      },
      (res) => {
        btnReadAndGenerateCL.disabled = false;
        btnReadAndGenerateCL.innerText = "📖 Read Job from Page & Generate";

        if (res && res.coverLetter) {
          clOutput.value = res.coverLetter;
          clResultArea.classList.remove("hidden");
          clResultArea.scrollIntoView({ behavior: "smooth" });
          appendLog(`Cover letter tailored for ${details.title} at ${details.company}!`, "success");
        } else {
          alert(`Error generating cover letter: ${res?.error || "Unknown error"}`);
        }
      }
    );
  } catch (err) {
    btnReadAndGenerateCL.disabled = false;
    btnReadAndGenerateCL.innerText = "📖 Read Job from Page & Generate";
    alert(`Could not extract job from page: ${err.message}. You can type it into the fields manually.`);
  }
});

// Regenerate using the inputs currently in the boxes
btnGenerateCoverLetter.addEventListener("click", async () => {
  const role = clTargetRole.value.trim();
  const company = clCompany.value.trim();
  const desc = clDescription.value.trim();

  const { geminiApiKey, nvidiaApiKey, aiProviderMode, aiEffort, aiModel, nvidiaModel, userProfile, globalCustomInstructions: savedGlobal } = await chrome.storage.local.get([
    "geminiApiKey",
    "nvidiaApiKey",
    "aiProviderMode",
    "aiEffort",
    "aiModel",
    "nvidiaModel",
    "userProfile",
    "globalCustomInstructions"
  ]);

  if (!geminiApiKey && !nvidiaApiKey) {
    alert("Please enter your NVIDIA NIM and/or Google Gemini API Key in the Settings tab first!");
    switchToTab("tab-settings");
    return;
  }

  btnGenerateCoverLetter.disabled = true;
  btnGenerateCoverLetter.innerText = "⏳ Drafting Tailored Cover Letter...";

  const customInstructions = clCustomInstructions.value.trim();
  chrome.runtime.sendMessage(
    {
      type: "GENERATE_COVER_LETTER",
      payload: {
        role,
        company,
        description: desc,
        customInstructions: customInstructions,
        userProfile: userProfile || DEFAULT_PROFILE,
        config: {
          apiKey: geminiApiKey,
          geminiApiKey,
          nvidiaApiKey,
          providerMode: aiProviderMode || "auto",
          effort: aiEffort || aiEffortSelect?.value || "high",
          model: normalizeUiGeminiModel(aiModel || aiModelSelect?.value),
          nvidiaModel: nvidiaModel || nvidiaModelSelect?.value,
          globalInstructions: savedGlobal || ""
        }
      }
    },
    (res) => {
      btnGenerateCoverLetter.disabled = false;
      btnGenerateCoverLetter.innerText = "🔄 Regenerate with Above Details";

      if (res && res.coverLetter) {
        clOutput.value = res.coverLetter;
        clResultArea.classList.remove("hidden");
        clResultArea.scrollIntoView({ behavior: "smooth" });
        appendLog(`Cover letter created for ${role || "Job"} at ${company || "Company"}!`, "success");
      } else {
        alert(`Error generating cover letter: ${res?.error || "Unknown error"}`);
      }
    }
  );
});

// 📄 Download Cover Letter as Executive PDF
btnDownloadPDF.addEventListener("click", async () => {
  const text = clOutput.value.trim();
  if (!text) {
    showToast("Please generate a cover letter first.", "warn");
    return;
  }

  const { userProfile: storedProfile } = await chrome.storage.local.get(["userProfile"]);
  const p = { ...DEFAULT_PROFILE, ...(storedProfile || {}) };
  const fullName = p.fullName || `${p.firstName || "Manthanraj"} ${p.lastName || "Patil"}`.trim();
  const phone = p.phone || "+91-7038991421";
  const email = p.email || "patilmanthanraje@gmail.com";
  const location = p.location || "Pune, Maharashtra, India";
  const linkedIn = p.linkedIn || "";
  const portfolio = p.portfolio || "";

  const escapeRx = (s) => String(s || "").replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const company = clCompany.value.trim() || "Company";
  let bodyText = text.trim();
  for (const hdr of [fullName, phone, email, location.split(",")[0]]) {
    if (hdr && hdr.trim().length > 2) {
      bodyText = bodyText.replace(new RegExp(`^(?:${escapeRx(hdr.trim())}[^\\n]*\\n*)+`, "i"), "");
    }
  }
  bodyText = bodyText.replace(/^(LinkedIn:[^\n]*\n*)+/i, "");
  bodyText = bodyText.replace(/^(GitHub:[^\n]*\n*)+/i, "");
  bodyText = bodyText.trim();

  const printWindow = window.open("", "_blank");
  if (!printWindow) {
    showToast("Popup blocked — allow popups for the extension to print/save PDF.", "warn");
    return;
  }
  const safeHref = (raw) => {
    const u = /^https?:\/\//i.test(raw) ? raw : `https://${raw}`;
    return escapeHtml(u);
  };
  const displayHost = (raw) => escapeHtml(String(raw || "").replace(/^https?:\/\/(www\.)?/i, ""));
  const contactParts = [
    escapeHtml(phone),
    `<a href="mailto:${escapeHtml(email)}">${escapeHtml(email)}</a>`,
    ...(linkedIn ? [`<a href="${safeHref(linkedIn)}">${displayHost(linkedIn)}</a>`] : []),
    ...(portfolio ? [`<a href="${safeHref(portfolio)}">${displayHost(portfolio)}</a>`] : [])
  ];

  printWindow.document.write(`
    <!DOCTYPE html>
    <html lang="en">
    <head>
      <meta charset="UTF-8">
      <title>${escapeHtml(fullName.replace(/[^a-zA-Z0-9]/g, "_"))}_Cover_Letter_${escapeHtml(company.replace(/[^a-zA-Z0-9]/g, "_"))}</title>
      <style>
        @page { size: letter; margin: 0.8in 0.9in; }
        * { box-sizing: border-box; margin: 0; padding: 0; }
        body { font-family: 'Lato', 'Segoe UI', -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif; color: #1a202c; line-height: 1.55; font-size: 10.5pt; background: #fff; padding: 24px; }
        .header-center { text-align: center; margin-bottom: 8px; }
        .name { font-size: 22pt; font-weight: 700; letter-spacing: 0.5px; color: #0f172a; margin-bottom: 4px; }
        .contact-line { font-size: 9.5pt; color: #475569; margin-bottom: 2px; }
        .contact-line a { color: #2563eb; text-decoration: none; }
        .divider { border: none; border-top: 1px solid #cbd5e1; margin: 10px 0 16px 0; }
        .letter-content { white-space: pre-wrap; font-size: 10.5pt; text-align: justify; color: #1e293b; }
        @media print { body { padding: 0; } }
      </style>
    </head>
    <body>
      <div class="header-center">
        <div class="name">${escapeHtml(fullName)}</div>
        <div class="contact-line">${contactParts.join(" &bull; ")}</div>
        <div class="contact-line">${escapeHtml(location)}</div>
      </div>
      <hr class="divider">
      <div class="letter-content">${escapeHtml(bodyText)}</div>
      <script>window.onload = function() { setTimeout(function() { window.print(); }, 300); };<\/script>
    </body>
    </html>
  `);
  printWindow.document.close();
});

btnCopyCoverLetter.addEventListener("click", () => {
  navigator.clipboard.writeText(clOutput.value);
  showToast("Cover letter copied to clipboard!", "success", 2400);
});

btnPasteCoverLetter.addEventListener("click", async () => {
  const tab = await getActiveBrowserTab();
  if (!tab || !tab.id) {
    showToast("Open a webpage first to paste.", "warn");
    return;
  }

  chrome.tabs.sendMessage(
    tab.id,
    { type: "PASTE_COVER_LETTER", text: clOutput.value },
    (res) => {
      if (res && res.success) {
        showToast("Cover letter pasted into the page!", "success");
      } else {
        showToast("Could not locate a cover letter textarea on this page. Please paste manually.", "warn");
      }
    }
  );
});

// Q&A Memory Management + Import/Export
async function loadQAMemory() {
  let { qaMemory } = await chrome.storage.local.get(["qaMemory"]);
  if (!qaMemory || !Array.isArray(qaMemory) || qaMemory.length === 0) {
    qaMemory = DEFAULT_QA_MEMORY;
    await chrome.storage.local.set({ qaMemory });
  }
  currentQAMemory = qaMemory;
  renderQAList(currentQAMemory);
}

function renderQAList(items) {
  qaList.innerHTML = "";
  qaCountBadge.innerText = `${items.length} questions remembered`;

  if (items.length === 0) {
    qaList.innerHTML = `<div style="text-align:center; padding: 20px; color: var(--text-secondary);">No questions saved yet. Fill out any application form and answers will be saved automatically!</div>`;
    return;
  }

  items.forEach((item) => {
    const card = document.createElement("div");
    card.className = "qa-card";
    const badge = item.source === "user"
      ? `<span style="font-size:9px; color:#10b981; border:1px solid rgba(16,185,129,0.4); border-radius:4px; padding:1px 4px; white-space:nowrap;">Saved</span>`
      : "";
    card.innerHTML = `
      <div class="qa-card-header">
        <span class="qa-question">❓ ${escapeHtml(item.question)}</span>
        ${badge}
      </div>
      <div class="qa-answer">💬 ${escapeHtml(item.answer)}</div>
      <div class="qa-card-actions">
        <button class="btn btn-sm btn-secondary btn-edit-qa" data-id="${escapeHtml(item.id)}">Edit</button>
        <button class="btn btn-sm btn-secondary btn-delete-qa" data-id="${escapeHtml(item.id)}">🗑️</button>
      </div>
    `;
    qaList.appendChild(card);
  });

  document.querySelectorAll(".btn-edit-qa").forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = currentQAMemory.find((q) => q.id === btn.dataset.id);
      if (item) {
        activeEditingQAId = item.id;
        qaEditorTitle.innerText = "Edit Question & Answer";
        qaQuestion.value = item.question;
        qaAnswer.value = item.answer;
        qaEditor.classList.remove("hidden");
        qaEditor.scrollIntoView({ behavior: "smooth" });
      }
    });
  });

  document.querySelectorAll(".btn-delete-qa").forEach((btn) => {
    btn.addEventListener("click", async () => {
      currentQAMemory = currentQAMemory.filter((q) => q.id !== btn.dataset.id);
      await chrome.storage.local.set({ qaMemory: currentQAMemory });
      renderQAList(currentQAMemory);
      appendLog("Q&A entry removed from memory.", "info");
      showToast("Q&A entry removed.", "info", 2200);
    });
  });
}

searchQA.addEventListener("input", () => {
  const query = searchQA.value.toLowerCase().trim();
  if (!query) {
    renderQAList(currentQAMemory);
    return;
  }
  const filtered = currentQAMemory.filter(
    (q) => q.question.toLowerCase().includes(query) || q.answer.toLowerCase().includes(query)
  );
  renderQAList(filtered);
});

btnNewQA.addEventListener("click", () => {
  activeEditingQAId = null;
  qaEditorTitle.innerText = "Add Question & Answer";
  qaQuestion.value = "";
  qaAnswer.value = "";
  qaEditor.classList.remove("hidden");
});

btnCancelQA.addEventListener("click", () => {
  qaEditor.classList.add("hidden");
});

if (btnSanitizeQA) {
  btnSanitizeQA.addEventListener("click", async () => {
    let removed = 0;
    const cleaned = currentQAMemory.filter((item) => {
      const qLow = String(item?.question || "").toLowerCase();
      const ans = String(item?.answer ?? "").trim();
      const isExp = /\b(experience|exp\b|yrs?\b|years?\b|how\s+long)\b/i.test(qLow) &&
        !/\b(salary|ctc|compensation|notice|age|birth|dob|graduat|passing|gpa|cgpa|percent|10th|12th|phone|pin)\b/i.test(qLow);
      if (item?.source !== "user" && isExp && /^\d+(?:\.\d+)?$/.test(ans) && parseFloat(ans) > 1.5 && parseFloat(ans) !== 6) {
        removed++;
        return false;
      }
      return true;
    });
    if (removed > 0) {
      currentQAMemory = cleaned;
      await chrome.storage.local.set({ qaMemory: currentQAMemory });
      renderQAList(currentQAMemory);
      appendLog(`🧹 Removed ${removed} stale numeric experience entry/entries from Q&A Memory.`, "success");
    } else {
      appendLog("Q&A Memory is already clean — no stale numeric experience guesses found.", "info");
    }
  });
}

btnSaveQA.addEventListener("click", async () => {
  const q = qaQuestion.value.trim();
  const a = qaAnswer.value.trim();
  if (!q || !a) {
    showToast("Please provide both the question and your answer.", "warn");
    return;
  }

  if (activeEditingQAId) {
    currentQAMemory = currentQAMemory.map((item) => {
      if (item.id === activeEditingQAId) {
        return { ...item, question: q, answer: a, source: "user", timestamp: Date.now() };
      }
      return item;
    });
  } else {
    currentQAMemory.unshift({
      id: `qa-${Date.now()}`,
      question: q,
      answer: a,
      source: "user",
      timestamp: Date.now()
    });
  }

  await chrome.storage.local.set({ qaMemory: currentQAMemory });
  qaEditor.classList.add("hidden");
  renderQAList(currentQAMemory);
  appendLog(`Saved Q&A: "${q.slice(0, 35)}..."`, "success");
  showToast("Q&A saved to Memory.", "success", 2200);
});

function triggerImportPicker() {
  if (importDataFile) {
    importDataFile.value = "";
    importDataFile.click();
  }
}

async function handleExportJson() {
  chrome.runtime.sendMessage({ type: "EXPORT_EXTENSION_DATA", payload: { includeKeys: false } }, (res) => {
    if (!res?.ok || !res.bundle) {
      showToast(`Export failed: ${res?.error || "Unknown error"}`, "error");
      return;
    }
    const blob = new Blob([JSON.stringify(res.bundle, null, 2)], { type: "application/json" });
    const objUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = objUrl;
    a.download = `autopilot_ai_backup_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(objUrl), 1000);
    showToast("Backup JSON downloaded!", "success", 2400);
  });
}

btnImportDataMem?.addEventListener("click", triggerImportPicker);
btnImportDataSettings?.addEventListener("click", triggerImportPicker);
btnExportDataMem?.addEventListener("click", handleExportJson);
btnExportDataSettings?.addEventListener("click", handleExportJson);

importDataFile?.addEventListener("change", async (e) => {
  const file = e.target?.files?.[0];
  if (!file) return;
  try {
    const raw = await file.text();
    const bundle = JSON.parse(raw);
    chrome.runtime.sendMessage({ type: "IMPORT_EXTENSION_DATA", payload: bundle }, async (res) => {
      if (!res?.ok) {
        showToast(`Import failed: ${res?.error || "Invalid JSON"}`, "error");
        return;
      }
      await loadProfile();
      await loadQAMemory();
      await loadLearnedLessons();
      await loadSettings();
      showToast(`Imported ${res.qaAdded} Q&A entries (total ${res.totalQa}). Profile & settings merged!`, "success");
    });
  } catch (err) {
    showToast(`Could not read JSON file: ${err.message}`, "error");
  }
});

btnSyncWorkspaceMem?.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "SYNC_WORKSPACE_ANSWERS" }, async (res) => {
    if (!res?.ok) {
      showToast(res?.error || "Local sync server offline (run start_sync_server.bat first).", "warn");
      return;
    }
    await loadQAMemory();
    appendLog(`Synced ${res.count} preset answers from apply_answers.json`, "success");
    showToast(`Synced ${res.count} preset answers!`, "success", 2400);
  });
});

async function loadLearnedLessons() {
  const { learnedLessons = [] } = await chrome.storage.local.get(["learnedLessons"]);
  currentLearnedLessons = Array.isArray(learnedLessons) ? learnedLessons : [];
  renderLearnedLessons(currentLearnedLessons);
}

function renderLearnedLessons(items = []) {
  if (!lessonsList) return;
  currentLearnedLessons = Array.isArray(items) ? items : [];
  if (lessonsCountBadge) {
    lessonsCountBadge.textContent = `${currentLearnedLessons.length} rule${currentLearnedLessons.length === 1 ? "" : "s"} learned`;
  }
  lessonsList.innerHTML = "";
  if (currentLearnedLessons.length === 0) {
    lessonsList.innerHTML = `<div style="font-size:11px; color:var(--text-secondary); padding:6px 0;">Rules learned from your edits &amp; 👎 feedback appear here automatically.</div>`;
    return;
  }
  currentLearnedLessons.forEach((les) => {
    const row = document.createElement("div");
    row.className = "lesson-card";
    row.innerHTML = `
      <div style="flex:1;">
        <div class="lesson-meta">${escapeHtml(les.domain || "general")} • ${escapeHtml(les.source || "auto")}</div>
        <div>${escapeHtml(les.rule || "")}</div>
      </div>
      <button type="button" class="btn btn-sm btn-secondary btn-del-lesson" data-id="${escapeHtml(les.id)}" title="Delete rule">🗑️</button>
    `;
    lessonsList.appendChild(row);
  });
  lessonsList.querySelectorAll(".btn-del-lesson").forEach((btn) => {
    btn.addEventListener("click", () => {
      chrome.runtime.sendMessage({ type: "DELETE_LEARNED_LESSON", payload: { id: btn.dataset.id } }, (res) => {
        if (Array.isArray(res?.learnedLessons)) renderLearnedLessons(res.learnedLessons);
      });
    });
  });
}

btnClearLessons?.addEventListener("click", () => {
  chrome.runtime.sendMessage({ type: "CLEAR_LEARNED_LESSONS" }, (res) => {
    renderLearnedLessons(res?.learnedLessons || []);
    showToast("Auto-learned rules reset.", "info");
  });
});

let uiApplyToken = 0;

// Shared launcher for Tab Auto-Fill & Jobhunt Feed Runner
async function launchApplyAgent(messageType, extraPayload = {}) {
  const token = ++uiApplyToken;
  const {
    geminiApiKey,
    nvidiaApiKey,
    aiProviderMode,
    aiEffort,
    aiModel,
    nvidiaModel,
    maxSteps,
    stepDelay,
    userProfile,
    qaMemory,
    globalCustomInstructions: savedGlobal
  } = await chrome.storage.local.get([
    "geminiApiKey",
    "nvidiaApiKey",
    "aiProviderMode",
    "aiEffort",
    "aiModel",
    "nvidiaModel",
    "maxSteps",
    "stepDelay",
    "userProfile",
    "qaMemory",
    "globalCustomInstructions"
  ]);

  if (!geminiApiKey && !nvidiaApiKey) {
    alert("Please enter your NVIDIA NIM and/or Google Gemini API Key in the Settings tab first!");
    switchToTab("tab-settings");
    return;
  }

  let targetTabId = extraPayload.targetTabId || null;
  if (messageType === "START_AUTO_APPLY" && !targetTabId && chrome.tabs?.query) {
    try {
      const tabs = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
      const active = (tabs || []).find((t) => t?.url && /^https?:/i.test(t.url)) || tabs?.[0];
      if (active?.id) targetTabId = active.id;
    } catch (e) {}
  }

  const prompt = taskPrompt.value.trim();
  const liveGlobal = globalCustomInstructions ? globalCustomInstructions.value.trim() : (savedGlobal || "");
  setRunningState(true);

  chrome.runtime.sendMessage({
    type: messageType,
    payload: {
      ...extraPayload,
      ...(targetTabId ? { targetTabId } : {}),
      prompt,
      userProfile: { ...DEFAULT_PROFILE, ...(userProfile || {}) },
      qaMemory: qaMemory || [],
      config: {
        apiKey: geminiApiKey,
        geminiApiKey,
        nvidiaApiKey,
        providerMode: aiProviderMode || "auto",
        effort: aiEffort || aiEffortSelect?.value || "high",
        model: normalizeUiGeminiModel(aiModel || aiModelSelect?.value),
        nvidiaModel: nvidiaModel || nvidiaModelSelect?.value,
        globalInstructions: liveGlobal,
        maxSteps: parseInt(maxSteps || maxStepsInput?.value, 10) || 22,
        stepDelay: parseInt(stepDelay || stepDelayInput?.value, 10) || 800
      }
    }
  }, (res) => {
    if (token !== uiApplyToken) return;
    if (chrome.runtime.lastError || res?.started === false) {
      appendLog(res?.error || chrome.runtime.lastError?.message || "Failed to start agent.", "error");
      setRunningState(false);
    }
  });
}

btnAutoFill.addEventListener("click", () => launchApplyAgent("START_AUTO_APPLY"));
if (btnRunFeed) {
  btnRunFeed.addEventListener("click", () => {
    const directEl = document.getElementById("feedDirectOnly");
    const limitEl = document.getElementById("feedLimit");
    const directOnly = directEl ? directEl.checked : true;
    const limit = Math.max(1, Math.min(75, parseInt(limitEl?.value, 10) || 25));
    launchApplyAgent("START_FEED_RUNNER", { limit, directOnly });
  });
}

btnStopAgent.addEventListener("click", () => {
  const token = ++uiApplyToken;
  btnStopAgent.disabled = true;
  chrome.runtime.sendMessage({ type: "STOP_AGENT" }, () => {
    if (token === uiApplyToken) setRunningState(false);
  });
});

btnSkipJob.addEventListener("click", () => {
  btnSkipJob.disabled = true;
  chrome.runtime.sendMessage({ type: "SKIP_FEED_JOB", feedItemId: currentFeedItemId }, (res) => {
    if (chrome.runtime.lastError || !res?.skipped) {
      appendLog(chrome.runtime.lastError?.message || "That job is no longer active.", "warn");
    }
  });
});

if (btnSaveApplied) {
  btnSaveApplied.addEventListener("click", () => {
    checkCurrentTabSubmission(true);
  });
}

function setRunningState(isRunning, feedItemId = null) {
  currentFeedItemId = isRunning ? feedItemId : null;
  btnSkipJob.disabled = !currentFeedItemId;
  if (isRunning) {
    statusPill.textContent = "Running";
    statusPill.className = "status-pill running";
    btnAutoFill.disabled = true;
    if (btnRunFeed) btnRunFeed.disabled = true;
    btnStopAgent.disabled = false;
  } else {
    statusPill.textContent = "Idle";
    statusPill.className = "status-pill idle";
    btnAutoFill.disabled = false;
    if (btnRunFeed) btnRunFeed.disabled = false;
    btnStopAgent.disabled = true;
  }
}

// Background event listener: Live updates for Chat, Apply Log, and Q&A Memory
chrome.runtime.onMessage.addListener((message) => {
  if (message.type === "AGENT_LOG") {
    appendLog(message.text, message.level);
  } else if (message.type === "AGENT_STATUS") {
    setRunningState(message.status === "running", message.feedItemId);
  } else if (message.type === "CHAT_STATUS") {
    setChatRunningState(message.status === "running");
  } else if (message.type === "CHAT_STEP_EVENT") {
    if (message.sessionId && activeChatSessionId && message.sessionId !== activeChatSessionId) return;
    if (message.step) {
      activeChatPendingSteps.push(message.step);
      if (activeChatPendingBubble) {
        const stepsBox = activeChatPendingBubble.querySelector(".chat-steps");
        if (stepsBox) {
          stepsBox.classList.remove("hidden");
          stepsBox.innerHTML = activeChatPendingSteps.map((st) => {
            const cls = st.status === "thought" ? "thought" : (st.status === "warn" ? "warn" : "");
            return `<div class="chat-step-row ${cls}"><span>${escapeHtml(st.icon || "•")}</span><span>${escapeHtml(st.label || "")}</span></div>`;
          }).join("");
          chatMessages.scrollTop = chatMessages.scrollHeight;
        }
      }
    }
  } else if (message.type === "CHAT_APPROVAL_NEEDED") {
    if (message.sessionId && activeChatSessionId && message.sessionId !== activeChatSessionId) return;
    showApprovalCard(message.summary || "Confirm final action", message.sessionId);
  } else if (message.type === "CHAT_TURN_COMPLETE") {
    setChatRunningState(false);
    activeChatPendingBubble = null;
    const session = chatSessions.find((s) => s.id === message.sessionId) || getActiveSession();
    if (session && (message.message || message.error)) {
      session.messages.push({
        role: "assistant",
        text: message.message || `Error: ${message.error}`,
        provider: message.provider || "",
        model: message.model || "",
        url: message.url || "",
        steps: message.steps || activeChatPendingSteps,
        ts: Date.now()
      });
      activeChatPendingSteps = [];
      saveChatSessions();
      renderChatThread();
    }
    if (message.awaitingApproval && message.approvalSummary) {
      showApprovalCard(message.approvalSummary, message.sessionId);
    }
  } else if (message.type === "QA_MEMORY_UPDATED") {
    currentQAMemory = message.qaMemory;
    renderQAList(currentQAMemory);
    if (message.newAddedCount > 0) {
      appendLog(`🧠 Auto-learned ${message.newAddedCount} new question(s) from webpage!`, "success");
    }
  } else if (message.type === "LESSONS_UPDATED") {
    renderLearnedLessons(message.learnedLessons || []);
  }
});
