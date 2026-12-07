const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const EXT_DIR = path.join(__dirname, '..', 'linkedin-agent-extension');

function loadBackgroundHarness(fetchImpl, opts = {}) {
  const storage = opts.storage ? { ...opts.storage } : {};
  const listeners = [];
  const tabUpdatedListeners = [];
  const tabRemovedListeners = [];
  const executedScripts = [];
  const tabsList = opts.tabs || [];
  const tabsObj = {
    onRemoved: { addListener(fn) { tabRemovedListeners.push(fn); } },
    onUpdated: { addListener(fn) { tabUpdatedListeners.push(fn); } },
    query(q) {
      if (q && q.active && q.lastFocusedWindow) {
        return Promise.resolve(tabsList.filter((t) => t.active));
      }
      return Promise.resolve(tabsList);
    },
    sendMessage(tabId, msg, cb) {
      if (opts.tabsSendMessage) {
        return opts.tabsSendMessage(tabId, msg, cb, context.chrome.runtime);
      }
      if (cb) cb({ ok: true, started: true });
    },
    update() { return Promise.resolve(); },
  };
  if (!opts.omitTabsGet) {
    tabsObj.get = (tabId) => {
      const found = tabsList.find((t) => t.id === tabId);
      return found ? Promise.resolve(found) : Promise.reject(new Error(`No tab with id: ${tabId}`));
    };
  }
  if (opts.captureVisibleTab) {
    tabsObj.captureVisibleTab = opts.captureVisibleTab;
  }
  const context = {
    __listeners: listeners,
    __tabUpdatedListeners: tabUpdatedListeners,
    __tabRemovedListeners: tabRemovedListeners,
    __executedScripts: executedScripts,
    chrome: {
      storage: {
        local: {
          async get(keys) {
            if (typeof keys === 'string') return { [keys]: storage[keys] };
            if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, storage[k]]));
            return { ...storage };
          },
          async set(vals) { Object.assign(storage, vals); },
        },
      },
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        onInstalled: { addListener() {} },
        sendMessage() { return Promise.resolve({ ok: true }); },
        lastError: null,
      },
      tabs: tabsObj,
      scripting: {
        executeScript(arg) {
          if (opts.executeScript) return opts.executeScript(arg);
          executedScripts.push(arg);
          return Promise.resolve([]);
        },
      },
      sidePanel: { setPanelBehavior() { return Promise.resolve(); } },
    },
    fetch: fetchImpl,
    AbortController,
    URL,
    URLSearchParams,
    Promise,
    Date,
    Map,
    Set,
    Array,
    Object,
    String,
    Number,
    Boolean,
    RegExp,
    Math,
    JSON,
    Error,
    setTimeout,
    clearTimeout,
    console,
  };
  vm.createContext(context);
  const src = `${fs.readFileSync(path.join(EXT_DIR, 'background.js'), 'utf8')}\n;globalThis.__bg = {
    syncJobsInBatches,
    recordEasyApplyOutcome,
    flushPendingSyncs,
    queuePendingSync,
    callNVIDIA,
    saveLearnedAnswers,
    saveOpportunityCard,
    solveLinkedInModalFields,
    getPreferredLinkedInTab,
    recordRunHistory,
    saveUnifiedRun,
    SENSITIVE_REGEX,
    listeners: __listeners,
    tabUpdatedListeners: __tabUpdatedListeners,
    tabRemovedListeners: __tabRemovedListeners,
    executedScripts: __executedScripts,
    resetWorkerMemory() { unifiedRun = null; activeRunContext = false; activeSingleTabId = null; },
  };`;
  vm.runInContext(src, context);
  return { bg: context.__bg, storage };
}

