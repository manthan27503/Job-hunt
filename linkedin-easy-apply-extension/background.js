// background.js - Dedicated LinkedIn Easy Apply Orchestrator, AI Screening Solver & Bridge Sync

const BRIDGE_URL = "http://127.0.0.1:8765";

// ┌─────────────────────────────────────────────────────────────────────
// │  NVIDIA NIM — sole LLM provider (Gemini removed)
// └─────────────────────────────────────────────────────────────────────
const NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions";

// Form auto-fill & LinkedIn Easy Apply: JSON actions + screening fields
const NVIDIA_FORM_FILLER_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b";
const NVIDIA_FORM_FILLER_FALLBACKS = [
  "nvidia/nemotron-3.5-lightning-30b-a3b",
  "nvidia/nemotron-3.5-bolt-e4b",
  "nvidia/nemotron-3.5-super-vl-120b-a12b"
];

// Cover letter generation: long JD + banned-word constraints + prose quality
const NVIDIA_COVER_LETTER_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b";
const NVIDIA_COVER_LETTER_FALLBACKS = [
  "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "nvidia/nemotron-3-ultra-550b-a55b",
  "nvidia/nemotron-3.5-lightning-30b-a3b"
];

// Vision fallback for screenshots
const NVIDIA_VISION_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b";

const RETIRED_NVIDIA_MODEL_MAP = {
  "nvidia/nemotron-3-nano-30b-a3b": "nvidia/nemotron-3.5-lightning-30b-a3b",
  "nvidia/nvidia-nemotron-nano-9b-v2": "nvidia/nemotron-3.5-bolt-e4b",
  "nvidia/llama-3.3-nemotron-super-49b-v1.5": "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "nvidia/nemotron-3-super-120b-a12b": "nvidia/nemotron-3.5-super-vl-120b-a12b"
};

function resolveNvidiaModel(model) {
  const m = String(model || "").trim();
  return RETIRED_NVIDIA_MODEL_MAP[m] || m;
}

function stripThinkingBlocks(raw) {
  return String(raw || "")
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/<\/think>/gi, "")
    .trim();
}

function parseNvidiaJsonResponse(raw) {
  const withoutThink = stripThinkingBlocks(raw);
  try {
    return JSON.parse(withoutThink);
  } catch (err) {
    const unfenced = withoutThink.replace(/```(?:json)?/gi, "").replace(/```/g, "").trim();
    try {
      return JSON.parse(unfenced);
    } catch (err2) {
      const start = unfenced.indexOf("{");
      if (start !== -1) {
        let depth = 0;
        let inString = false;
        let escaped = false;
        for (let i = start; i < unfenced.length; i++) {
          const ch = unfenced[i];
          if (escaped) {
            escaped = false;
            continue;
          }
          if (ch === "\\" && inString) {
            escaped = true;
            continue;
          }
          if (ch === '"') {
            inString = !inString;
            continue;
          }
          if (!inString) {
            if (ch === "{") depth++;
            else if (ch === "}") {
              depth--;
              if (depth === 0) {
                return JSON.parse(unfenced.slice(start, i + 1));
              }
            }
          }
        }
      }
      throw err2;
    }
  }
}

const resumeCache = new Map();
let activeRunSerial = 0;
let activeAbortController = null;
const activeJobTabIds = new Set();
let activeRunContext = false;   // gates Q&A persistence & auto-accept to active application runs only
let activeAutomationTabId = null; // the LinkedIn tab currently being automated (screenshot / tab targeting)

chrome.runtime.onInstalled.addListener(() => {
  if (chrome.sidePanel && chrome.sidePanel.setPanelBehavior) {
    chrome.sidePanel.setPanelBehavior({ openPanelOnActionClick: true }).catch(() => {});
  }
  chrome.storage.local.get(["nvidiaModel"]).then(({ nvidiaModel }) => {
    const resolved = resolveNvidiaModel(nvidiaModel);
    if (nvidiaModel && resolved !== nvidiaModel) {
      chrome.storage.local.set({ nvidiaModel: resolved }).catch(() => {});
    }
  }).catch(() => {});
});

