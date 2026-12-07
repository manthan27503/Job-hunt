// background.js - the only place that talks to the local jobhunt receiver.
// A content script on https://www.linkedin.com cannot reliably fetch
// http://127.0.0.1, so every receiver call goes through this service worker.

const DEFAULT_ENDPOINT = "http://127.0.0.1:8765";
const DEFAULT_SETTINGS = {
  endpoint: DEFAULT_ENDPOINT,
  maxJobs: 25,
  minDelay: 1200,
  maxDelay: 2800,
  autoSync: true,
  dryRun: false
};

async function getSettings() {
  try {
    const stored = await chrome.storage.local.get("liSettings");
    return { ...DEFAULT_SETTINGS, ...(stored.liSettings || {}) };
  } catch (e) {
    return { ...DEFAULT_SETTINGS };
  }
}

function normaliseEndpoint(raw) {
  let value = String(raw || DEFAULT_ENDPOINT).trim();
  if (!/^https?:\/\//i.test(value)) value = "http://" + value;
  return value.replace(/\/+$/, "");
}

async function request(path, options = {}, timeoutMs = 60000) {
  const settings = await getSettings();
  const base = normaliseEndpoint(settings.endpoint);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), Math.max(1000, timeoutMs));
  try {
    const response = await fetch(base + path, {
      ...options,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...(options.headers || {})
      }
    });
    const text = await response.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : {};
    } catch (e) {
      data = { raw: text.slice(0, 500) };
    }
    if (!response.ok) {
      return {
        ok: false,
        status: response.status,
        error: (data && (data.error || data.message)) || `HTTP ${response.status}`,
        data
      };
    }
    return { ok: true, status: response.status, data };
  } catch (e) {
    const message = e && e.name === "AbortError"
      ? `The local receiver did not answer within ${Math.round(timeoutMs / 1000)}s.`
      : `Cannot reach ${base}. Start start_sync_server.bat and try again. (${e})`;
    return { ok: false, error: message };
  } finally {
    clearTimeout(timer);
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (!message || !message.type) return false;

  if (message.type === "SYNC_JOBS") {
    request("/api/linkedin/recommended", {
      method: "POST",
      body: JSON.stringify(message.payload || {})
    }, 240000).then(sendResponse);
    return true;
  }

  if (message.type === "CHECK_JOB") {
    request("/api/linkedin/check", {
      method: "POST",
      body: JSON.stringify(message.payload || {})
    }, 90000).then(sendResponse);
    return true;
  }

  if (message.type === "GET_PROVIDERS") {
    request("/api/linkedin/providers", { method: "GET" }, 15000).then(sendResponse);
    return true;
  }

  if (message.type === "GET_LINKEDIN_SETTINGS") {
    request("/api/linkedin/settings", { method: "GET" }, 15000).then(sendResponse);
    return true;
  }

  if (message.type === "PING_RECEIVER") {
    request("/health", { method: "GET" }, 8000).then(sendResponse);
    return true;
  }

  return false;
});