function loadContentHarness() {
  const storage = {};
  const location = { href: 'https://www.linkedin.com/jobs/search/', origin: 'https://www.linkedin.com', assign(v) { this.href = v; } };
  const doc = {
    body: { innerText: '' },
    querySelector() { return null; },
    querySelectorAll() { return []; },
  };
  const win = {
    location,
    innerWidth: 1400,
    innerHeight: 900,
    getComputedStyle() { return { display: 'block', visibility: 'visible', opacity: '1' }; },
    addEventListener() {},
    removeEventListener() {},
    scrollBy() {},
  };
  const chrome = {
    storage: {
      local: {
        async get(k) { return typeof k === 'string' ? { [k]: storage[k] } : {}; },
        async set(v) { Object.assign(storage, v); },
      },
    },
    runtime: {
      onMessage: { addListener() {} },
      sendMessage() { return Promise.resolve({ ok: false }); },
      lastError: null,
    },
  };
  const context = {
    window: win,
    document: doc,
    location,
    chrome,
    crypto: webcrypto,
    TextEncoder,
    URL,
    URLSearchParams,
    Date,
    Promise,
    Map,
    Set,
    Array,
    Object,
    String,
    Number,
    Boolean,
    RegExp,
    Math,
    JSON,
    Error,
    Uint8Array,
    ShadowRoot: function ShadowRoot() {},
    setTimeout(fn) { fn(); return 0; },
    clearTimeout() {},
    console,
  };
  vm.createContext(context);
  let src = fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8');
  src = src.replace(/\}\)\(\);\s*$/, `
    window.__ct = { escHtml, isNonJobElement, evaluateJobExperience, findQaAnswer, checkLinkedInSubmitConfirmation, loadCards };
  })();`);
  vm.runInContext(src, context);
  return { ct: win.__ct, doc, location };
}

test('background batches >200 jobs and queues/flushes offline Easy Apply issues', async () => {
  let online = false;
  const calls = [];
  const { bg, storage } = loadBackgroundHarness(async (url, opts) => {
    calls.push({ url, body: JSON.parse(opts.body) });
    if (!online) throw new Error('ECONNREFUSED');
    const body = JSON.parse(opts.body);
    return {
      ok: true,
      status: 200,
      async text() {
        return JSON.stringify({ ok: true, added: body.jobs ? body.jobs.length : 1, duplicates: 0, rejected: 0, saved: true });
      },
    };
  });

  // 1. Offline Easy Apply issue gets queued cleanly
  const offlineRes = await bg.recordEasyApplyOutcome({
    jobId: '9001',
    title: 'Data Analyst',
    company: 'Acme',
    applied: false,
    reason: 'Missing Looker answer',
  });
  assert.equal(offlineRes.queued, true);
  assert.equal(storage.pendingLiSyncs.length, 1);
  assert.equal(storage.pendingLiSyncs[0].endpoint, '/api/linkedin/easy_apply_outcome');

  // 2. Come online -> flushPendingSyncs delivers queued Easy Apply issue
  online = true;
  const flushed = await bg.flushPendingSyncs();
  assert.equal(flushed.flushed, 1);
  assert.equal(flushed.remaining, 0);

  // 3. Batching >200 jobs splits into 200 + 50
  calls.length = 0;
  const jobs = Array.from({ length: 250 }, (_, i) => ({ jobId: String(800000 + i) }));
  const batchRes = await bg.syncJobsInBatches({ source: 'linkedin_search', jobs });
  assert.equal(batchRes.ok, true);
  assert.equal(calls.length, 2);
  assert.equal(calls[0].body.jobs.length, 200);
  assert.equal(calls[1].body.jobs.length, 50);

  // 4. SENSITIVE_REGEX uses real word boundaries
  assert.equal(bg.SENSITIVE_REGEX.test('Enter PIN'), true);
  assert.equal(bg.SENSITIVE_REGEX.test('opinions'), false);
});

test('background CHECK_UNIFIED_OWNERSHIP isolates to boundTabId only', async () => {
  const { bg, storage } = loadBackgroundHarness(async () => ({ ok: true, status: 200, async text() { return '{}'; } }));
  storage.liUnifiedRun = { serial: 123, boundTabId: 42, running: true, stopRequested: false };
  const listener = bg.listeners[0];

  const checkTab = (tabId) => new Promise((resolve) => {
    listener({ type: 'CHECK_UNIFIED_OWNERSHIP' }, { tab: { id: tabId } }, resolve);
  });

  const ownerRes = await checkTab(42);
  assert.equal(ownerRes.ok, true);
  const rogueRes = await checkTab(99);
  assert.equal(rogueRes.ok, false);
});

