// background.js - Unified Jobhunt LinkedIn Assistant
// Combines: LinkedIn Search + Easy Apply + Automatic Report Sync in a single run.
// Single service worker, tab-bound execution, batched receiver sync, offline retry queue.

const BRIDGE_URL = "http://127.0.0.1:8765";
const NVIDIA_CHAT_URL = "https://integrate.api.nvidia.com/v1/chat/completions";

const NVIDIA_FORM_FILLER_FALLBACKS = [
  "nvidia/nemotron-3.5-lightning-30b-a3b",
  "nvidia/nemotron-3.5-bolt-e4b",
  "nvidia/nemotron-3.5-super-vl-120b-a12b",
];

const NVIDIA_COVER_LETTER_FALLBACKS = [
  "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "nvidia/nemotron-3-ultra-550b-a55b",
  "nvidia/nemotron-3.5-lightning-30b-a3b",
];

const NVIDIA_VISION_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b";

const RETIRED_NVIDIA_MODEL_MAP = {
  "nvidia/nemotron-3-nano-30b-a3b": "nvidia/nemotron-3.5-lightning-30b-a3b",
  "nvidia/nvidia-nemotron-nano-9b-v2": "nvidia/nemotron-3.5-bolt-e4b",
  "nvidia/llama-3.3-nemotron-super-49b-v1.5": "nvidia/nemotron-3.5-super-vl-120b-a12b",
  "nvidia/nemotron-3-super-120b-a12b": "nvidia/nemotron-3.5-super-vl-120b-a12b",
};

const SENSITIVE_REGEX = /otp|verification[-_\s]?code|passcode|\bpin\b|aadhaar|aadhar|\bpan\b|\bssn\b|social[-_\s]?security|passport|licen[sc]e|govt[-_\s]?id|bank[-_\s]?account|\bifsc\b|cvv|password/i;

const SYNC_BATCH_SIZE = 200;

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
          if (escaped) { escaped = false; continue; }
          if (ch === "\\" && inString) { escaped = true; continue; }
          if (ch === '"') { inString = !inString; continue; }
          if (!inString) {
            if (ch === "{") depth++;
            else if (ch === "}") {
              depth--;
              if (depth === 0) return JSON.parse(unfenced.slice(start, i + 1));
            }
          }
        }
      }
      throw err2;
    }
  }
}