function notifyUI(type, payload = {}) {
  chrome.runtime.sendMessage({ type, ...payload }).catch(() => {});
}

function logToUI(text, level = "info") {
  notifyUI("LINKEDIN_LOG", { data: { text, level } });
}

const SENSITIVE_REGEX = /otp|verification[-_\s]?code|passcode|\bpin\b|aadhaar|aadhar|\bpan\b|\bssn\b|social[-_\s]?security|passport|licen[sc]e|govt[-_\s]?id|bank[-_\s]?account|\bifsc\b|cvv|password/i;

function saveLearnedAnswers(pairs, { replaceExisting = undefined } = {}) {
  // Only persist Q&A during an active application run. Answers from unrelated
  // forms (or while idle) must never enter permanent memory.
  if (!activeRunContext) return;
  if (!Array.isArray(pairs) || pairs.length === 0) return;
  const safePairs = pairs.filter((p) => p && p.question && p.answer && !SENSITIVE_REGEX.test(`${p.question} ${p.answer}`));
  if (safePairs.length === 0) return;

  chrome.storage.local.get(["qaMemory", "replaceQaOnSave"]).then(({ qaMemory = [], replaceQaOnSave = true }) => {
    const shouldReplace = replaceExisting !== undefined ? replaceExisting : replaceQaOnSave;
    const updated = [...qaMemory];
    for (const pair of safePairs) {
      const qClean = pair.question.trim();
      const idx = updated.findIndex((x) => x.question.toLowerCase() === qClean.toLowerCase());
      if (idx >= 0) {
        if (replaceExisting) {
          updated[idx].answer = pair.answer;
          updated[idx].timestamp = Date.now();
          updated[idx].replacedAt = Date.now();
        }
      } else {
        updated.unshift({ id: `qa-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, question: qClean, answer: pair.answer, timestamp: Date.now() });
      }
    }
    chrome.storage.local.set({ qaMemory: updated.slice(0, 200) });
    notifyUI("QA_UPDATED", { qaMemory: updated.slice(0, 200) });
  });
}

async function getLinkedInTab(preferJobsPage = true, jobUrl = null) {
  const allTabs = await chrome.tabs.query({}).catch(() => []);
  // If a specific job URL is requested, find the tab showing that job.
  if (jobUrl) {
    const cleanTarget = jobUrl.toLowerCase().replace(/\/+$/, "");
    const match = allTabs.find((t) => t.url && t.url.toLowerCase().includes("linkedin.com/jobs/view/") && t.url.toLowerCase().replace(/\/+$/, "") === cleanTarget);
    if (match) return match;
    const targetId = extractJobIdFromUrl(jobUrl);
    if (targetId) {
      const matchId = allTabs.find((t) => t.url && extractJobIdFromUrl(t.url) === targetId);
      if (matchId) return matchId;
    }
  }
  const focused = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  const focusedJobs = focused.find((t) => t.url && t.url.includes("linkedin.com/jobs"));
  if (focusedJobs) return focusedJobs;

  if (preferJobsPage) {
    const anyJobs =
      allTabs.find((t) => t.active && t.url && t.url.includes("linkedin.com/jobs")) ||
      allTabs.find((t) => t.url && t.url.includes("linkedin.com/jobs"));
    if (anyJobs) return anyJobs;
  }

  return (
    focused.find((t) => t.url && t.url.includes("linkedin.com")) ||
    allTabs.find((t) => t.active && t.url && t.url.includes("linkedin.com")) ||
    allTabs.find((t) => t.url && t.url.includes("linkedin.com")) ||
    null
  );
}

function extractJobIdFromUrl(url) {
  if (!url) return "";
  const m = String(url).match(/(?:\/jobs\/view\/|currentJobId=)(\d{6,})/);
  return m ? m[1] : "";
}

// ┌─────────────────────────────────────────────────────────────────────
// │  NVIDIA NIM (Nemotron) — OpenAI-compatible chat completions
// │  Supports vision via image_url blocks when imageBase64 is provided
// └─────────────────────────────────────────────────────────────────────
async function callNVIDIA(apiKey, modelList, systemPrompt, userMessage, imageBase64 = null, signal = null) {
  let lastError = null;

  for (const model of modelList) {
    if (signal?.aborted) throw new Error("Stopped by user");
    try {
      const content = [];
      content.push({ type: "text", text: `${systemPrompt}\n\n${userMessage}` });
      if (imageBase64) {
        content.push({ type: "image_url", image_url: { url: `data:image/jpeg;base64,${imageBase64}` } });
      }

      const payload = {
        model,
        messages: [{ role: "user", content }],
        temperature: 0.1,
        max_tokens: 4096,
        stream: false,
        response_format: { type: "json_object" }
      };

      const response = await fetch(NVIDIA_CHAT_URL, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Authorization": `Bearer ${apiKey}`
        },
        signal,
        body: JSON.stringify(payload)
      });

      if (!response.ok) {
        let errorData = {};
        let bodyText = "";
        try {
          bodyText = await response.text();
          errorData = JSON.parse(bodyText).error || {};
        } catch (e) {
          errorData = { message: bodyText || `HTTP ${response.status}` };
        }
        const msg = errorData.message || `HTTP ${response.status}`;

        if (response.status === 401) {
          const err = new Error(`Authentication failed (401): NVIDIA rejected the API key. Check it in Profile & AI settings.`);
          err.fatal = true;
          throw err;
        }
        if (response.status === 403) {
          const err = new Error(`Access denied (403): NVIDIA refused the request for model "${model}". Check your API key or model access.`);
          err.fatal = true;
          throw err;
        }
        if (response.status === 429 || response.status === 503 || response.status >= 500 || response.status === 404 || response.status === 410 || msg.includes("high demand") || msg.includes("unavailable") || msg.includes("rate limit")) {
          notifyUI("LINKEDIN_LOG", { data: { text: `⚠️ NVIDIA ${model} unavailable (${response.status}): ${msg}. Trying next model...`, level: "warn" } });
          lastError = new Error(`Model or endpoint unavailable (${response.status}): ${msg}. This is not an API key problem.`);
          continue;
        }
        throw new Error(msg);
      }

      const result = await response.json();
      const rawText = result.choices?.[0]?.message?.content;
      const text = stripThinkingBlocks(rawText);
      if (!text) throw new Error("Empty response from NVIDIA model.");

      return parseNvidiaJsonResponse(rawText);
    } catch (err) {
      if (signal?.aborted || err.name === "AbortError") throw new Error("Stopped by user");
      lastError = err;
      const msg = (err.message || "").toLowerCase();
      if (err.fatal || msg.includes("api key") || msg.includes("unauthorized") || msg.includes("permission_denied")) throw err;
      continue;
    }
  }

  throw lastError || new Error("All NVIDIA models currently unavailable.");
}

// ┌─────────────────────────────────────────────────────────────────────
// │  Unified LLM dispatcher — NVIDIA only (Gemini removed)
// └─────────────────────────────────────────────────────────────────────
async function callLLM(config, systemPrompt, userMessage, imageBase64 = null, signal = null) {
  const apiKey = config.nvidiaApiKey;
  if (!apiKey) {
    throw new Error("No NVIDIA API key configured. Add it in Profile & AI settings.");
  }

  // Honor the model chosen in Settings (nvidiaModel), mapping any retired ID
  // to its live successor and falling back to task-compatible defaults.
  const taskDefaults = config.coverLetter ? NVIDIA_COVER_LETTER_FALLBACKS : NVIDIA_FORM_FILLER_FALLBACKS;
  const requestedModel = resolveNvidiaModel(config.nvidiaModel);
  const baseList = requestedModel
    ? [requestedModel, ...taskDefaults.filter((m) => m !== requestedModel)]
    : [...taskDefaults];
  const modelList = imageBase64
    ? [NVIDIA_VISION_MODEL, ...baseList.filter((m) => m !== NVIDIA_VISION_MODEL)]
    : baseList;

  return await callNVIDIA(apiKey, modelList, systemPrompt, userMessage, imageBase64, signal);
}

async function getResumePdf({ url = "", company = "", role = "", skills = "", filename = "" } = {}) {
  const stored = await chrome.storage.local.get(["preferredResumeFilename"]);
  const chosenFile = filename || (stored.preferredResumeFilename && stored.preferredResumeFilename !== "auto" ? stored.preferredResumeFilename : "");
  const cacheKey = `${chosenFile}|${url}|${company}|${role}`;
  if (resumeCache.has(cacheKey)) return resumeCache.get(cacheKey);
  try {
    const q = new URLSearchParams();
    if (url) q.set("url", url);
    if (company) q.set("company", company);
    if (role) q.set("role", role);
    if (skills) q.set("skills", skills.slice(0, 400));
    if (chosenFile) q.set("filename", chosenFile);
    const res = await fetch(`${BRIDGE_URL}/api/resume?${q.toString()}`);
    if (res.ok) {
      const data = await res.json();
      if (data && data.base64) {
        const entry = {
          filename: data.filename || "Manthanraj_resume-latest.pdf",
          mimeType: data.mimeType || "application/pdf",
          base64: data.base64,
          kind: data.kind || "",
          match_reason: data.match_reason || ""
        };
        if (resumeCache.size > 40) resumeCache.clear();
        resumeCache.set(cacheKey, entry);
        return entry;
      }
    }
  } catch (e) {}
  return null;
}

async function flushPendingLinkedInSyncs() {
  try {
    const { pendingLiSyncs = [] } = await chrome.storage.local.get(["pendingLiSyncs"]);
    if (!pendingLiSyncs.length) return;
    const remaining = [];
    for (const item of pendingLiSyncs) {
      try {
        const r = await fetch(`${BRIDGE_URL}/api/save_job`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(item)
        });
        if (!r.ok) remaining.push(item);
      } catch (e) {
        remaining.push(item);
      }
    }
    await chrome.storage.local.set({ pendingLiSyncs: remaining.slice(-80) });
  } catch (e) {}
}

async function saveOpportunityToStorage(opp) {
  if (!opp || !opp.title) return;
  const { savedOpportunities = [] } = await chrome.storage.local.get(["savedOpportunities"]);
  const updated = [...savedOpportunities];
  const existingIdx = updated.findIndex((x) =>
    (opp.id && x.id === opp.id) || (opp.url && x.url === opp.url) || (x.title === opp.title && x.company === opp.company)
  );
  if (existingIdx >= 0) {
    updated[existingIdx] = { ...updated[existingIdx], ...opp, updatedAt: Date.now() };
  } else {
    updated.unshift({ ...opp, id: opp.id || `li-${Date.now()}`, createdAt: Date.now() });
  }
  const trimmed = updated.slice(0, 200);
  await chrome.storage.local.set({ savedOpportunities: trimmed });
  notifyUI("OPPORTUNITY_UPDATED", { savedOpportunities: trimmed });

  try {
    await flushPendingLinkedInSyncs();
    // Non-Easy Apply jobs go through the harvest pipeline: save to jobs.csv,
    // generate a tailored one-page resume, and refresh the full HTML report
    // automatically (no `jobhunt run` needed). Easy Apply jobs use /api/save_job
    // so the applied outcome is recorded in applications.jsonl + the Applied tab.
    const endpoint = !opp.easyApply ? "/api/linkedin/harvest" : "/api/save_job";
    const r = await fetch(`${BRIDGE_URL}${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(opp)
    });
    const res = await r.json();
    if (res && res.saved) {
      const appliedTxt = res.applied ? "APPLIED in jobs.csv & applications.jsonl" : "jobs.csv";
      const resumeTxt = res.resume ? " + tailored resume" : "";
      logToUI(`📁 Synced to Jobhunt Dashboard (${appliedTxt}${resumeTxt}): "${opp.title}"`, "success");
      return;
    }
  } catch (e) {}
  if (opp.status === "APPLIED") {
    try {
      const { pendingLiSyncs = [] } = await chrome.storage.local.get(["pendingLiSyncs"]);
      pendingLiSyncs.push(opp);
      await chrome.storage.local.set({ pendingLiSyncs: pendingLiSyncs.slice(-80) });
    } catch (e) {}
  }
}

async function solveLinkedInModalFields({ jobTitle, company, fields, errors, userProfile, qaMemory, includeScreenshot, tabId }) {
  const { nvidiaApiKey, nvidiaModel, liCustomInstructions } = await chrome.storage.local.get([
    "nvidiaApiKey",
    "nvidiaModel",
    "liCustomInstructions"
  ]);
  const apiKey = nvidiaApiKey;
  if (!apiKey) return { answers: {}, skipped: "No NVIDIA API key configured" };

  let screenshotB64 = null;
  if (includeScreenshot && tabId) {
    // Only screenshot the tab we are actively automating, and only when it is
    // the visible/active tab in its window. captureVisibleTab(windowId) grabs
    // whatever tab happens to be front-most — never a different tab's content.
    const isAutomatedTab = tabId === activeAutomationTabId;
    if (isAutomatedTab) {
      try {
        const tab = await chrome.tabs.get(tabId);
        if (!tab || !tab.active) {
          logToUI("Screenshot skipped: automation tab is not the visible tab.", "warn");
        } else {
          const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 60 });
          screenshotB64 = dataUrl.replace(/^data:image\/\w+;base64,/, "");
        }
      } catch (e) {}
    }
  }

  const systemPrompt = `You are filling a LinkedIn Easy Apply modal for candidate ${userProfile?.firstName || "Manthanraj"} ${userProfile?.lastName || "Patil"}.
Return strict JSON: {"answers": {"<idx>": "<value>"}, "clickText": "<optional exact button text to click if needed>"}.
Rules:
- Entry-level 0-1 yrs / B.Tech IIT (ISM) Dhanbad / Growth & Data Analyst at Predis.ai.
- Experience with Google Docs, Google Sheets, or Excel: answer "0.5" if decimals are allowed (and no whole-number restriction/error is shown); if whole numbers/integers only are required, answer "1".
- Numeric years of experience for other known tools (Python, SQL, Power BI, Analytics, SEO, ML): "1". Unknown tools: "0" or "1".
- If validation error demands a whole number or decimal, output ONLY digits (e.g. "12" for LPA, "15" for notice days, "1" for years).
- Work auth in India: "Yes". Requires visa sponsorship: "No". Willing to relocate/hybrid: "Yes". Notice period: "${userProfile?.notice || "15"}". Expected CTC (LPA): "${userProfile?.ctc || "12"}".
- For select/radio/dropdowns, return one of the exact options listed.
${liCustomInstructions ? `\n🚨 CUSTOM USER INSTRUCTIONS (PRIORITIZE THESE):\n• ${liCustomInstructions}` : ""}`;

  const userMsg = `Job: ${jobTitle || ""} at ${company || ""}
Validation Errors: ${JSON.stringify(errors || [])}
Saved Q&A: ${JSON.stringify((qaMemory || []).slice(0, 25))}
Profile: ${JSON.stringify(userProfile || {})}
Unresolved Fields: ${JSON.stringify(fields || [])}`;

  const controller = new AbortController();
  activeAbortController = controller;

  try {
    const config = { nvidiaApiKey, nvidiaModel };
    const res = await callLLM(config, systemPrompt, userMsg, screenshotB64, controller.signal);
    if (res && res.answers && typeof res.answers === "object") {
      const pairs = [];
      for (const f of (fields || [])) {
        const ans = res.answers[String(f.idx)];
        if (ans !== undefined && ans !== null && String(ans).trim() && f.label) {
          pairs.push({ question: f.label, answer: String(ans).trim() });
        }
      }
      if (pairs.length > 0) saveLearnedAnswers(pairs);
      return { answers: res.answers, clickText: res.clickText || "" };
    }
  } catch (err) {
    return { answers: {}, error: err.message };
  } finally {
    if (activeAbortController === controller) activeAbortController = null;
  }
  return { answers: {} };
}

async function scanChildFramesForEasyApply(tabId) {
  try {
    const frames = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: () => {
        const isMain = window === window.top;
        const modal = document.querySelector('.jobs-easy-apply-modal, [data-test-modal-id="easy-apply-modal"], [role="dialog"], dialog');
        const applyBtn = Array.from(document.querySelectorAll('button, a')).find((el) => /easy apply|submit application/i.test(el.innerText || el.getAttribute("aria-label") || ""));
        return {
          href: window.location.href,
          isMain,
          hasModal: Boolean(modal),
          hasApplyOrSubmit: Boolean(applyBtn),
          inputsCount: document.querySelectorAll("input, select, textarea").length
        };
      }
    });
    return (frames || []).map((f) => ({ frameId: f.frameId, ...f.result }));
  } catch (e) {
    return [];
  }
}