test('content script escapes HTML, excludes company links, matches Q&A phrases, and avoids JD applied false-positive', () => {
  const { ct, doc } = loadContentHarness();
  assert.equal(ct.escHtml(`<a href="x&y">'test'</a>`), '&lt;a href=&quot;x&amp;y&quot;&gt;&#39;test&#39;&lt;/a&gt;');

  const companyLink = {
    innerText: 'Google Company Page',
    getAttribute(k) { return k === 'href' ? 'https://www.linkedin.com/company/google/' : null; },
  };
  assert.equal(ct.isNonJobElement(companyLink), true);

  const jobCardWithLogoLink = {
    innerText: 'Data Analyst at Google',
    getAttribute() { return null; },
    querySelector() { return companyLink; },
  };
  assert.equal(ct.isNonJobElement(jobCardWithLogoLink), false);

  assert.equal(ct.evaluateJobExperience('Senior Data Analyst', '', '').eligible, false);
  assert.equal(ct.evaluateJobExperience('Data Analyst', '', 'Requires 3+ years of experience').eligible, false);
  assert.equal(ct.evaluateJobExperience('Associate Data Analyst', '', '0-1 years SQL').eligible, true);

  const qa = [{ question: 'notice period', phrases: ['notice period', 'earliest start'], answer: '15' }];
  assert.equal(ct.findQaAnswer(qa, 'What is your earliest start date?'), '15');

  // JD containing the word "applied" must NOT trigger false-positive submission confirmation
  doc.querySelector = (sel) => sel === '.jobs-search__job-details--container'
    ? {
      isConnected: true,
      innerText: 'Applied statistics and applied machine learning required.',
      getBoundingClientRect() { return { width: 500, height: 500 }; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
    }
    : null;
  assert.equal(ct.checkLinkedInSubmitConfirmation(), false);
});

test('sidepanel HTML contains every referenced element ID and valid esc()', () => {
  const html = fs.readFileSync(path.join(EXT_DIR, 'sidepanel.html'), 'utf8');
  const js = fs.readFileSync(path.join(EXT_DIR, 'sidepanel.js'), 'utf8');
  const ids = [...js.matchAll(/document\.getElementById\("([^"]+)"\)/g)].map((m) => m[1]);
  assert.ok(ids.length > 25);
  for (const id of ids) {
    assert.ok(html.includes(`id="${id}"`), `Missing DOM element id="${id}" in sidepanel.html`);
  }
  assert.ok(!js.includes('.replace(/</g, "<")'), 'Broken HTML entity escaper must not exist');
});

test('background START_UNIFIED_RUN current_page preserves startPageUrl, clears awaitingInitialMessage, and reinjects on tab navigation', async () => {
  const activeUrl = 'https://www.linkedin.com/company/acme/jobs/';
  const { bg, storage } = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    { tabs: [{ id: 77, active: true, url: activeUrl, title: 'Acme Jobs' }] }
  );
  const listener = bg.listeners[0];
  const send = (msg, sender = {}) => new Promise((resolve) => {
    const ret = listener(msg, sender, resolve);
    if (ret !== true) resolve(ret);
  });

  const startRes = await send({
    type: 'START_UNIFIED_RUN',
    queries: [],
    config: { mode: 'current_page', maxJobs: 10 },
  });
  assert.equal(startRes.ok, true);
  assert.equal(startRes.run.boundTabId, 77);
  assert.equal(startRes.run.startPageUrl, activeUrl);
  assert.equal(startRes.run.returnSearchUrl, activeUrl);
  assert.equal(startRes.run.awaitingInitialMessage, false);
  assert.equal(storage.liUnifiedRun.startPageUrl, activeUrl);
  assert.equal(storage.liUnifiedRun.awaitingInitialMessage, false);

  const ownership = await send({ type: 'CHECK_UNIFIED_OWNERSHIP' }, { tab: { id: 77 } });
  assert.equal(ownership.ok, true);
  assert.equal(ownership.run.startPageUrl, activeUrl);

  bg.executedScripts.length = 0;
  bg.tabUpdatedListeners[0](77, { status: 'complete', url: activeUrl }, { id: 77, url: activeUrl });
  bg.tabUpdatedListeners[0](999, { status: 'complete', url: activeUrl }, { id: 999, url: activeUrl });
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(bg.executedScripts.length, 1);
  assert.equal(bg.executedScripts[0].target.tabId, 77);
  assert.equal(bg.executedScripts[0].files.length, 1);
  assert.equal(bg.executedScripts[0].files[0], 'content.js');
});

test('content.js never references undefined logToUI and loadCards always returns an array with completionReason', async () => {
  const contentSrc = fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8');
  assert.equal(/\blogToUI\b/.test(contentSrc), false, 'content.js must use emitLog/console, never undefined logToUI');

  const { ct, location } = loadContentHarness();
  location.href = 'https://www.linkedin.com/jobs/view/4490009999/';
  const singleRes = await ct.loadCards(10, null, null);
  assert.equal(Array.isArray(singleRes), true);
  assert.equal(singleRes.length, 1);
  assert.equal(singleRes[0].isSingleJob, true);
  assert.equal(singleRes.completionReason, 'singleJobView');
});

test('background START_UNIFIED_RUN recovers from stale running state when boundTabId no longer exists', async () => {
  const activeUrl = 'https://www.linkedin.com/jobs/search/?keywords=data+analyst';
  const { bg, storage } = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    { tabs: [{ id: 88, active: true, url: activeUrl, title: 'Data Analyst Jobs' }] }
  );
  storage.liUnifiedRun = { serial: 999, boundTabId: 55, running: true, phase: 'scanning' };

  const listener = bg.listeners[0];
  const send = (msg, sender = {}) => new Promise((resolve) => {
    const ret = listener(msg, sender, resolve);
    if (ret !== true) resolve(ret);
  });

  // Closed tab 55 is stale -> START_UNIFIED_RUN clears it and starts cleanly on tab 88
  const startRes = await send({
    type: 'START_UNIFIED_RUN',
    queries: [],
    config: { mode: 'current_page', maxJobs: 5 },
  });
  assert.equal(startRes.ok, true);
  assert.equal(startRes.run.boundTabId, 88);

  // Active tab 88 is alive -> second concurrent START_UNIFIED_RUN must be blocked
  const startBlocked = await send({
    type: 'START_UNIFIED_RUN',
    queries: [],
    config: { mode: 'current_page', maxJobs: 5 },
  });
  assert.equal(startBlocked.ok, false);
});