function normaliseEndpoint(raw) {
  let value = String(raw || BRIDGE_URL).trim();
  if (!/^https?:\/\//i.test(value)) value = "http://" + value;
  return value.replace(/\/+$/, "");
}

async function getBridgeBase() {
  try {
    const stored = await chrome.storage.local.get(["liSearchSettings", "liRunConfig"]);
    const ep = stored?.liRunConfig?.endpoint || stored?.liSearchSettings?.endpoint || BRIDGE_URL;
    return normaliseEndpoint(ep);
  } catch (e) {
    return BRIDGE_URL;
  }
}

async function requestReceiver(path, options = {}, timeoutMs = 60000) {
  const base = await getBridgeBase();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(1000, timeoutMs));
  try {
    const response = await fetch(base + path, {
      ...options,
      signal: controller.signal,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    const text = await response.text();
    let data = null;
    try { data = text ? JSON.parse(text) : {}; } catch (e) { data = { raw: text.slice(0, 500) }; }
    if (!response.ok) {
      return {
        ok: false,
        status: response.status,
        error: (data && (data.error || data.message)) || `HTTP ${response.status}`,
        data,
      };
    }
    return { ok: true, status: response.status, data };
  } catch (e) {
    const message = e && e.name === "AbortError"
      ? `The local receiver did not answer within ${Math.round(timeoutMs / 1000)}s.`
      : `Cannot reach ${base}. Run start_sync_server.bat and retry. (${e?.message || e})`;
    return { ok: false, error: message };
  } finally {
    clearTimeout(timer);
  }
}

async function syncJobsInBatches(payload) {
  const jobs = payload && Array.isArray(payload.jobs) ? payload.jobs : null;
  if (!jobs || jobs.length <= SYNC_BATCH_SIZE) {
    return await requestReceiver(
      "/api/linkedin/recommended",
      { method: "POST", body: JSON.stringify(payload || {}) },
      240000
    );
  }
  const totals = {
    dry_run: Boolean(payload.dry_run),
    added: 0,
    duplicates: 0,
    rejected: 0,
    kept: 0,
    easy_apply: 0,
    truncated_count: 0,
    results: [],
    reports_changed: [],
  };
  let truncated = false;
  let last = {};
  const batches = Math.ceil(jobs.length / SYNC_BATCH_SIZE);
  for (let offset = 0; offset < jobs.length; offset += SYNC_BATCH_SIZE) {
    const batch = { ...payload, jobs: jobs.slice(offset, offset + SYNC_BATCH_SIZE) };
    const response = await requestReceiver(
      "/api/linkedin/recommended",
      { method: "POST", body: JSON.stringify(batch) },
      240000
    );
    if (!response || !response.ok) {
      return {
        ...(response || { ok: false, error: "receiver refused the batch" }),
        data: { ...last, ...totals, truncated, batches: offset / SYNC_BATCH_SIZE },
      };
    }
    const data = response.data || {};
    last = data;
    for (const key of ["added", "duplicates", "rejected", "kept", "easy_apply", "truncated_count"]) {
      totals[key] += Number(data[key] || 0);
    }
    totals.results.push(...(Array.isArray(data.results) ? data.results : []));
    totals.reports_changed.push(...(Array.isArray(data.reports_changed) ? data.reports_changed : []));
    truncated = truncated || Boolean(data.truncated);
  }
  return {
    ok: true,
    status: 200,
    data: {
      ...last,
      ...totals,
      truncated,
      reports_changed: Array.from(new Set(totals.reports_changed)),
      batches,
    },
  };
}

// ──────────────────────────────────────────────────────────────────────────────
// Unified Run State (persisted to survive MV3 service worker restarts)
// ──────────────────────────────────────────────────────────────────────────────

const DEFAULT_STATS = {
  scanned: 0,
  skipped: 0,
  applied: 0,
  newApplied: 0,
  alreadyApplied: 0,
  eligible: 0,
  review: 0,
  eaFailed: 0,
  savedExternal: 0,
  duplicates: 0,
  rejected: 0,
  unknown: 0,
};

let unifiedRun = null;
let startInFlight = false;
let applyActiveAbortController = null;
const resumeCache = new Map();
let activeSingleTabId = null;
let activeRunContext = false;

function notifyUI(type, payload = {}) {
  chrome.runtime.sendMessage({ type, ...payload }).catch(() => {});
}

let logPersistQueue = Promise.resolve();
function persistRunLog(text, level = "info") {
  if (!text) return;
  const entry = { text: String(text), level: String(level || "info"), ts: Date.now() };
  logPersistQueue = logPersistQueue.then(async () => {
    try {
      const stored = await chrome.storage.local.get(["liRunLogs"]);
      const logs = Array.isArray(stored?.liRunLogs) ? stored.liRunLogs : [];
      logs.push(entry);
      await chrome.storage.local.set({ liRunLogs: logs.slice(-120) });
    } catch (e) {}
  });
}

function logToUI(text, level = "info") {
  if (!text) return;
  persistRunLog(text, level);
  notifyUI("UNIFIED_LOG", { data: { text, level } });
}

let historyPersistQueue = Promise.resolve();
function recordRunHistory(run) {
  if (!run || !run.serial) return Promise.resolve();
  const summary = {
    serial: run.serial,
    mode: run.mode || "auto_roles",
    queries: Array.isArray(run.queries) ? run.queries.slice(0, 10) : [],
    easyApplyOnly: Boolean(run.config?.easyApplyOnly ?? run.easyApplyOnly),
    scanOnly: Boolean(run.config?.scanOnly ?? run.scanOnly),
    phase: run.phase || "idle",
    running: Boolean(run.running),
    current: run.current || "",
    stats: { ...DEFAULT_STATS, ...(run.stats || {}) },
    startedAt: run.startedAt || "",
    finishedAt: run.finishedAt || "",
  };
  historyPersistQueue = historyPersistQueue.then(async () => {
    try {
      const stored = await chrome.storage.local.get(["liRunHistory"]);
      const list = Array.isArray(stored?.liRunHistory) ? stored.liRunHistory : [];
      const idx = list.findIndex((item) => item && item.serial === summary.serial);
      if (idx >= 0) list[idx] = summary;
      else list.unshift(summary);
      const trimmed = list.slice(0, 25);
      await chrome.storage.local.set({ liRunHistory: trimmed });
      notifyUI("RUN_HISTORY_UPDATED", { runHistory: trimmed });
    } catch (e) {}
  });
  return historyPersistQueue;
}

function updateRunHistoryEntry(serial, updater) {
  if (!serial || typeof updater !== "function") return Promise.resolve();
  historyPersistQueue = historyPersistQueue.then(async () => {
    try {
      const stored = await chrome.storage.local.get(["liRunHistory"]);
      const list = Array.isArray(stored?.liRunHistory) ? stored.liRunHistory : [];
      const idx = list.findIndex((item) => item && item.serial === serial);
      const existing = idx >= 0 ? list[idx] : null;
      const next = updater(existing);
      if (!next) return;
      if (idx >= 0) list[idx] = next;
      else list.unshift(next);
      const trimmed = list.slice(0, 25);
      await chrome.storage.local.set({ liRunHistory: trimmed });
      notifyUI("RUN_HISTORY_UPDATED", { runHistory: trimmed });
    } catch (e) {}
  });
  return historyPersistQueue;
}

async function loadSingleApplyState() {
  try {
    const stored = await chrome.storage.local.get(["liSingleApplyState"]);
    return stored?.liSingleApplyState || null;
  } catch (e) {
    return null;
  }
}

async function saveSingleApplyState(state) {
  try {
    await chrome.storage.local.set({ liSingleApplyState: state });
  } catch (e) {}
}

async function loadUnifiedRun() {
  if (unifiedRun) return unifiedRun;
  try {
    const stored = await chrome.storage.local.get("liUnifiedRun");
    if (stored && stored.liUnifiedRun) {
      unifiedRun = stored.liUnifiedRun;
      return unifiedRun;
    }
  } catch (e) {}
  return null;
}

async function saveUnifiedRun(run) {
  unifiedRun = run;
  try {
    await chrome.storage.local.set({ liUnifiedRun: run });
  } catch (e) {
    // Surface storage errors to caller instead of swallowing them
    const err = new Error(`Failed to persist unified run: ${e?.message || e}`);
    err.code = 'STORAGE_WRITE_FAILED';
    throw err;
  }
  await recordRunHistory(run);
  notifyUI("UNIFIED_PROGRESS", { run });
}

async function patchUnifiedRun(patch = {}) {
  const cur = await loadUnifiedRun();
  if (!cur) return null;
  const next = {
    ...cur,
    ...patch,
    stats: patch.stats ? { ...(cur.stats || DEFAULT_STATS), ...patch.stats } : (cur.stats || { ...DEFAULT_STATS }),
  };
  try {
    await saveUnifiedRun(next);
  } catch (e) {
    // If persistence fails, still return the patched state but mark it as unsaved
    logToUI(`Run state update failed to persist: ${e?.message || e}`, "warn");
    // Re-throw or return next with a flag so callers can detect the discrepancy
    return { ...next, __unsaved: true };
  }
  return next;
}

function extractJobIdFromUrl(url) {
  if (!url) return "";
  const m = String(url).match(/(?:\/jobs\/view\/|currentJobId=)(\d{6,})/);
  return m ? m[1] : "";
}

function isLinkedInJobsUrl(url) {
  return Boolean(url && /^https:\/\/(?:[\w-]+\.)?linkedin\.com\/jobs\//i.test(url));
}

function isLinkedInListingOrSavedUrl(url) {
  return Boolean(
    url &&
    (
      isLinkedInJobsUrl(url) ||
      /^https:\/\/(?:[\w-]+\.)?linkedin\.com\/company\/[^/?#]+\/jobs/i.test(url) ||
      /^https:\/\/(?:[\w-]+\.)?linkedin\.com\/my-items\/saved-jobs/i.test(url)
    )
  );
}

function dateFilterFor(value) {
  const raw = String(value || "").replace(/\s+/g, " ").trim().toLowerCase();
  if (/^r\d+$/.test(raw)) return raw;
  const days = raw.match(/(\d+)\s*days?/);
  if (days) {
    const n = parseInt(days[1], 10);
    if (n <= 1) return "r86400";
    if (n <= 7) return "r604800";
    if (n <= 30) return "r2592000";
    return "";
  }
  if (/24\s*hours?|one\s*day|today/.test(raw)) return "r86400";
  if (/week|7\s*days?/.test(raw)) return "r604800";
  if (/month|30\s*days?/.test(raw)) return "r2592000";
  if (/any\s*time|all\s*time/.test(raw)) return "";
  return "r604800";
}

function buildSearchUrl(query, opts = {}) {
  const params = new URLSearchParams();
  params.set("keywords", String(query || "").trim());
  const location = String(opts.location || "India").replace(/\s+/g, " ").trim();
  if (location) params.set("location", location);
  if (/^india$/i.test(location)) params.set("geoId", "102713980");
  const tf = dateFilterFor(opts.dateFilter || opts.dateRange);
  if (tf) params.set("f_TPR", tf);
  if (opts.easyApplyOnly) params.set("f_AL", "true");
  if (opts.entryLevelOnly) params.set("f_E", "1,2");
  params.set("sortBy", "DD");
  return `https://www.linkedin.com/jobs/search/?${params.toString()}`;
}

async function getLinkedInTabs() {
  const tabs = await chrome.tabs.query({}).catch(() => []);
  return (tabs || []).filter((t) => isLinkedInJobsUrl(t.url));
}

async function getPreferredLinkedInTab(preferJobsPage = true, jobUrl = null) {
  const allTabs = await chrome.tabs.query({}).catch(() => []);
  if (jobUrl) {
    const cleanTarget = jobUrl.toLowerCase().replace(/\/+$/, "");
    const match = allTabs.find((t) => t.url && t.url.toLowerCase().replace(/\/+$/, "") === cleanTarget);
    if (match) return match;
    const targetId = extractJobIdFromUrl(jobUrl);
    if (targetId) {
      const matchId = allTabs.find((t) => t.url && extractJobIdFromUrl(t.url) === targetId);
      if (matchId) return matchId;
    }
  }
  const focused = await chrome.tabs.query({ active: true, lastFocusedWindow: true }).catch(() => []);
  const focusedJobs = focused.find((t) => (preferJobsPage ? isLinkedInJobsUrl(t.url) : isLinkedInListingOrSavedUrl(t.url)));
  if (focusedJobs) return focusedJobs;
  if (preferJobsPage) {
    return (
      allTabs.find((t) => t.active && isLinkedInJobsUrl(t.url)) ||
      allTabs.find((t) => isLinkedInJobsUrl(t.url)) ||
      focused.find((t) => t.url && /^https?:\/\/(?:[\w-]+\.)?linkedin\.com/i.test(t.url)) ||
      allTabs.find((t) => t.active && t.url && isLinkedInListingOrSavedUrl(t.url)) ||
      allTabs.find((t) => t.url && isLinkedInListingOrSavedUrl(t.url)) ||
      allTabs.find((t) => t.active && t.url && /^https?:\/\/(?:[\w-]+\.)?linkedin\.com/i.test(t.url)) ||
      allTabs.find((t) => t.url && /^https?:\/\/(?:[\w-]+\.)?linkedin\.com/i.test(t.url)) ||
      null
    );
  }
  return (
    focused.find((t) => t.url && /linkedin\.com/i.test(t.url)) ||
    allTabs.find((t) => t.active && t.url && isLinkedInListingOrSavedUrl(t.url)) ||
    allTabs.find((t) => t.url && isLinkedInListingOrSavedUrl(t.url)) ||
    allTabs.find((t) => t.active && t.url && /linkedin\.com/i.test(t.url)) ||
    allTabs.find((t) => t.url && /linkedin\.com/i.test(t.url)) ||
    null
  );
}

async function sendToTabWithInjection(tabId, message) {
  const dispatch = () => new Promise((resolve, reject) => {
    chrome.tabs.sendMessage(tabId, message, (res) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
      } else {
        resolve(res || { ok: true });
      }
    });
  });
  let injectErr = null;
  await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] }).catch((e) => {
    injectErr = e;
  });
  try {
    return await dispatch();
  } catch (err) {
    await new Promise((r) => setTimeout(r, 200));
    await chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] }).catch((e) => {
      injectErr = e;
    });
    try {
      return await dispatch();
    } catch (err2) {
      if (injectErr && injectErr.message) {
        throw new Error(`Cannot inject LinkedIn content script (${injectErr.message}): ${err2.message}`);
      }
      throw err2;
    }
  }
}