async function sendToLinkedInTab(tabId, message) {
  const dispatch = () => new Promise((resolve, reject) => {
    chrome.tabs.sendMessage(tabId, message, (res) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
      } else {
        resolve(res || { ok: true });
      }
    });
  });

  await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] }).catch(() => {});
  try {
    return await dispatch();
  } catch (err) {
    await new Promise((r) => setTimeout(r, 180));
    await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] }).catch(() => {});
    return await dispatch();
  }
}

async function abortAllLinkedInTabs() {
  activeRunSerial++;
  if (activeAbortController) {
    try { activeAbortController.abort("stopped"); } catch (e) {}
    activeAbortController = null;
  }
  const tabs = await chrome.tabs.query({ url: "*://*.linkedin.com/*" }).catch(() => []);
  const tabIds = new Set([...activeJobTabIds, ...tabs.map((t) => t.id).filter(Boolean)]);
  await Promise.allSettled(
    Array.from(tabIds).map((tid) =>
      chrome.tabs.sendMessage(tid, { type: "ABORT_LINKEDIN_BATCH" }).catch(() => {})
    )
  );
  activeJobTabIds.clear();
}

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.type === "START_LINKEDIN_BATCH" || request.type === "APPLY_CURRENT_JOB" || request.type === "DIAGNOSE_PAGE") {
    const isStartCmd = request.type !== "DIAGNOSE_PAGE";
    const mySerial = isStartCmd ? ++activeRunSerial : activeRunSerial;
    const cmdMap = {
      START_LINKEDIN_BATCH: "EXECUTE_LINKEDIN_BATCH",
      APPLY_CURRENT_JOB: "EXECUTE_APPLY_CURRENT_JOB",
      DIAGNOSE_PAGE: "DIAGNOSE_LINKEDIN_PAGE"
    };

    (async () => {
      if (isStartCmd && activeAbortController) {
        try { activeAbortController.abort("superseded"); } catch (e) {}
        activeAbortController = null;
      }
      const jobUrl = request.payload && (request.payload.jobUrl || request.payload.url) || null;
      const tab = await getLinkedInTab(request.type === "START_LINKEDIN_BATCH", jobUrl);
      if (isStartCmd && mySerial !== activeRunSerial) {
        sendResponse({ ok: false, aborted: true, error: "Stopped before start completed." });
        return;
      }
      if (!tab || !tab.id) {
        const msg = "No active LinkedIn tab found. Open linkedin.com/jobs first.";
        logToUI(msg, "error");
        sendResponse({ ok: false, error: msg });
        return;
      }
      activeRunContext = true;
      activeAutomationTabId = tab.id;
      if (isStartCmd) activeJobTabIds.add(tab.id);
      const res = await sendToLinkedInTab(tab.id, { type: cmdMap[request.type], payload: { ...(request.payload || {}), targetJobUrl: jobUrl } });
      if (request.type === "DIAGNOSE_PAGE") {
        const frameInfo = await scanChildFramesForEasyApply(tab.id);
        sendResponse({ ok: true, diagnosis: res, frames: frameInfo });
      } else {
        sendResponse({ ok: true, ...res });
      }
    })().catch((err) => {
      logToUI(`Failed to reach LinkedIn tab: ${err.message}. Refresh LinkedIn (F5).`, "error");
      sendResponse({ ok: false, error: err.message });
    });
    return true;
  }

  if (request.type === "STOP_LINKEDIN") {
    activeRunContext = false;
    activeAutomationTabId = null;
    abortAllLinkedInTabs()
      .catch(() => {})
      .finally(() => {
        logToUI("Stopped by user.", "warn");
        notifyUI("LINKEDIN_FINISHED", { reason: "stopped_by_user" });
        sendResponse({ stopped: true });
      });
    return true;
  }

  if (request.type === "GET_LINKEDIN_STATUS") {
    getLinkedInTab(false).then((tab) => {
      if (!tab || !tab.id) {
        sendResponse({ active: false });
        return;
      }
      chrome.tabs.sendMessage(tab.id, { type: "PING_LINKEDIN_STATE" }, (res) => {
        if (chrome.runtime.lastError || !res) {
          sendResponse({ active: false });
        } else {
          sendResponse({ active: Boolean(res.active) });
        }
      });
    }).catch(() => sendResponse({ active: false }));
    return true;
  }

  if (request.type === "GET_RESUME_PDF") {
    getResumePdf(request.payload || {}).then((resume) => sendResponse({ resume })).catch(() => sendResponse({ resume: null }));
    return true;
  }

  if (request.type === "SOLVE_LINKEDIN_FIELDS") {
    solveLinkedInModalFields({ ...(request.payload || {}), tabId: sender?.tab?.id })
      .then((res) => sendResponse(res))
      .catch((err) => sendResponse({ answers: {}, error: err.message }));
    return true;
  }

  if (request.type === "SCAN_CROSS_FRAMES") {
    const tabId = sender?.tab?.id;
    if (!tabId) {
      sendResponse({ frames: [] });
      return true;
    }
    scanChildFramesForEasyApply(tabId).then((frames) => sendResponse({ frames }));
    return true;
  }

  if (request.type === "RUN_MODAL_IN_FRAME") {
    const tabId = sender?.tab?.id;
    const frameId = request.frameId;
    if (!tabId || frameId === undefined) {
      sendResponse({ status: "OPPORTUNITY", reason: "Missing frame target" });
      return true;
    }
    chrome.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, files: ["content.js"] })
      .then(() => {
        chrome.tabs.sendMessage(tabId, { type: "EXECUTE_MODAL_IN_FRAME", payload: request.payload }, { frameId }, (res) => {
          if (chrome.runtime.lastError) {
            sendResponse({ status: "OPPORTUNITY", reason: chrome.runtime.lastError.message });
          } else {
            sendResponse(res || { status: "OPPORTUNITY" });
          }
        });
      })
      .catch((err) => sendResponse({ status: "OPPORTUNITY", reason: err.message }));
    return true;
  }

  if (request.type === "AUTO_SAVE_QA") {
    if (!activeRunContext) {
      sendResponse({ saved: false, reason: "no active application run" });
      return true;
    }
    saveLearnedAnswers(request.pairs);
    sendResponse({ saved: true });
    return true;
  }

  if (request.type === "SAVE_OPPORTUNITY") {
    saveOpportunityToStorage(request.opportunity).then(() => sendResponse({ saved: true }));
    return true;
  }

  if (request.type === "GET_OPPORTUNITIES") {
    flushPendingLinkedInSyncs();
    chrome.storage.local.get(["savedOpportunities"]).then(({ savedOpportunities = [] }) => {
      sendResponse({ opportunities: savedOpportunities });
    });
    return true;
  }

  if (request.type === "CLEAR_OPPORTUNITIES") {
    chrome.storage.local.set({ savedOpportunities: [] }).then(() => {
      notifyUI("OPPORTUNITY_UPDATED", { savedOpportunities: [] });
      sendResponse({ cleared: true });
    });
    return true;
  }

  if (request.type === "LINKEDIN_LOG" || request.type === "LINKEDIN_STATS") {
    sendResponse({ ok: true });
    return true;
  }

  if (request.type === "LINKEDIN_FINISHED") {
    activeRunContext = false;
    activeAutomationTabId = null;
    sendResponse({ ok: true });
    return true;
  }
});