test('BUG-07: START_UNIFIED_RUN initializes pendingEasyApply: null and awaits liRunHistory persistence', async () => {
  const activeUrl = 'https://www.linkedin.com/jobs/search/?keywords=data+analyst';
  const { bg, storage } = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    { tabs: [{ id: 101, active: true, url: activeUrl, title: 'Search Jobs' }] }
  );
  const listener = bg.listeners[0];
  const send = (msg, sender = {}) => new Promise((resolve) => {
    const ret = listener(msg, sender, resolve);
    if (ret !== true) resolve(ret);
  });

  const startRes = await send({
    type: 'START_UNIFIED_RUN',
    queries: ['data analyst'],
    config: { mode: 'auto_roles', easyApplyOnly: true, scanOnly: false },
  });
  assert.equal(startRes.ok, true);
  assert.equal(startRes.run.pendingEasyApply, null);
  assert.equal(storage.liUnifiedRun.pendingEasyApply, null);
  // Immediately available without arbitrary setTimeout delay
  assert.equal(Array.isArray(storage.liRunHistory), true);
  assert.equal(storage.liRunHistory.length, 1);
  assert.equal(storage.liRunHistory[0].serial, startRes.run.serial);
  assert.equal(storage.liRunHistory[0].easyApplyOnly, true);
});