// ──────────────────────────────────────────────────────────────────────────────
// Q&A Memory & NVIDIA Solver
// ──────────────────────────────────────────────────────────────────────────────

let qaPersistQueue = Promise.resolve();
function saveLearnedAnswers(pairs, { replaceExisting = undefined } = {}) {
  if (!Array.isArray(pairs) || pairs.length === 0) return Promise.resolve();
  const safePairs = pairs.filter((p) => p && p.question && p.answer && !SENSITIVE_REGEX.test(`${p.question} ${p.answer}`));
  if (safePairs.length === 0) return Promise.resolve();

  const run = qaPersistQueue.then(async () => {
    try {
      const activeRun = await loadUnifiedRun();
      const stored = await chrome.storage.local.get(["qaMemory", "replaceQaOnSave", "liSingleApplyState"]);
      const singleActive = Boolean(stored?.liSingleApplyState?.active);
      if (!activeRunContext && !(activeRun && activeRun.running) && !singleActive) return;

      const qaMemory = Array.isArray(stored?.qaMemory) ? stored.qaMemory : [];
      const replaceQaOnSave = stored?.replaceQaOnSave !== undefined ? stored.replaceQaOnSave : true;
      const shouldReplace = replaceExisting !== undefined ? replaceExisting : replaceQaOnSave;
      const updated = [...qaMemory];
      for (const pair of safePairs) {
        const qClean = pair.question.trim();
        const idx = updated.findIndex((x) => x.question.toLowerCase() === qClean.toLowerCase());
        if (idx >= 0) {
          if (shouldReplace) {
            updated[idx] = { ...updated[idx], answer: pair.answer, timestamp: Date.now() };
          }
        } else {
          updated.unshift({
            id: `qa-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
            question: qClean,
            answer: pair.answer,
            timestamp: Date.now(),
          });
        }
      }
      const trimmed = updated.slice(0, 200);
      await chrome.storage.local.set({ qaMemory: trimmed });
      notifyUI("QA_UPDATED", { qaMemory: trimmed });
    } catch (e) {}
  });
  qaPersistQueue = run.catch(() => {});
  return run;
}

async function callNVIDIA(apiKey, modelList, systemPrompt, userMessage, imageBase64 = null, signal = null) {
  let lastError = null;
  for (const model of modelList) {
    if (signal?.aborted) throw new Error("Stopped by user");
    try {
      const content = [{ type: "text", text: `${systemPrompt}\n\n${userMessage}` }];
      if (imageBase64) {
        content.push({ type: "image_url", image_url: { url: `data:image/jpeg;base64,${imageBase64}` } });
      }
      const basePayload = {
        model,
        messages: [{ role: "user", content }],
        temperature: 0.1,
        max_tokens: 4096,
        stream: false,
      };

      let includeResponseFormat = true;
      let response;
      while (true) {
        if (signal?.aborted) throw new Error("Stopped by user");
        const payload = includeResponseFormat
          ? { ...basePayload, response_format: { type: "json_object" } }
          : { ...basePayload };

        const timeoutCtrl = new AbortController();
        const timer = setTimeout(() => timeoutCtrl.abort(), 35000);
        const onParentAbort = () => timeoutCtrl.abort();
        if (signal) signal.addEventListener("abort", onParentAbort, { once: true });

        try {
          response = await fetch(NVIDIA_CHAT_URL, {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "Authorization": `Bearer ${apiKey}`,
            },
            signal: timeoutCtrl.signal,
            body: JSON.stringify(payload),
          });
        } finally {
          clearTimeout(timer);
          if (signal) signal.removeEventListener("abort", onParentAbort);
        }

        if (response.status === 400 && payload.response_format) {
          try { await response.text(); } catch (e) {}
          logToUI(`NVIDIA ${model} returned 400 with response_format; retrying once without response_format...`, "warn");
          includeResponseFormat = false;
          continue;
        }
        break;
      }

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
          const err = new Error("Authentication failed (401): NVIDIA rejected the API key. Check Settings.");
          err.fatal = true;
          throw err;
        }
        if (response.status === 403) {
          const err = new Error(`Access denied (403): NVIDIA refused model "${model}".`);
          err.fatal = true;
          throw err;
        }
        if (
          response.status === 429 || response.status === 503 || response.status >= 500 ||
          response.status === 404 || response.status === 410 ||
          /high demand|unavailable|rate limit/i.test(msg)
        ) {
          logToUI(`NVIDIA ${model} unavailable (${response.status}): trying next fallback...`, "warn");
          lastError = new Error(`Model unavailable (${response.status}): ${msg}`);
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
      if (signal?.aborted) throw new Error("Stopped by user");
      lastError = err;
      const msg = (err.message || "").toLowerCase();
      if (err.fatal || msg.includes("api key") || msg.includes("unauthorized") || msg.includes("permission_denied")) {
        throw err;
      }
      continue;
    }
  }
  throw lastError || new Error("All NVIDIA models currently unavailable.");
}

async function callLLM(config, systemPrompt, userMessage, imageBase64 = null, signal = null) {
  const apiKey = config.nvidiaApiKey;
  if (!apiKey) {
    throw new Error("No NVIDIA API key configured. Add it in Settings.");
  }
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

async function solveLinkedInModalFields({ jobTitle, company, fields, errors, userProfile, qaMemory, includeScreenshot, tabId }) {
  const { nvidiaApiKey, nvidiaModel, liCustomInstructions } = await chrome.storage.local.get([
    "nvidiaApiKey",
    "nvidiaModel",
    "liCustomInstructions",
  ]);
  if (!nvidiaApiKey) return { answers: {}, skipped: "No NVIDIA API key configured" };

  let screenshotB64 = null;
  const run = await loadUnifiedRun();
  let targetTabId = run && run.running ? run.boundTabId : activeSingleTabId;
  if (!targetTabId) {
    const singleState = await loadSingleApplyState();
    if (singleState?.active) targetTabId = singleState.tabId;
  }
  if (includeScreenshot && tabId && tabId === targetTabId) {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (tab && tab.active) {
        const dataUrl = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "jpeg", quality: 60 });
        screenshotB64 = dataUrl.replace(/^data:image\/\w+;base64,/, "");
      }
    } catch (e) {}
  }

  const candidateName = `${userProfile?.firstName || ""} ${userProfile?.lastName || ""}`.trim();
  const systemPrompt = `You are filling a LinkedIn Easy Apply modal for candidate ${candidateName}.
Return strict JSON: {"answers": {"<idx>": "<value>"}, "clickText": "<optional exact button text>"}.
Rules:
- Only answer using facts in Profile, Saved Q&A, or Custom User Instructions. If a custom question asks for information you have NO evidence for and cannot answer safely, OMIT that "<idx>" from "answers" so the job is flagged for manual review instead of guessing falsely.
- Background: ${userProfile?.degree || ""} from ${userProfile?.college || ""}, ${userProfile?.currentTitle || ""} at ${userProfile?.currentCompany || ""}.
- If validation error requires whole number or decimal, output ONLY digits.
- Notice period (days), when present in Profile: "${userProfile?.notice || ""}". Expected CTC (LPA), when present in Profile: "${userProfile?.ctc || ""}".
- For select/radio/dropdown fields, return one of the exact options listed.
${liCustomInstructions ? `\nCUSTOM USER INSTRUCTIONS (PRIORITIZE):\n${liCustomInstructions}` : ""}`;

  const userMsg = `Job: ${jobTitle || ""} at ${company || ""}
Validation Errors: ${JSON.stringify(errors || [])}
Saved Q&A: ${JSON.stringify((qaMemory || []).slice(0, 25))}
Profile: ${JSON.stringify(userProfile || {})}
Unresolved Fields: ${JSON.stringify(fields || [])}`;

  const controller = new AbortController();
  applyActiveAbortController = controller;
  try {
    const res = await callLLM({ nvidiaApiKey, nvidiaModel }, systemPrompt, userMsg, screenshotB64, controller.signal);
    if (res && res.answers && typeof res.answers === "object") {
      const pairs = [];
      for (const f of (fields || [])) {
        const ans = res.answers[String(f.idx)];
        if (ans !== undefined && ans !== null && String(ans).trim() && f.label) {
          pairs.push({ question: f.label, answer: String(ans).trim() });
        }
      }
      if (pairs.length > 0) await saveLearnedAnswers(pairs);
      return { answers: res.answers, clickText: res.clickText || "" };
    }
  } catch (err) {
    return { answers: {}, error: err.message };
  } finally {
    if (applyActiveAbortController === controller) applyActiveAbortController = null;
  }
  return { answers: {} };
}

async function getResumePdf({ url = "", jobUrl = "", company = "", role = "", jobTitle = "", skills = "", filename = "" } = {}) {
  const stored = await chrome.storage.local.get(["preferredResumeFilename"]);
  const chosenFile = filename || (stored.preferredResumeFilename && stored.preferredResumeFilename !== "auto" ? stored.preferredResumeFilename : "");
  const effectiveUrl = url || jobUrl || "";
  const effectiveRole = role || jobTitle || "";
  const cacheKey = `${chosenFile}|${effectiveUrl}|${company}|${effectiveRole}`;
  if (resumeCache.has(cacheKey)) return resumeCache.get(cacheKey);
  try {
    const base = await getBridgeBase();
    const q = new URLSearchParams();
    if (effectiveUrl) q.set("url", effectiveUrl);
    if (company) q.set("company", company);
    if (effectiveRole) q.set("role", effectiveRole);
    if (skills) q.set("skills", skills.slice(0, 400));
    if (chosenFile) q.set("filename", chosenFile);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 8000);
    const res = await fetch(`${base}/api/resume?${q.toString()}`, { signal: controller.signal }).finally(() => clearTimeout(timer));
    if (res.ok) {
      const data = await res.json();
      if (data && data.base64) {
        const entry = {
          filename: data.filename || "resume.pdf",
          mimeType: data.mimeType || "application/pdf",
          base64: data.base64,
          kind: data.kind || "",
          match_reason: data.match_reason || "",
        };
        if (resumeCache.size > 40) resumeCache.clear();
        resumeCache.set(cacheKey, entry);
        return entry;
      }
    }
  } catch (e) {}
  return null;
}

// ──────────────────────────────────────────────────────────────────────────────
// Persistence & Retry Queue
// ──────────────────────────────────────────────────────────────────────────────

let pendingSyncStorageQueue = Promise.resolve();
function enqueuePendingSyncStorage(fn) {
  const run = pendingSyncStorageQueue.then(fn, fn);
  pendingSyncStorageQueue = run.catch(() => {});
  return run;
}

function getPendingSyncIdentity(item) {
  if (item && item.syncId) return `id:${item.syncId}`;
  const endpoint = item?.endpoint || "";
  const payload = item?.payload || item || {};
  return `legacy:${endpoint}|${payload.jobId || payload.url || ""}|${item?.queuedAt || ""}`;
}

async function queuePendingSync(endpoint, payload, meta = {}) {
  return await enqueuePendingSyncStorage(async () => {
    try {
      const { pendingLiSyncs = [] } = await chrome.storage.local.get(["pendingLiSyncs"]);
      const list = Array.isArray(pendingLiSyncs) ? pendingLiSyncs : [];
      const key = `${endpoint}|${payload?.jobId || payload?.url || meta?.url || ""}`;
      const filtered = list.filter((item) => {
        const itemKey = `${item.endpoint}|${item.payload?.jobId || item.payload?.url || ""}`;
        return !key.endsWith("|") ? itemKey !== key : true;
      });
      filtered.push({
        syncId: `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
        endpoint,
        payload,
        title: meta.title || payload?.title || "",
        company: meta.company || payload?.company || "",
        queuedAt: new Date().toISOString(),
      });
      const trimmed = filtered.slice(-100);
      await chrome.storage.local.set({ pendingLiSyncs: trimmed });
      notifyUI("PENDING_SYNC_CHANGED", { count: trimmed.length });
    } catch (e) {}
  });
}

let pendingSyncFlush = null;

function flushPendingSyncs() {
  if (!pendingSyncFlush) {
    pendingSyncFlush = flushPendingSyncsWorker().finally(() => {
      pendingSyncFlush = null;
    });
  }
  return pendingSyncFlush;
}

async function flushPendingSyncsWorker() {
  let snapshot = [];
  let readError = null;
  await enqueuePendingSyncStorage(async () => {
    try {
      const stored = await chrome.storage.local.get(["pendingLiSyncs"]);
      snapshot = Array.isArray(stored?.pendingLiSyncs) ? [...stored.pendingLiSyncs] : [];
    } catch (e) {
      readError = e;
    }
  });
  if (readError) {
    // If we can't read the queue, return what we know and let caller decide
    logToUI(`Failed to read pending sync queue: ${readError?.message || readError}`, "warn");
    return { flushed: 0, remaining: 0, error: readError };
  }
  if (!snapshot.length) return { flushed: 0, remaining: 0 };

  const succeededCounts = new Map();
  let flushed = 0;
  for (const item of snapshot) {
    const endpoint = item.endpoint || (item.payload && !item.payload.easyApply ? "/api/linkedin/recommended" : "/api/save_job");
    const payload = item.payload || item;
    let res;
    try {
      res = endpoint === "/api/linkedin/recommended"
        ? await syncJobsInBatches(payload)
        : await requestReceiver(endpoint, { method: "POST", body: JSON.stringify(payload) }, 60000);
    } catch (e) {
      // Keep item in queue if sync throws
      logToUI(`Sync failed for item (${item.title || item.payload?.title || "unknown"}): ${e?.message || e}`, "warn");
      continue;
    }
    if (res && res.ok) {
      flushed++;
      const id = getPendingSyncIdentity(item);
      succeededCounts.set(id, (succeededCounts.get(id) || 0) + 1);
    }
  }

  let remainingCount = snapshot.length - flushed;
  // Remove only the exact items that succeeded from the latest pendingLiSyncs list
  if (flushed > 0) {
    await enqueuePendingSyncStorage(async () => {
      try {
        const stored = await chrome.storage.local.get(["pendingLiSyncs"]);
        const latest = Array.isArray(stored?.pendingLiSyncs) ? stored.pendingLiSyncs : [];
        const updated = [];
        for (const item of latest) {
          const id = getPendingSyncIdentity(item);
          const count = succeededCounts.get(id) || 0;
          if (count > 0) {
            succeededCounts.set(id, count - 1);
          } else {
            updated.push(item);
          }
        }
        remainingCount = updated.length;
        await chrome.storage.local.set({ pendingLiSyncs: updated });
        notifyUI("PENDING_SYNC_CHANGED", { count: remainingCount });
      } catch (e) {
        // If persistence fails, still report the remaining count
        logToUI(`Failed to persist sync queue: ${e?.message || e}`, "warn");
      }
    });
  }
  if (flushed > 0) {
    logToUI(`Retry queue synced ${flushed} item(s) to report (${remainingCount} pending).`, "success");
  }
  return { flushed, remaining: remainingCount };
}

let opportunityPersistQueue = Promise.resolve();
function saveOpportunityCard(opp) {
  if (!opp || !opp.title) return Promise.resolve();
  const run = opportunityPersistQueue.then(async () => {
    const { savedOpportunities = [] } = await chrome.storage.local.get(["savedOpportunities"]);
    const updated = Array.isArray(savedOpportunities) ? [...savedOpportunities] : [];
    const idx = updated.findIndex((x) =>
      (opp.id && x.id === opp.id) || (opp.url && x.url === opp.url) || (x.title === opp.title && x.company === opp.company)
    );
    if (idx >= 0) {
      updated[idx] = { ...updated[idx], ...opp, updatedAt: Date.now() };
    } else {
      updated.unshift({ ...opp, id: opp.id || `li-${Date.now()}`, createdAt: Date.now() });
    }
    const trimmed = updated.slice(0, 150);
    await chrome.storage.local.set({ savedOpportunities: trimmed });
    notifyUI("OPPORTUNITY_UPDATED", { savedOpportunities: trimmed });
  });
  opportunityPersistQueue = run.catch(() => {});
  return run;
}

async function recordEasyApplyOutcome(payload) {
  const rawStatus = String(payload?.status || "").toUpperCase();
  const applied = Boolean(payload?.applied) || rawStatus === "APPLIED";
  const isScanError = String(payload?.issue_kind || rawStatus).toLowerCase() === "scan_error";
  const isScanEligible = rawStatus === "ELIGIBLE_SCAN_ONLY";
  const isReview = rawStatus === "NEEDS_YOU" || rawStatus === "REVIEW_READY" || String(payload?.issue_kind || "").toLowerCase() === "needs_review";
  await saveOpportunityCard({
    id: `li-${payload.jobId || payload.job_id || Date.now()}`,
    title: payload.title,
    company: payload.company,
    location: payload.location,
    url: payload.url || payload.canonical_url,
    easyApply: !isScanError,
    status: applied ? "APPLIED" : (isScanError ? "SCAN_ERROR" : (isScanEligible ? "ELIGIBLE_SCAN_ONLY" : "EASY_APPLY_ISSUE")),
    reason: payload.reason || "",
    unanswered: payload.unanswered || [],
    matchedSkills: payload.matchedSkills || [],
    matchScore: payload.matchScore || 80,
    specialMention: Boolean(payload.specialMention),
    timestamp: Date.now(),
  });

  const singleState = await loadSingleApplyState();
  if (singleState && singleState.active && singleState.serial) {
    const outcomeStats = {
      ...DEFAULT_STATS,
      scanned: 1,
      eligible: isScanError ? 0 : 1,
      applied: applied ? 1 : 0,
      newApplied: applied ? 1 : 0,
      review: isReview ? 1 : 0,
      eaFailed: (!applied && !isScanEligible && !isReview) ? 1 : 0,
    };
    const jobLabel = payload?.title
      ? `${payload.title}${payload.company ? ` @ ${payload.company}` : ""}`
      : "Current job";
    await updateRunHistoryEntry(singleState.serial, (existing) => ({
      serial: singleState.serial,
      mode: "current_job",
      queries: existing?.queries || ["__current_job__"],
      easyApplyOnly: existing?.easyApplyOnly ?? false,
      scanOnly: existing?.scanOnly ?? Boolean(payload?.dryRun),
      phase: existing?.phase || "applying",
      running: existing ? Boolean(existing.running) : true,
      current: `${jobLabel} — ${applied ? "Applied" : (payload?.reason || rawStatus || "Recorded")}`,
      stats: outcomeStats,
      startedAt: existing?.startedAt || singleState.startedAt || "",
      finishedAt: existing?.finishedAt || "",
    }));
  }

  if (payload.dryRun) {
    return { ok: true, dryRun: true };
  }

  const res = await requestReceiver(
    "/api/linkedin/easy_apply_outcome",
    { method: "POST", body: JSON.stringify(payload) },
    60000
  );
  if (res && res.ok) {
    await flushPendingSyncs();
    return { ok: true, data: res.data };
  }
  await queuePendingSync("/api/linkedin/easy_apply_outcome", payload, {
    title: payload.title,
    company: payload.company,
    url: payload.url,
  });
  const reasonMsg = res?.status === 404
    ? `Receiver server is outdated (HTTP 404 on easy_apply_outcome) — restart start_sync_server.bat; queued "${payload.title}" locally.`
    : `Receiver offline — queued "${payload.title}" locally for retry.`;
  logToUI(reasonMsg, "warn");
  return { ok: false, queued: true, error: res?.error || "Receiver offline" };
}

async function scanChildFramesForEasyApply(tabId) {
  try {
    const frames = await chrome.scripting.executeScript({
      target: { tabId, allFrames: true },
      func: () => {
        const isMain = window === window.top;
        const href = String(window.location.href || "");
        const vis = (el) => {
          if (!el || !el.isConnected) return false;
          const st = window.getComputedStyle(el);
          if (st.display === "none" || st.visibility === "hidden" || st.opacity === "0") return false;
          const r = el.getBoundingClientRect();
          return r.width >= 2 && r.height >= 2;
        };
        const cleanTxt = (v) => String(v || "").replace(/\s+/g, " ").trim();
        const navBtnRx = /^(?:next|next\s+step|continue|continue\s+to\s+next\s+step|save\s*(&|and)\s*continue|proceed|review|review\s+your\s+application|submit(?:\s+application)?)$/i;
        const hasNavBtn = Array.from(document.querySelectorAll(
          'button, [role="button"], a[role="button"], [data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-review-button], [data-live-test-easy-apply-submit-button]'
        )).some((el) => {
          if (!vis(el)) return false;
          const t = cleanTxt(el.innerText || el.textContent);
          const aria = cleanTxt(el.getAttribute("aria-label"));
          return navBtnRx.test(t) || navBtnRx.test(aria) ||
            Boolean(el.matches('[data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-review-button], [data-live-test-easy-apply-submit-button]'));
        });
        const strictModal = Array.from(document.querySelectorAll('.jobs-easy-apply-modal, [data-test-modal-id="easy-apply-modal"], [data-testid*="easy-apply-modal" i], [data-view-name*="easy-apply" i]')).find(vis);
        const NON_APPLY_RX = /send feedback|help us improve|how (?:are|were) these|are these results helpful|rate these results|feedback|messaging|share this|report this|job preferences|job alert|set alert|save this search|sign in|sign up|cookie|consent|gdpr|privacy|newsletter|subscribe|notifications/i;
        const dialogModal = Array.from(document.querySelectorAll('[role="dialog"], dialog, [aria-modal="true"], .artdeco-modal')).find((d) => {
          if (!vis(d)) return false;
          if (d.querySelector('#job-details, .jobs-description__content')) return false;
          const head = cleanTxt(d.querySelector("h1, h2, h3, h4, [role='heading']")?.innerText || d.getAttribute("aria-label") || "");
          if (head && NON_APPLY_RX.test(head)) return false;
          const hasFields = d.querySelector('input:not([type="hidden"]), select, textarea') !== null;
          const strictEaBtn = Array.from(d.querySelectorAll('button, [role="button"], a[href]')).some((el) =>
            vis(el) && el.matches('[data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-review-button], [data-live-test-easy-apply-submit-button], [data-test-modal-id="easy-apply-modal"]')
          );
          // A bare "Submit"/"Next" button is not apply evidence — feedback dialogs have one too.
          return strictEaBtn || (/apply|contact info|resume|work authorization|additional questions/i.test(head) && hasFields);
        });
        const hasEasyApplyModal = Boolean(strictModal || dialogModal);
        const applyBtn = Array.from(document.querySelectorAll("button, a, [role='button']")).find((el) =>
          vis(el) && /\b(easy apply|submit application|continue applying|resume application)\b/i.test(`${cleanTxt(el.innerText || el.textContent)} ${cleanTxt(el.getAttribute("aria-label"))}`)
        );
        const inputsCount = Array.from(document.querySelectorAll('input:not([type="hidden"]), select, textarea')).filter(vis).length;
        const isEasyApplyUrl = /easyapply|openSDUIApplyFlow|\/jobs\/apply\//i.test(href);
        return {
          href,
          isMain,
          hasModal: hasEasyApplyModal,
          hasEasyApplyModal,
          hasNavBtn,
          isEasyApplyUrl,
          hasApplyOrSubmit: Boolean(applyBtn),
          inputsCount,
        };
      },
    });
    return (frames || []).map((f) => ({ frameId: f.frameId, ...f.result }));
  } catch (e) {
    return [];
  }
}

async function abortLinkedInTabs(tabIds = []) {
  if (applyActiveAbortController) {
    try { applyActiveAbortController.abort("stopped"); } catch (e) {}
    applyActiveAbortController = null;
  }
  const tabs = await chrome.tabs.query({ url: "*://*.linkedin.com/*" }).catch(() => []);
  const targets = new Set([...tabIds.filter(Boolean), ...tabs.map((t) => t.id).filter(Boolean)]);
  await Promise.allSettled(
    Array.from(targets).map((tid) => chrome.tabs.sendMessage(tid, { type: "ABORT_UNIFIED_RUN" }).catch(() => {}))
  );
}

// ──────────────────────────────────────────────────────────────────────────────
// Message Router
// ──────────────────────────────────────────────────────────────────────────────

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) return false;

  // ---- Health & Receiver ----
  if (message.type === "PING_RECEIVER") {
    requestReceiver("/health", { method: "GET" }, 5000).then(async (res) => {
      if (res && res.ok) flushPendingSyncs().catch(() => {});
      sendResponse(res);
    });
    return true;
  }
  if (message.type === "GET_RECEIVER_SETTINGS") {
    requestReceiver("/api/linkedin/settings", { method: "GET" }, 6000).then(sendResponse);
    return true;
  }
  if (message.type === "CHECK_JOB") {
    requestReceiver("/api/linkedin/check", { method: "POST", body: JSON.stringify(message.payload || {}) }, 10000).then(sendResponse);
    return true;
  }
  if (message.type === "SYNC_JOBS") {
    (async () => {
      if (message.payload?.dry_run) {
        const res = await syncJobsInBatches(message.payload);
        sendResponse(res);
        return;
      }
      const res = await syncJobsInBatches(message.payload || {});
      if (res && res.ok) {
        await flushPendingSyncs();
        sendResponse(res);
      } else {
        await queuePendingSync("/api/linkedin/recommended", message.payload || {}, { title: "LinkedIn Search Batch" });
        sendResponse({ ok: false, queued: true, error: res?.error || "Receiver offline; batch queued for retry." });
      }
    })();
    return true;
  }
  if (message.type === "FLUSH_PENDING_SYNCS") {
    flushPendingSyncs().then(sendResponse);
    return true;
  }

  // ---- Unified Run Lifecycle ----
  if (message.type === "START_UNIFIED_RUN") {
    if (startInFlight) {
      sendResponse({ ok: false, error: "A run start is already in progress." });
      return true;
    }
    startInFlight = true;
    (async () => {
      try {
        const existing = await loadUnifiedRun();
        if (existing && existing.running) {
          let boundAlive = true;
          if (existing.boundTabId && typeof chrome.tabs?.get === "function") {
            const boundTab = await chrome.tabs.get(existing.boundTabId).catch(() => null);
            if (!boundTab) boundAlive = false;
          }
          if (boundAlive) {
            sendResponse({ ok: false, error: "A run is already active. Stop it first." });
            return;
          }
          await patchUnifiedRun({
            running: false,
            paused: false,
            stopRequested: true,
            phase: "cancelled",
            finishedAt: new Date().toISOString(),
            current: "Previous bound tab was closed",
          });
        }
        const cfg = message.config || {};
        const mode = cfg.mode === "current_page" ? "current_page" : "auto_roles";
        const tab = await getPreferredLinkedInTab(mode !== "current_page");
        if (!tab || !tab.id) {
          sendResponse({ ok: false, error: "No LinkedIn Jobs tab is open. Open https://www.linkedin.com/jobs/ first." });
          return;
        }
        const queries = mode === "auto_roles"
          ? (Array.isArray(message.queries) ? message.queries : []).map((q) => String(q || "").trim()).filter(Boolean)
          : ["__current_page__"];

        if (mode === "auto_roles" && !queries.length) {
          sendResponse({ ok: false, error: "No search queries configured. Add at least one role keyword in Settings." });
          return;
        }

        const firstUrl = mode === "auto_roles" ? buildSearchUrl(queries[0], cfg) : "";
        const alreadyOnFirst = mode !== "auto_roles" || (tab.url && tab.url === firstUrl);
        const startPageUrl = mode === "current_page" ? (tab.url || "") : firstUrl;
        const serial = Date.now();
        const run = {
          serial,
          boundTabId: tab.id,
          boundTabUrl: alreadyOnFirst ? (tab.url || "") : firstUrl,
          boundTabTitle: tab.title || "LinkedIn Jobs",
          running: true,
          paused: false,
          stopRequested: false,
          awaitingInitialMessage: alreadyOnFirst,
          mode,
          queries,
          currentIndex: 0,
          queryProcessed: 0,
          pageTurns: 0,
          startPageUrl,
          returnSearchUrl: mode === "current_page" && tab.url && !/\/jobs\/view\/\d+/i.test(tab.url) ? tab.url : "",
          pendingSingleJobId: "",
          pendingSingleCardKey: "",
          pendingEasyApply: null,
          singleViewHops: 0,
          seenJobIds: [],
          config: cfg,
          userProfile: message.userProfile || {},
          qaMemory: Array.isArray(message.qaMemory) ? message.qaMemory : [],
          stats: { ...DEFAULT_STATS },
          phase: mode === "auto_roles" ? "searching" : "loading",
          current: mode === "auto_roles" ? `Starting query 1/${queries.length}: ${queries[0]}` : "Scanning current LinkedIn page...",
          startedAt: new Date().toISOString(),
          finishedAt: "",
          error: "",
        };

        await saveUnifiedRun(run);
        if (!alreadyOnFirst) {
          await chrome.tabs.update(tab.id, { url: firstUrl });
          sendResponse({ ok: true, run });
          return;
        }
        const res = await sendToTabWithInjection(tab.id, { type: "EXECUTE_UNIFIED_RUN", run });
        if (!res || res.ok === false) {
          await patchUnifiedRun({ running: false, phase: "error", error: res?.error || "Failed to start in LinkedIn tab." });
          sendResponse({ ok: false, error: res?.error || "Failed to start in LinkedIn tab." });
          return;
        }
        const activeRun = await patchUnifiedRun({ awaitingInitialMessage: false });
        sendResponse({ ok: true, run: activeRun || { ...run, awaitingInitialMessage: false } });
      } catch (err) {
        await patchUnifiedRun({ running: false, phase: "error", error: err.message });
        sendResponse({ ok: false, error: err.message });
      } finally {
        startInFlight = false;
      }
    })();
    return true;
  }

  if (message.type === "PAUSE_UNIFIED_RUN") {
    loadUnifiedRun().then(async (run) => {
      if (!run || !run.running) {
        sendResponse({ ok: false, error: "No active run to pause." });
        return;
      }
      const updated = await patchUnifiedRun({ paused: true, phase: "paused", current: "Paused by user" });
      if (run.boundTabId) chrome.tabs.sendMessage(run.boundTabId, { type: "PAUSE_UNIFIED_RUN", serial: run.serial }).catch(() => {});
      sendResponse({ ok: true, run: updated });
    }).catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }

  if (message.type === "RESUME_UNIFIED_RUN") {
    loadUnifiedRun().then(async (run) => {
      if (!run || !run.running) {
        sendResponse({ ok: false, error: "No active run to resume." });
        return;
      }
      const updated = await patchUnifiedRun({ paused: false, phase: "scanning", current: "Resuming..." });
      if (run.boundTabId) chrome.tabs.sendMessage(run.boundTabId, { type: "RESUME_UNIFIED_RUN", serial: run.serial }).catch(() => {});
      sendResponse({ ok: true, run: updated });
    }).catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }

  if (message.type === "STOP_UNIFIED_RUN") {
    (async () => {
      const run = await loadUnifiedRun();
      const singleState = await loadSingleApplyState();
      const boundTabId = run ? run.boundTabId : (activeSingleTabId || singleState?.tabId);
      if (run) {
        await patchUnifiedRun({
          running: false,
          paused: false,
          stopRequested: true,
          phase: "cancelled",
          finishedAt: new Date().toISOString(),
          current: "Stopped by user",
        });
      }
      if (singleState && singleState.active) {
        await saveSingleApplyState({
          active: false,
          tabId: null,
          serial: singleState.serial,
          startedAt: singleState.startedAt || "",
        });
        await updateRunHistoryEntry(singleState.serial, (existing) => ({
          ...(existing || {}),
          serial: singleState.serial,
          mode: "current_job",
          queries: existing?.queries || ["__current_job__"],
          easyApplyOnly: existing?.easyApplyOnly ?? false,
          scanOnly: existing?.scanOnly ?? false,
          phase: "cancelled",
          running: false,
          current: "Stopped by user",
          stats: existing?.stats || { ...DEFAULT_STATS },
          startedAt: existing?.startedAt || singleState.startedAt || "",
          finishedAt: new Date().toISOString(),
        }));
      }
      activeRunContext = false;
      activeSingleTabId = null;
      await abortLinkedInTabs([boundTabId]);
      logToUI("Run stopped by user.", "warn");
      notifyUI("UNIFIED_FINISHED", { reason: "stopped_by_user" });
      sendResponse({ ok: true, stopped: true });
    })().catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }

  if (message.type === "GET_UNIFIED_STATE") {
    (async () => {
      let run = await loadUnifiedRun();
      if (run && run.running && run.boundTabId && typeof chrome.tabs?.get === "function") {
        const boundTab = await chrome.tabs.get(run.boundTabId).catch(() => null);
        if (!boundTab) {
          run = await patchUnifiedRun({
            running: false,
            paused: false,
            stopRequested: true,
            phase: "cancelled",
            finishedAt: new Date().toISOString(),
            current: "Previous bound tab was closed",
          });
        }
      }
      const stored = await chrome.storage.local.get(["pendingLiSyncs", "savedOpportunities", "liRunHistory", "liRunLogs"]);
      sendResponse({
        ok: true,
        run,
        pendingCount: Array.isArray(stored.pendingLiSyncs) ? stored.pendingLiSyncs.length : 0,
        opportunities: Array.isArray(stored.savedOpportunities) ? stored.savedOpportunities : [],
        runHistory: Array.isArray(stored.liRunHistory) ? stored.liRunHistory : [],
        runLogs: Array.isArray(stored.liRunLogs) ? stored.liRunLogs : [],
      });
    })().catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }

  // ---- Single-job Apply & Page Diagnose ----
  if (message.type === "APPLY_CURRENT_JOB" || message.type === "DIAGNOSE_PAGE") {
    const isApply = message.type === "APPLY_CURRENT_JOB";
    let singleSerial = 0;
    let singleStartedAt = "";
    const cfg = message.payload?.config || {};
    (async () => {
      const tab = await getPreferredLinkedInTab(false, message.payload?.jobUrl || null);
      if (!tab || !tab.id) {
        sendResponse({ ok: false, error: "No LinkedIn tab found. Open linkedin.com/jobs first." });
        return;
      }
      if (isApply) {
        singleSerial = Date.now();
        singleStartedAt = new Date().toISOString();
        activeRunContext = true;
        activeSingleTabId = tab.id;
        await saveSingleApplyState({
          active: true,
          tabId: tab.id,
          serial: singleSerial,
          startedAt: singleStartedAt,
        });
        await recordRunHistory({
          serial: singleSerial,
          mode: "current_job",
          queries: ["__current_job__"],
          config: cfg,
          phase: "applying",
          running: true,
          current: tab.title || "Applying to current LinkedIn job...",
          stats: { ...DEFAULT_STATS },
          startedAt: singleStartedAt,
          finishedAt: "",
        });
      }
      const cmd = isApply ? "EXECUTE_APPLY_CURRENT_JOB" : "DIAGNOSE_LINKEDIN_PAGE";
      const res = await sendToTabWithInjection(tab.id, { type: cmd, payload: message.payload || {} });
      if (!isApply) {
        const frames = await scanChildFramesForEasyApply(tab.id);
        sendResponse({ ok: true, diagnosis: res, frames });
      } else if (res && res.ok === false) {
        activeRunContext = false;
        activeSingleTabId = null;
        await saveSingleApplyState({
          active: false,
          tabId: null,
          serial: singleSerial,
          startedAt: singleStartedAt,
        });
        await updateRunHistoryEntry(singleSerial, (existing) => ({
          ...(existing || {}),
          serial: singleSerial,
          mode: "current_job",
          queries: existing?.queries || ["__current_job__"],
          easyApplyOnly: existing?.easyApplyOnly ?? Boolean(cfg.easyApplyOnly),
          scanOnly: existing?.scanOnly ?? Boolean(cfg.scanOnly),
          phase: "error",
          running: false,
          current: res.error || "Failed to start in LinkedIn tab.",
          stats: existing?.stats || { ...DEFAULT_STATS },
          startedAt: existing?.startedAt || singleStartedAt,
          finishedAt: new Date().toISOString(),
        }));
        sendResponse({ ok: false, error: res.error || "Failed to start in LinkedIn tab." });
      } else {
        sendResponse({ ok: true, ...res });
      }
    })().catch(async (err) => {
      if (isApply) {
        activeRunContext = false;
        activeSingleTabId = null;
        if (singleSerial) {
          await saveSingleApplyState({
            active: false,
            tabId: null,
            serial: singleSerial,
            startedAt: singleStartedAt,
          });
          await updateRunHistoryEntry(singleSerial, (existing) => ({
            ...(existing || {}),
            serial: singleSerial,
            mode: "current_job",
            queries: existing?.queries || ["__current_job__"],
            easyApplyOnly: existing?.easyApplyOnly ?? Boolean(cfg.easyApplyOnly),
            scanOnly: existing?.scanOnly ?? Boolean(cfg.scanOnly),
            phase: "error",
            running: false,
            current: err?.message || "Failed to send command to tab.",
            stats: existing?.stats || { ...DEFAULT_STATS },
            startedAt: existing?.startedAt || singleStartedAt,
            finishedAt: new Date().toISOString(),
          }));
        }
      }
      sendResponse({ ok: false, error: err.message });
    });
    return true;
  }

  // ---- Content script ownership & updates (strictly verified by boundTabId) ----
  if (message.type === "CHECK_UNIFIED_OWNERSHIP") {
    loadUnifiedRun().then((run) => {
      const senderTabId = sender?.tab?.id;
      const isTopFrame = sender?.frameId === undefined || sender.frameId === 0;
      const valid = Boolean(
        isTopFrame && run && run.running && !run.stopRequested && !run.awaitingInitialMessage &&
        senderTabId && run.boundTabId === senderTabId
      );
      sendResponse({ ok: valid, run: valid ? run : null });
    }).catch(() => sendResponse({ ok: false, run: null }));
    return true;
  }

  if (message.type === "UPDATE_UNIFIED_RUN") {
    loadUnifiedRun().then(async (run) => {
      if (!run || (sender?.tab?.id && run.boundTabId && sender.tab.id !== run.boundTabId)) {
        sendResponse({ ok: false });
        return;
      }
      // Validate run serial to prevent stale messages from previous runs modifying current run
      if (message.serial !== undefined && run.serial !== message.serial) {
        logToUI(`Rejected UPDATE_UNIFIED_RUN: serial mismatch (expected ${run.serial}, got ${message.serial})`, "warn");
        sendResponse({ ok: false, error: "serial_mismatch" });
        return;
      }
      const patch = message.patch || {};
      if (run.stopRequested && patch.running !== false) {
        sendResponse({ ok: false, stopRequested: true });
        return;
      }
      const next = await patchUnifiedRun(patch);
      if (next && next.running === false) {
        notifyUI("UNIFIED_FINISHED", { reason: next.phase || "done", run: next });
      }
      sendResponse({ ok: true, run: next });
    }).catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }

  if (message.type === "CONTENT_UNIFIED_LOG" || (message.type === "UNIFIED_LOG" && sender?.tab)) {
    if (message.data?.text) persistRunLog(message.data.text, message.data.level || "info");
    notifyUI("UNIFIED_LOG", { data: message.data });
    sendResponse({ ok: true });
    return true;
  }

  if (message.type === "CLEAR_RUN_LOGS") {
    chrome.storage.local.set({ liRunLogs: [] }).then(() => sendResponse({ cleared: true })).catch(() => sendResponse({ cleared: false }));
    return true;
  }

  if (message.type === "RECORD_EASY_APPLY_OUTCOME") {
    recordEasyApplyOutcome(message.payload || {}).then(sendResponse).catch((err) => {
      sendResponse({ ok: false, error: err.message });
    });
    return true;
  }

  if (message.type === "SINGLE_APPLY_FINISHED") {
    (async () => {
      activeRunContext = false;
      activeSingleTabId = null;
      const singleState = await loadSingleApplyState();
      const serial = singleState?.serial || Date.now();
      const startedAt = singleState?.startedAt || new Date().toISOString();
      const finishedAt = new Date().toISOString();
      if (singleState) {
        await saveSingleApplyState({
          active: false,
          tabId: null,
          serial: singleState.serial || serial,
          startedAt: singleState.startedAt || startedAt,
        });
      }
      const stats = message.stats || message.payload?.stats || null;
      const outcome = String(message.outcome || message.payload?.outcome || "").trim();
      const title = String(message.title || message.payload?.title || "").trim();
      const company = String(message.company || message.payload?.company || "").trim();
      const normalizedOutcome = outcome.toLowerCase();
      const phase = normalizedOutcome === "error"
        ? "error"
        : (normalizedOutcome === "cancelled" || normalizedOutcome === "stopped" ? "cancelled" : "done");

      await updateRunHistoryEntry(serial, (existing) => {
        const mergedStats = stats
          ? { ...DEFAULT_STATS, ...stats }
          : (existing?.stats ? { ...DEFAULT_STATS, ...existing.stats } : { ...DEFAULT_STATS });
        const jobLabel = title
          ? `${title}${company ? ` @ ${company}` : ""}`
          : "";
        let currentText = existing?.current || "";
        if (jobLabel) {
          currentText = outcome ? `${jobLabel} (${outcome})` : jobLabel;
        } else if (outcome && !currentText.includes(outcome)) {
          currentText = currentText ? `${currentText} (${outcome})` : `Single job: ${outcome}`;
        } else if (!currentText) {
          currentText = "Single job finished";
        }
        return {
          serial,
          mode: "current_job",
          queries: existing?.queries || ["__current_job__"],
          easyApplyOnly: existing?.easyApplyOnly ?? false,
          scanOnly: existing?.scanOnly ?? false,
          phase,
          running: false,
          current: currentText,
          stats: mergedStats,
          startedAt: existing?.startedAt || startedAt,
          finishedAt,
        };
      });
      notifyUI("UNIFIED_FINISHED", { reason: "single_done" });
      sendResponse({ ok: true });
    })().catch((err) => sendResponse({ ok: false, error: err?.message || String(err) }));
    return true;
  }

  // ---- Shared AI / Resume / Frame / Storage Helpers ----
  if (message.type === "GET_RESUME_PDF") {
    getResumePdf(message.payload || {}).then((resume) => sendResponse({ resume })).catch(() => sendResponse({ resume: null }));
    return true;
  }

  if (message.type === "SOLVE_LINKEDIN_FIELDS") {
    solveLinkedInModalFields({ ...(message.payload || {}), tabId: sender?.tab?.id })
      .then(sendResponse)
      .catch((err) => sendResponse({ answers: {}, error: err.message }));
    return true;
  }

  if (message.type === "SCAN_CROSS_FRAMES") {
    const tabId = sender?.tab?.id;
    if (!tabId) {
      sendResponse({ frames: [] });
      return true;
    }
    scanChildFramesForEasyApply(tabId).then((frames) => sendResponse({ frames })).catch(() => sendResponse({ frames: [] }));
    return true;
  }

  if (message.type === "RUN_MODAL_IN_FRAME") {
    const tabId = sender?.tab?.id;
    const frameId = message.frameId;
    if (!tabId || frameId === undefined) {
      sendResponse({ status: "COULDNT", reason: "Missing frame target" });
      return true;
    }
    chrome.scripting.executeScript({ target: { tabId, frameIds: [frameId] }, files: ["content.js"] })
      .then(() => {
        chrome.tabs.sendMessage(tabId, { type: "EXECUTE_MODAL_IN_FRAME", payload: message.payload }, { frameId }, (res) => {
          if (chrome.runtime.lastError) {
            sendResponse({ status: "COULDNT", reason: chrome.runtime.lastError.message });
          } else {
            sendResponse(res || { status: "COULDNT", reason: "No response from frame" });
          }
        });
      })
      .catch((err) => sendResponse({ status: "COULDNT", reason: err.message }));
    return true;
  }

  if (message.type === "AUTO_SAVE_QA") {
    saveLearnedAnswers(message.pairs).then(() => sendResponse({ saved: true })).catch(() => sendResponse({ saved: false }));
    return true;
  }

  if (message.type === "CLEAR_OPPORTUNITIES") {
    const clearRun = opportunityPersistQueue.then(async () => {
      await chrome.storage.local.set({ savedOpportunities: [] });
      notifyUI("OPPORTUNITY_UPDATED", { savedOpportunities: [] });
    });
    opportunityPersistQueue = clearRun.catch(() => {});
    clearRun.then(() => sendResponse({ cleared: true })).catch((err) => sendResponse({ cleared: false, error: err?.message || String(err) }));
    return true;
  }

  return false;
});