test('BUG-07: APPLY_CURRENT_JOB + SINGLE_APPLY_FINISHED records current_job history, cleans up on tab-send failure, and preserves learned Q&A + screenshot tabId after MV3 restart', async () => {
  const jobUrl = 'https://www.linkedin.com/jobs/view/4490011223/';
  let capturedWindowId = null;
  const { bg, storage } = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return JSON.stringify({ saved: true }); } }),
    {
      tabs: [{ id: 202, active: true, windowId: 9, url: jobUrl, title: 'Data Analyst at Acme' }],
      captureVisibleTab(winId) {
        capturedWindowId = winId;
        return Promise.resolve('data:image/jpeg;base64,ZmFrZQ==');
      },
    }
  );
  storage.nvidiaApiKey = 'nvapi-test';
  const listener = bg.listeners[0];
  const send = (msg, sender = {}) => new Promise((resolve) => {
    const ret = listener(msg, sender, resolve);
    if (ret !== true) resolve(ret);
  });

  // 1. Start APPLY_CURRENT_JOB -> persists liSingleApplyState and initial current_job history
  const applyRes = await send({
    type: 'APPLY_CURRENT_JOB',
    payload: { config: { easyApplyOnly: true }, userProfile: { firstName: 'A', lastName: 'B' }, qaMemory: [], jobUrl },
  });
  assert.equal(applyRes.ok, true);
  assert.equal(storage.liSingleApplyState.active, true);
  assert.equal(storage.liSingleApplyState.tabId, 202);
  assert.equal(storage.liRunHistory[0].mode, 'current_job');
  assert.equal(storage.liRunHistory[0].running, true);

  // 2. Simulate MV3 service worker restart mid-modal
  bg.resetWorkerMemory();

  // saveLearnedAnswers must still persist via liSingleApplyState after worker restart
  await bg.saveLearnedAnswers([{ question: 'Years of SQL?', answer: '2' }]);
  assert.equal(storage.qaMemory.length, 1);
  assert.equal(storage.qaMemory[0].question, 'Years of SQL?');
  assert.equal(storage.qaMemory[0].answer, '2');

  // solveLinkedInModalFields screenshot capture falls back to persisted liSingleApplyState.tabId
  await bg.solveLinkedInModalFields({
    jobTitle: 'Data Analyst',
    company: 'Acme',
    fields: [],
    errors: [],
    userProfile: {},
    qaMemory: [],
    includeScreenshot: true,
    tabId: 202,
  });
  assert.equal(capturedWindowId, 9);

  // 3. SINGLE_APPLY_FINISHED finalizes current_job history even for external/skipped runs without RECORD_EASY_APPLY_OUTCOME
  const finRes = await send({
    type: 'SINGLE_APPLY_FINISHED',
    outcome: 'external',
    title: 'Data Analyst',
    company: 'Acme',
    stats: { scanned: 1, savedExternal: 1, skipped: 0 },
  });
  assert.equal(finRes.ok, true);
  assert.equal(storage.liSingleApplyState.active, false);
  assert.equal(storage.liSingleApplyState.tabId, null);
  assert.equal(storage.liRunHistory[0].mode, 'current_job');
  assert.equal(storage.liRunHistory[0].running, false);
  assert.equal(storage.liRunHistory[0].phase, 'done');
  assert.equal(storage.liRunHistory[0].stats.savedExternal, 1);
  assert.ok(storage.liRunHistory[0].finishedAt);

  // 4. Tab-send failure during APPLY_CURRENT_JOB cleans up liSingleApplyState
  const failHarness = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    {
      tabs: [{ id: 303, active: true, url: jobUrl, title: 'Broken Tab' }],
      tabsSendMessage(_tabId, _msg, cb, runtime) {
        runtime.lastError = { message: 'Could not establish connection' };
        cb(undefined);
        runtime.lastError = null;
      },
    }
  );
  const failSend = (msg, sender = {}) => new Promise((resolve) => {
    const ret = failHarness.bg.listeners[0](msg, sender, resolve);
    if (ret !== true) resolve(ret);
  });
  const failRes = await failSend({ type: 'APPLY_CURRENT_JOB', payload: { config: {}, jobUrl } });
  assert.equal(failRes.ok, false);
  assert.equal(failHarness.storage.liSingleApplyState.active, false);
  assert.equal(failHarness.storage.liSingleApplyState.tabId, null);
  assert.equal(failHarness.storage.liRunHistory[0].phase, 'error');
  assert.equal(failHarness.storage.liRunHistory[0].running, false);
});

test('BUG-07: GET_UNIFIED_STATE reconciles stale running: true when tab is missing and safely skips when chrome.tabs.get is omitted', async () => {
  const { bg, storage } = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    {
      tabs: [],
      storage: {
        liUnifiedRun: { serial: 555, boundTabId: 999, running: true, phase: 'scanning', stats: {} },
      },
    }
  );
  const send = (msg) => new Promise((resolve) => {
    const ret = bg.listeners[0](msg, {}, resolve);
    if (ret !== true) resolve(ret);
  });

  const stateRes = await send({ type: 'GET_UNIFIED_STATE' });
  assert.equal(stateRes.ok, true);
  assert.equal(stateRes.run.running, false);
  assert.equal(stateRes.run.phase, 'cancelled');
  assert.equal(storage.liUnifiedRun.phase, 'cancelled');
  assert.equal(storage.liRunHistory[0].phase, 'cancelled');

  // When chrome.tabs.get is omitted (e.g. Playwright harness mock), GET_UNIFIED_STATE must not throw
  const noTabsGet = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    {
      omitTabsGet: true,
      storage: {
        liUnifiedRun: { serial: 777, boundTabId: 888, running: true, phase: 'scanning', stats: {} },
      },
    }
  );
  const noTabsSend = (msg) => new Promise((resolve) => {
    const ret = noTabsGet.bg.listeners[0](msg, {}, resolve);
    if (ret !== true) resolve(ret);
  });
  const safeRes = await noTabsSend({ type: 'GET_UNIFIED_STATE' });
  assert.equal(safeRes.ok, true);
  assert.equal(safeRes.run.running, true);
});

test('BUG-07: getPreferredLinkedInTab(true) falls back to open linkedin.com tab when no /jobs/ tab exists', async () => {
  const { bg } = loadBackgroundHarness(
    async () => ({ ok: true, status: 200, async text() { return '{}'; } }),
    {
      tabs: [
        { id: 10, active: false, url: 'https://example.com/' },
        { id: 20, active: true, url: 'https://www.linkedin.com/feed/' },
      ],
    }
  );
  const picked = await bg.getPreferredLinkedInTab(true);
  assert.ok(picked);
  assert.equal(picked.id, 20);
});

test('BUG-09: queuePendingSync mid-flight during flushPendingSyncs preserves newly queued items in pendingLiSyncs', async () => {
  let releaseFirstFetch;
  const firstFetchStarted = new Promise((resolve) => {
    releaseFirstFetch = resolve;
  });
  let unblockFetch;
  const fetchBlocker = new Promise((resolve) => {
    unblockFetch = resolve;
  });
  let fetchCount = 0;

  const { bg, storage } = loadBackgroundHarness(async (_url, opts) => {
    fetchCount++;
    if (fetchCount === 1) {
      releaseFirstFetch();
      await fetchBlocker;
    }
    return { ok: true, status: 200, async text() { return JSON.stringify({ saved: true, ok: true }); } };
  });

  await bg.queuePendingSync('/api/linkedin/easy_apply_outcome', { jobId: '101', title: 'First', company: 'Co1' });
  const flushPromise = bg.flushPendingSyncs();
  await firstFetchStarted;

  // Queue a second item while first item flush is mid-flight over HTTP
  await bg.queuePendingSync('/api/linkedin/easy_apply_outcome', { jobId: '202', title: 'Second', company: 'Co2' });
  unblockFetch();

  const flushRes = await flushPromise;
  assert.equal(flushRes.flushed, 1);
  assert.equal(flushRes.remaining, 1);
  assert.equal(storage.pendingLiSyncs.length, 1);
  assert.equal(storage.pendingLiSyncs[0].payload.jobId, '202');
});

test('BUG-09: callNVIDIA retries the same model once without response_format on HTTP 400 before fallback', async () => {
  const sentPayloads = [];
  const { bg } = loadBackgroundHarness(async (_url, opts) => {
    const body = JSON.parse(opts.body);
    sentPayloads.push(body);
    if (sentPayloads.length === 1) {
      return {
        ok: false,
        status: 400,
        async text() { return JSON.stringify({ error: { message: 'response_format is not supported' } }); },
      };
    }
    return {
      ok: true,
      status: 200,
      async json() {
        return { choices: [{ message: { content: JSON.stringify({ answers: { '0': 'Yes' } }) } }] };
      },
      async text() {
        return JSON.stringify({ choices: [{ message: { content: JSON.stringify({ answers: { '0': 'Yes' } }) } }] });
      },
    };
  });

  const result = await bg.callNVIDIA(
    'nvapi-test',
    ['model-primary', 'model-fallback'],
    'System',
    'User'
  );
  assert.deepEqual(result, { answers: { '0': 'Yes' } });
  assert.equal(sentPayloads.length, 2);
  assert.equal(sentPayloads[0].model, 'model-primary');
  assert.deepEqual(sentPayloads[0].response_format, { type: 'json_object' });
  assert.equal(sentPayloads[1].model, 'model-primary');
  assert.equal('response_format' in sentPayloads[1], false);
});