chrome.tabs.onRemoved.addListener((tabId) => {
  loadUnifiedRun().then(async (run) => {
    if (run && run.running && run.boundTabId === tabId) {
      await patchUnifiedRun({
        running: false,
        paused: false,
        stopRequested: true,
        phase: "cancelled",
        finishedAt: new Date().toISOString(),
        current: "Bound LinkedIn tab was closed",
      });
      notifyUI("UNIFIED_FINISHED", { reason: "tab_closed" });
    }
    const singleState = await loadSingleApplyState();
    if (singleState && singleState.active && singleState.tabId === tabId) {
      activeRunContext = false;
      activeSingleTabId = null;
      await saveSingleApplyState({
        active: false,
        tabId: null,
        serial: singleState.serial,
        startedAt: singleState.startedAt || "",
      });
      await updateRunHistoryEntry(singleState.serial, (existing) => ({
        ...(existing || {}),
        serial: singleState.serial,
        mode: "current_job",
        queries: existing?.queries || ["__current_job__"],
        easyApplyOnly: existing?.easyApplyOnly ?? false,
        scanOnly: existing?.scanOnly ?? false,
        phase: "cancelled",
        running: false,
        current: "Bound LinkedIn tab was closed",
        stats: existing?.stats || { ...DEFAULT_STATS },
        startedAt: existing?.startedAt || singleState.startedAt || "",
        finishedAt: new Date().toISOString(),
      }));
      notifyUI("UNIFIED_FINISHED", { reason: "tab_closed" });
    }
  }).catch(() => {});
});

if (chrome.tabs && chrome.tabs.onUpdated && chrome.tabs.onUpdated.addListener) {
  chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
    if (changeInfo.status !== "complete") return;
    const url = changeInfo.url || tab?.url || "";
    if (!url || !/^https:\/\/(?:[\w-]+\.)?linkedin\.com\//i.test(url)) return;
    loadUnifiedRun().then((run) => {
      if (!run || !run.running || run.stopRequested || run.awaitingInitialMessage) return;
      if (run.boundTabId !== tabId) return;
      chrome.scripting.executeScript({ target: { tabId }, files: ["content.js"] }).catch(() => {});
    }).catch(() => {});
  });
}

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
