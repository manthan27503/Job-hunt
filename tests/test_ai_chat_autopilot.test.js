const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const EXT_DIR = path.join(__dirname, '..', 'ai-agent-extension');

function loadBackground(fetchImpl, opts = {}) {
  const storageLocal = { ...(opts.storageLocal || {}) };
  const storageSession = { ...(opts.storageSession || {}) };
  const listeners = [];
  const runtimeMessages = [];
  const sentTabMessages = [];
  const tabUpdates = [];
  const tabsById = new Map(
    (opts.tabs || [{ id: 101, url: 'https://example.com/form', title: 'Event Form', active: true, status: 'complete', windowId: 1 }])
      .map((t) => [t.id, t])
  );

  const defaultFetch = async () => ({ ok: false, status: 503, async json() { return null; }, async text() { return ''; } });

  const context = {
    __listeners: listeners,
    __runtimeMessages: runtimeMessages,
    __sentTabMessages: sentTabMessages,
    __tabUpdates: tabUpdates,
    chrome: {
      storage: {
        local: {
          async get(keys) {
            if (typeof keys === 'string') return { [keys]: storageLocal[keys] };
            if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, storageLocal[k]]));
            return { ...storageLocal };
          },
          async set(vals) { Object.assign(storageLocal, vals); }
        },
        session: {
          async get(keys) {
            if (typeof keys === 'string') return { [keys]: storageSession[keys] };
            if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, storageSession[k]]));
            return { ...storageSession };
          },
          async set(vals) { Object.assign(storageSession, vals); }
        }
      },
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        onInstalled: { addListener() {} },
        getURL(rel) { return `chrome-extension://test/${rel}`; },
        sendMessage(msg) {
          runtimeMessages.push(msg);
          return Promise.resolve({ ok: true });
        },
        lastError: null
      },
      tabs: {
        onCreated: { addListener() {}, removeListener() {} },
        onRemoved: { addListener() {} },
        onUpdated: { addListener() {}, removeListener() {} },
        async create(props) {
          const tab = { ...props, id: tabsById.size + 101, status: 'complete' };
          tabsById.set(tab.id, tab);
          return tab;
        },
        async get(tabId) { return tabsById.get(tabId) || null; },
        async query(q) {
          const all = Array.from(tabsById.values());
          return q && q.active ? all.filter((t) => t.active) : all;
        },
        async sendMessage(tabId, msg, sendOpts) {
          sentTabMessages.push({ tabId, msg, sendOpts: sendOpts || null });
          if (opts.onTabMessage) return await opts.onTabMessage(tabId, msg, sendOpts);
          return { ok: true };
        },
        async update(tabId, props) {
          tabUpdates.push({ tabId, props });
          const cur = tabsById.get(tabId) || { id: tabId };
          tabsById.set(tabId, { ...cur, ...props });
          return tabsById.get(tabId);
        },
        async captureVisibleTab() { return 'data:image/jpeg;base64,ZmFrZQ=='; }
      },
      scripting: {
        async executeScript(arg) {
          if (opts.onExecuteScript) return await opts.onExecuteScript(arg);
          return [{ frameId: 0, result: true }];
        }
      },
      sidePanel: { setPanelBehavior() { return Promise.resolve(); } }
    },
    fetch: fetchImpl || defaultFetch,
    AbortController,
    AbortSignal,
    URL,
    URLSearchParams,
    Promise,
    Uint8Array,
    btoa,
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
    console
  };

  vm.createContext(context);
  const src = `${fs.readFileSync(path.join(EXT_DIR, 'background.js'), 'utf8')}
;globalThis.__bg = {
  callAI,
  callNVIDIA,
  callGemini,
  resolveGeminiModel,
  getRelevantLessons,
  saveLearnedLesson,
  stripThinkingBlocks,
  runChatAgentTurn,
  resumePendingChatApproval,
  isRiskyFinalAction,
  isUserExplicitSubmitIntent,
  isSafeNavUrl,
  importExtensionData,
  exportExtensionData,
  buildCandidateFactProfile,
  listeners: __listeners,
  runtimeMessages: __runtimeMessages,
  tabUpdates: __tabUpdates
};`;
  vm.runInContext(src, context);
  return { bg: context.__bg, storageLocal };
}

test('callAI routes across NVIDIA NIM & Gemini with 429 cross-provider failover and 400 retry', async () => {
  const calls = [];
  const { bg } = loadBackground(async (url, init) => {
    const u = String(url);
    const body = JSON.parse(init.body);
    calls.push({ url: u, body });

    // Gemini returns 429 across models -> should failover to NVIDIA NIM
    if (u.includes('generativelanguage.googleapis.com')) {
      return {
        ok: false,
        status: 429,
        async json() { return { error: { message: 'Rate limit exceeded' } }; }
      };
    }

    // NVIDIA NIM rejects chat_template_kwargs on first attempt (400), succeeds on retry with <think> in reasoning_content
    if (u.includes('integrate.api.nvidia.com')) {
      if (body.chat_template_kwargs) {
        return {
          ok: false,
          status: 400,
          async text() { return JSON.stringify({ error: { message: 'unsupported chat_template_kwargs' } }); }
        };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            choices: [{
              message: {
                content: '',
                reasoning_content: '<think>planning</think>{"mode":"reply","message":"Hello from NVIDIA fallback!","actions":[]}'
              }
            }]
          };
        }
      };
    }
    throw new Error(`Unexpected URL: ${u}`);
  });

  const res = await bg.callAI({
    geminiApiKey: 'AIzaTestKey',
    nvidiaApiKey: 'nvapi-TestKey',
    providerMode: 'auto',
    task: 'chat',
    systemPrompt: 'Sys',
    userMessage: 'Hi',
    jsonMode: true
  });

  assert.equal(res.provider, 'nvidia');
  assert.equal(res.data.message, 'Hello from NVIDIA fallback!');
  assert.ok(calls.some((c) => c.url.includes('generativelanguage.googleapis.com')));
  assert.ok(calls.some((c) => c.url.includes('integrate.api.nvidia.com') && c.body.chat_template_kwargs));
  assert.ok(calls.some((c) => c.url.includes('integrate.api.nvidia.com') && !c.body.chat_template_kwargs));
});

test('runChatAgentTurn executes actions, pauses before risky Submit, and completes after approval', async () => {
  const performed = [];
  let llmStep = 0;

  const { bg, storageLocal } = loadBackground(
    async (url, init) => {
      const u = String(url);
      if (u.includes('127.0.0.1:8765')) {
        return { ok: false, status: 404, async json() { return null; } };
      }
      llmStep++;
      const payload = JSON.parse(init.body);
      const replyJson = llmStep === 1
        ? {
            thought: 'Fill name and submit form',
            mode: 'act',
            message: 'Filling your name and submitting.',
            actions: [
              { type: 'type', ref: 1, question: 'Full Name', value: 'Manthanraj Patil' },
              { type: 'click', ref: 2, text: 'Submit Registration' }
            ],
            rememberFacts: [
              { question: 'T-shirt size', answer: 'L' },
              { question: 'OTP verification code', answer: '123456' }
            ]
          }
        : {
            thought: 'Submitted',
            mode: 'done',
            message: 'All done! Your registration was submitted.',
            actions: []
          };

      return {
        ok: true,
        status: 200,
        async json() {
          if (u.includes('integrate.api.nvidia.com')) {
            return { choices: [{ message: { content: JSON.stringify(replyJson) } }] };
          }
          return { candidates: [{ content: { parts: [{ text: JSON.stringify(replyJson) }] } }] };
        }
      };
    },
    {
      storageLocal: {
        geminiApiKey: 'AIzaTestKey',
        nvidiaApiKey: 'nvapi-TestKey',
        aiProviderMode: 'gemini',
        confirmRiskyActions: true,
        userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com' },
        qaMemory: []
      },
      tabs: [{ id: 12, url: 'https://events.example.com/register', title: 'Hackathon Signup', active: true, status: 'complete', windowId: 1 }],
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://events.example.com/register',
            title: 'Hackathon Signup',
            pageType: 'application_form',
            elements: [
              { ref: 1, type: 'text', q: 'Full Name' },
              { ref: 2, type: 'submit', text: 'Submit Registration' }
            ],
            alerts: [],
            confirmationSignals: []
          };
        }
        if (msg.type === 'GET_PAGE_CONTENT') {
          return {
            url: 'https://events.example.com/register',
            title: 'Hackathon Signup',
            mainText: 'Register for Hackathon 2026',
            selectedText: '',
            headings: ['Hackathon Signup'],
            tables: [],
            links: []
          };
        }
        if (msg.type === 'PERFORM_ACTION') {
          performed.push(msg.action);
          return { success: true };
        }
      }
    }
  );

  // Turn 1: fills Full Name, saves T-shirt size (blocks OTP!), and PAUSES before Submit
  const turnRes = await bg.runChatAgentTurn({
    sessionId: 'sess-1',
    prompt: 'Fill this hackathon registration form using my details',
    tabId: 12,
    readTab: true,
    usePersonalData: true
  });

  assert.equal(performed.length, 1);
  assert.equal(performed[0].type, 'type');
  assert.equal(performed[0].value, 'Manthanraj Patil');
  assert.equal(turnRes.awaitingApproval, true);
  assert.match(turnRes.approvalSummary, /Submit Registration/i);

  // Sensitive OTP was NOT stored, harmless T-shirt size WAS stored
  assert.ok(storageLocal.qaMemory.some((x) => x.question === 'T-shirt size' && x.answer === 'L'));
  assert.ok(!storageLocal.qaMemory.some((x) => /otp/i.test(x.question)));

  // User approves -> executes Submit click and finishes cleanly
  const approvedRes = await bg.resumePendingChatApproval({ approve: true });
  assert.equal(performed.length, 2);
  assert.equal(performed[1].type, 'click');
  assert.equal(performed[1].text, 'Submit Registration');
  assert.match(approvedRes.message, /All done/i);
});

test('isSafeNavUrl blocks javascript/file schemes and allows https', () => {
  const { bg } = loadBackground();
  assert.equal(bg.isSafeNavUrl('https://example.com/path'), true);
  assert.equal(bg.isSafeNavUrl('http://127.0.0.1:8765/report'), true);
  assert.equal(bg.isSafeNavUrl('javascript:alert(1)'), false);
  assert.equal(bg.isSafeNavUrl('file:///C:/Users/asus/secret.txt'), false);
  assert.equal(bg.isSafeNavUrl('chrome://settings'), false);
});

test('importExtensionData merges LinkedIn Assistant export without overwriting user answers', async () => {
  const { bg, storageLocal } = loadBackground(null, {
    storageLocal: {
      userProfile: { firstName: 'Manthanraj', email: 'patilmanthanraje@gmail.com' },
      qaMemory: [{ id: 'existing-1', question: 'What is your current notice period?', answer: '15 days', source: 'user' }],
      globalCustomInstructions: 'Do not click final submit.'
    }
  });

  const res = await bg.importExtensionData({
    source: 'linkedin-agent-extension',
    userProfile: {
      firstName: 'OverwrittenShouldNotHappen',
      college: 'IIT (ISM) Dhanbad',
      degree: 'B.Tech',
      branch: 'Environmental Engineering'
    },
    qaMemory: [
      { id: 'dup', question: 'What is your current notice period?', answer: '30 days' },
      { id: 'li-1', question: 'Are you open to relocate?', answer: 'Yes' }
    ],
    liCustomInstructions: 'Open to Pune/Bengaluru',
    nvidiaApiKey: 'nvapi-imported-key'
  });

  assert.equal(res.ok, true);
  assert.equal(res.qaAdded, 1);
  assert.equal(storageLocal.userProfile.firstName, 'Manthanraj');
  assert.equal(storageLocal.userProfile.college, 'IIT (ISM) Dhanbad');
  assert.equal(storageLocal.qaMemory.find((q) => q.id === 'existing-1').answer, '15 days');
  assert.ok(storageLocal.qaMemory.some((q) => q.question === 'Are you open to relocate?' && q.answer === 'Yes'));
  assert.match(storageLocal.globalCustomInstructions, /Do not click final submit/);
  assert.match(storageLocal.globalCustomInstructions, /Open to Pune\/Bengaluru/);
  assert.equal(storageLocal.nvidiaApiKey, 'nvapi-imported-key');
});

test('content.js supports extractReadablePageContent, contenteditable typing, check, hover, and press_key', async () => {
  const eventsFired = [];
  const editableDiv = {
    tagName: 'DIV',
    isContentEditable: true,
    isConnected: true,
    innerText: '',
    textContent: '',
    dataset: {},
    getAttribute: (k) => (k === 'contenteditable' ? 'true' : (k === 'aria-label' ? 'Reply box' : null)),
    getBoundingClientRect: () => ({ width: 300, height: 80 }),
    focus() {},
    scrollIntoView() {},
    dispatchEvent(evt) { eventsFired.push(evt.type); },
    closest: () => null
  };
  const checkbox = {
    tagName: 'INPUT',
    type: 'checkbox',
    checked: false,
    isConnected: true,
    dataset: {},
    getAttribute: () => null,
    getBoundingClientRect: () => ({ width: 16, height: 16 }),
    focus() {},
    scrollIntoView() {},
    click() { this.checked = !this.checked; },
    dispatchEvent(evt) { eventsFired.push(evt.type); },
    closest: () => null
  };
  const docStub = {
    title: 'Sample Workspace Page',
    body: {
      innerText: 'Main heading\nImportant table info\nSome body content here.',
      cloneNode: () => ({
        innerText: 'Main heading\nImportant table info\nSome body content here.',
        querySelectorAll: () => []
      })
    },
    activeElement: editableDiv,
    execCommand: (_cmd, _ui, txt) => { editableDiv.innerText = txt; return true; },
    createRange: () => ({ selectNodeContents() {} }),
    addEventListener() {},
    querySelector: (sel) => {
      if (sel === 'main, article, [role="main"]') return null;
      if (sel === '#reply') return editableDiv;
      if (sel === '#agree') return checkbox;
      return null;
    },
    querySelectorAll: (sel) => {
      if (sel === '#reply' || sel.includes('contenteditable')) return [editableDiv];
      if (sel === '#agree') return [checkbox];
      return [];
    }
  };

  const ctx = vm.createContext({
    Event,
    InputEvent: class InputEvent extends Event { constructor(t, o) { super(t, o); } },
    KeyboardEvent: class KeyboardEvent extends Event { constructor(t, o) { super(t, o); this.key = o?.key; } },
    MouseEvent: class MouseEvent extends Event { constructor(t, o) { super(t, o); } },
    PointerEvent: class PointerEvent extends Event { constructor(t, o) { super(t, o); } },
    URLSearchParams,
    MutationObserver: class { observe() {} },
    location: { href: 'https://app.example.com/inbox', hostname: 'app.example.com', pathname: '/inbox', search: '' },
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    getSelection: () => ({ toString: () => 'highlighted phrase', removeAllRanges() {}, addRange() {} }),
    addEventListener() {},
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout() {},
    chrome: { runtime: { id: 'test', onMessage: { addListener() {} }, sendMessage(_m, cb) { if (cb) cb({}); } } },
    document: docStub
  });
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);

  const pageContent = ctx.__TEST_API__.extractReadablePageContent({ maxChars: 5000 });
  assert.equal(pageContent.title, 'Sample Workspace Page');
  assert.equal(pageContent.selectedText, 'highlighted phrase');
  assert.match(pageContent.mainText, /Important table info/);

  const typeRes = await ctx.__TEST_API__.performAction({ type: 'type', selector: '#reply', value: 'Thanks for sharing!', pressEnter: true });
  assert.equal(typeRes.success, true);
  assert.equal(editableDiv.innerText, 'Thanks for sharing!');
  assert.ok(eventsFired.includes('keydown'));

  // Idempotent check: checked=true sets false->true once; calling again with checked=true keeps it true!
  const chk1 = await ctx.__TEST_API__.performAction({ type: 'check', selector: '#agree', checked: true });
  assert.equal(chk1.success, true);
  assert.equal(chk1.checked, true);
  const chk2 = await ctx.__TEST_API__.performAction({ type: 'check', selector: '#agree', checked: true });
  assert.equal(chk2.checked, true);
});

test('ai-agent-extension sidepanel HTML contains every referenced element ID', () => {
  const html = fs.readFileSync(path.join(EXT_DIR, 'sidepanel.html'), 'utf8');
  const js = fs.readFileSync(path.join(EXT_DIR, 'sidepanel.js'), 'utf8');
  const ids = [...js.matchAll(/document\.getElementById\("([^"]+)"\)/g)].map((m) => m[1]);
  assert.ok(ids.length > 30);
  for (const id of ids) {
    assert.ok(html.includes(`id="${id}"`), `Missing DOM element id="${id}" in ai-agent-extension/sidepanel.html`);
  }
});

test('callAI forwards retired gemini-2.0-flash to gemini-3.8-flash, runs /v1beta/models discovery on unavailable error, retries thinkingConfig 400, and enables NVIDIA high-effort thinking', async () => {
  const seenUrls = [];
  const seenBodies = [];
  const { bg } = loadBackground(async (url, init) => {
    seenUrls.push(String(url));
    const body = init?.body ? JSON.parse(init.body) : null;
    if (body) seenBodies.push(body);

    if (String(url).includes('/v1beta/models?key=')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            models: [
              { name: 'models/gemini-3.9-flash', supportedGenerationMethods: ['generateContent'] },
              { name: 'models/gemini-3.8-flash', supportedGenerationMethods: ['generateContent'] }
            ]
          };
        },
        async text() { return ''; }
      };
    }

    if (String(url).includes('models/gemini-3.8-flash:generateContent')) {
      return {
        ok: false,
        status: 400,
        async json() { return { error: { message: 'This model models/gemini-3.8-flash is no longer available.' } }; },
        async text() { return 'This model models/gemini-3.8-flash is no longer available.'; }
      };
    }

    if (String(url).includes('models/gemini-3.9-flash:generateContent')) {
      if (body?.generationConfig?.thinkingConfig) {
        return {
          ok: false,
          status: 400,
          async json() { return { error: { message: 'thinkingConfig is not supported for this model' } }; },
          async text() { return 'thinkingConfig is not supported for this model'; }
        };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return { candidates: [{ content: { parts: [{ text: 'Discovered live Gemini response' }] } }] };
        },
        async text() { return ''; }
      };
    }

    if (String(url).includes('integrate.api.nvidia.com')) {
      return {
        ok: true,
        status: 200,
        async json() {
          return { choices: [{ message: { content: 'High effort NVIDIA answer' } }] };
        },
        async text() { return ''; }
      };
    }

    return { ok: false, status: 404, async json() { return { error: { message: 'not found' } }; }, async text() { return 'not found'; } };
  });

  assert.equal(bg.resolveGeminiModel('models/gemini-2.0-flash'), 'gemini-3.8-flash');

  const gemRes = await bg.callAI({
    providerMode: 'gemini',
    geminiApiKey: 'AIza-gem',
    geminiModel: 'gemini-2.0-flash',
    effort: 'high',
    userMessage: 'Analyze page',
    jsonMode: false
  });
  assert.equal(gemRes.provider, 'gemini');
  assert.equal(gemRes.model, 'gemini-3.9-flash');
  assert.equal(gemRes.rawText, 'Discovered live Gemini response');
  assert.ok(seenUrls.some((u) => u.includes('/v1beta/models?key=AIza-gem')));
  const reqs39 = seenBodies.filter((b) => String(b?.contents?.[0]?.parts?.[0]?.text || '').includes('Analyze page'));
  assert.ok(reqs39.some((b) => b.generationConfig?.thinkingConfig?.thinkingLevel === 'HIGH'));
  assert.ok(reqs39.some((b) => b.generationConfig && !b.generationConfig.thinkingConfig));

  const nvRes = await bg.callAI({
    providerMode: 'nvidia',
    nvidiaApiKey: 'nvapi-k',
    effort: 'high',
    userMessage: 'Pick best matching job',
    jsonMode: false
  });
  assert.equal(nvRes.provider, 'nvidia');
  assert.equal(nvRes.rawText, 'High effort NVIDIA answer');
  const nvBody = seenBodies.find((b) => b.messages && b.chat_template_kwargs);
  assert.ok(nvBody);
  assert.equal(nvBody.chat_template_kwargs.enable_thinking, true);
  assert.ok(nvBody.max_tokens >= 8192);
});

test('runChatAgentTurn runs REVIEW_PAGE_STATE audit after premature done and auto-fixes missingRequired fields', async () => {
  let aiCalls = 0;
  let noticeFilled = false;

  const { bg, storageLocal } = loadBackground(async () => {
    aiCalls++;
    const payload = aiCalls === 1
      ? {
          status: 'done',
          message: 'Filled the page!'
        }
      : aiCalls === 2
        ? {
            status: 'continue',
            thought: 'Review caught missing Notice Period field, fixing it now',
            actions: [{ type: 'type', selector: '#notice', value: '15 days' }]
          }
        : {
            status: 'done',
            learnedLesson: 'Always double check required Notice Period input',
            message: 'Fixed missing Notice Period and verified all fields.'
          };
    return {
      ok: true,
      status: 200,
      async json() {
        return { choices: [{ message: { content: JSON.stringify(payload) } }] };
      },
      async text() { return ''; }
    };
  }, {
    onTabMessage: async (_tabId, msg) => {
      if (msg.type === 'GET_PAGE_STATE') {
        return {
          url: 'https://forms.example.com/apply',
          title: 'Quick Application',
          headings: ['Apply'],
          elements: [
            { ref: 'e1', tag: 'input', type: 'text', label: 'Notice Period', selector: '#notice', required: true, value: noticeFilled ? '15 days' : '' }
          ],
          alerts: [],
          confirmationSignals: [],
          crossOriginIframes: []
        };
      }
      if (msg.type === 'GET_PAGE_CONTENT') {
        return { title: 'Quick Application', mainText: 'Enter your notice period.', headings: ['Apply'], visibleResults: [] };
      }
      if (msg.type === 'PERFORM_ACTION') {
        if (msg.action?.selector === '#notice' && msg.action?.value === '15 days') {
          noticeFilled = true;
          return { success: true, verified: true, actualValue: '15 days' };
        }
        return { success: true };
      }
      if (msg.type === 'REVIEW_PAGE_STATE') {
        if (!noticeFilled) {
          return {
            ok: true,
            filledFields: [],
            missingRequired: [{ selector: '#notice', question: 'Notice Period', type: 'text' }],
            invalidFields: [],
            alerts: []
          };
        }
        return {
          ok: true,
          filledFields: [{ question: 'Notice Period', value: '15 days', type: 'text' }],
          missingRequired: [],
          invalidFields: [],
          alerts: []
        };
      }
      return { ok: true };
    }
  });

  await bg.runChatAgentTurn({
    sessionId: 'review-fix-chat',
    prompt: 'Fill out all required fields',
    tabId: 101,
    config: { providerMode: 'nvidia', nvidiaApiKey: 'nvapi-k', effort: 'high' }
  });

  const completeEvt = bg.runtimeMessages.find((m) => m.type === 'CHAT_TURN_COMPLETE');
  assert.ok(completeEvt);
  assert.equal(noticeFilled, true);
  assert.match(completeEvt.message, /Verified|Fixed|Notice Period/i);
  assert.ok(aiCalls >= 2);
  assert.ok(Array.isArray(storageLocal.learnedLessons) && storageLocal.learnedLessons.some((l) => /Notice Period/i.test(l.rule)));
});

test('Auto-learning records user corrections & chat feedback while blocking sensitive data', async () => {
  const { bg, storageLocal } = loadBackground();
  const listener = bg.listeners[0];
  const invokeMsg = (msg) => new Promise((resolve) => listener(msg, { tab: { id: 101 } }, resolve));

  await invokeMsg({
    type: 'AUTO_SAVE_QA',
    pairs: [
      { question: 'Primary Stack', answer: 'Python & SQL', agentValue: 'PHP', hostname: 'jobs.example.com' },
      { question: 'PAN Card Number', answer: 'ABCDE1234F', agentValue: '', hostname: 'jobs.example.com' }
    ]
  });

  const fbRes = await invokeMsg({
    type: 'SUBMIT_CHAT_FEEDBACK',
    payload: {
      rating: 'down',
      note: 'Select 0-1 yrs Data Analyst roles instead of Senior Lead roles',
      url: 'https://jobs.example.com/search',
      provider: 'gemini',
      model: 'gemini-3.8-flash'
    }
  });

  assert.equal(fbRes.ok, true);
  assert.ok(storageLocal.qaMemory.some((q) => q.question === 'Primary Stack' && q.answer === 'Python & SQL'));
  assert.ok(!storageLocal.qaMemory.some((q) => /PAN/i.test(q.question)));

  const relevant = await bg.getRelevantLessons('https://jobs.example.com/list');
  assert.ok(relevant.some((l) => /Python & SQL/i.test(l.rule)));
  assert.ok(relevant.some((l) => /Data Analyst/i.test(l.rule)));
  assert.ok(!relevant.some((l) => /ABCDE1234F/i.test(l.rule)));
});

test('runChatAgentTurn obeys explicit user overrides, uses NVIDIA deep model on high effort, normalizes multi-turn roles, and refreshes SPA content on step 2', async () => {
  let stepCount = 0;
  let contentFetches = 0;
  let typedNotice = '';
  const seenRequests = [];

  const { bg } = loadBackground(async (_url, init) => {
    const body = JSON.parse(init.body);
    seenRequests.push(body);
    stepCount++;
    const content = stepCount === 1
      ? '{"thought":"Type user explicit 30 days","mode":"act","actions":[{"type":"type","ref":1,"question":"Notice Period","value":"30 days"}]}'
      : '{\n  "thought": "Verify SPA result",\n  "mode": "done",\n  "message": "Line 1\nLine 2 updated to 30 days!"\n}';
    return {
      ok: true,
      status: 200,
      async json() {
        return { choices: [{ message: { content } }] };
      },
      async text() { return ''; }
    };
  }, {
    tabs: [{ id: 101, url: 'https://spa.example.com/form', title: 'SPA Form', active: true, status: 'complete', windowId: 1 }],
    onTabMessage: async (_tabId, msg) => {
      if (msg.type === 'GET_PAGE_STATE') {
        return {
          url: 'https://spa.example.com/form',
          title: 'SPA Form',
          headings: ['Form'],
          elements: [
            { ref: 1, tag: 'input', type: 'text', q: 'Notice Period', required: true, val: typedNotice },
            { ref: 2, tag: 'input', type: 'text', q: 'Full Name', required: false, val: '' },
            { ref: 3, tag: 'button', type: 'button', text: 'Next' }
          ],
          alerts: [],
          confirmationSignals: [],
          crossOriginIframes: []
        };
      }
      if (msg.type === 'GET_PAGE_CONTENT') {
        contentFetches++;
        return { title: 'SPA Form', mainText: `SPA render pass ${contentFetches}`, headings: ['Form'], visibleResults: [] };
      }
      if (msg.type === 'PERFORM_ACTION') {
        if (msg.action?.type === 'type') {
          typedNotice = msg.action.value;
          return { success: true, verified: true, actualValue: typedNotice };
        }
        return { success: true };
      }
      if (msg.type === 'REVIEW_PAGE_STATE') {
        return {
          ok: true,
          filledFields: [{ question: 'Notice Period', value: typedNotice, type: 'text' }],
          missingRequired: [],
          invalidFields: [],
          alerts: []
        };
      }
      return { ok: true };
    }
  });

  await bg.runChatAgentTurn({
    sessionId: 'explicit-override-spa',
    prompt: 'Fill Notice Period as 30 days only',
    history: [
      { role: 'assistant', text: 'Stray leading assistant turn' },
      { role: 'user', text: 'First question' },
      { role: 'user', text: 'Second consecutive user message' }
    ],
    tabId: 101,
    config: { providerMode: 'nvidia', nvidiaApiKey: 'nvapi-k', effort: 'high' }
  });

  // Explicit 30 days must NOT be overwritten to 15 days
  assert.equal(typedNotice, '30 days');
  // High-effort chat uses deep model (Ultra 550B) even when form elements exist
  assert.equal(seenRequests[0].model, 'nvidia/nemotron-3-ultra-550b-a55b');
  // Messages normalized: system, user (merged), user (turnText) -> wait: adjacent user merged cleanly!
  const nonSysRoles = seenRequests[0].messages.filter((m) => m.role !== 'system').map((m) => m.role);
  assert.equal(nonSysRoles[0], 'user');
  for (let i = 1; i < nonSysRoles.length; i++) {
    assert.notEqual(nonSysRoles[i], nonSysRoles[i - 1]);
  }
  // SPA content refreshed on BOTH step 1 and step 2 even with identical URL
  assert.equal(contentFetches, 2);
  // Raw unescaped newline inside JSON message recovered cleanly
  const doneEvt = bg.runtimeMessages.find((m) => m.type === 'CHAT_TURN_COMPLETE');
  assert.ok(doneEvt);
  assert.match(doneEvt.message, /Line 1[\s\S]*30 days!/);
});

test('chat mode upload_resume sends jobId, tabUrl, company, role & JD skills, scopes single-action approval, and cleans up dialog state', async () => {
  const resumeQueries = [];
  const uploadedPayloads = [];
  const scriptCalls = [];
  const expectedB64 = Buffer.from('%PDF-1.4\nCitiTailored').toString('base64');
  let aiStep = 0;

  const { bg } = loadBackground(
    async (url) => {
      const u = new URL(String(url));
      if (u.pathname === '/api/resume') {
        resumeQueries.push(Object.fromEntries(u.searchParams.entries()));
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              filename: 'Manthanraj_Patil_Citi_Data-Analyst_Resume.pdf',
              mimeType: 'application/pdf',
              base64: expectedB64,
              kind: 'tailored',
              match_reason: 'Matched company+role in Jobhunt (Citi: Data Analyst)'
            };
          }
        };
      }
      if (u.pathname === '/api/linkedin/settings') {
        return { ok: false, status: 404, async json() { return null; } };
      }
      aiStep++;
      const payload = aiStep === 1
        ? {
            thought: 'Upload Citi resume and submit, then click a second submit',
            mode: 'act',
            message: 'Attaching resume and submitting.',
            actions: [
              { type: 'upload_resume', ref: 1, question: 'Resume' },
              { type: 'click', ref: 2, text: 'Submit Application' },
              { type: 'click', ref: 3, text: 'Confirm Application' }
            ]
          }
        : {
            thought: 'All confirmed',
            mode: 'done',
            message: 'Submitted!',
            actions: []
          };
      return {
        ok: true,
        status: 200,
        async json() {
          return { choices: [{ message: { content: JSON.stringify(payload) } }] };
        }
      };
    },
    {
      storageLocal: {
        nvidiaApiKey: 'nvapi-test',
        confirmRiskyActions: true,
        userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com' }
      },
      tabs: [{
        id: 202,
        url: 'https://citi.wd5.myworkdayjobs.com/en-US/2/job/Pune/Data-Analyst_R1/apply/autofillWithResume',
        title: 'Apply - Citi',
        active: true,
        status: 'complete',
        windowId: 1
      }],
      onExecuteScript: async (arg) => {
        scriptCalls.push(arg);
        return [{ frameId: 0, result: true }];
      },
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://boards.greenhouse.io/embed/job_app?for=citi',
            title: 'Application Form',
            pageType: 'application_form',
            elements: [
              { ref: 1, type: 'file', q: 'Resume/CV', resumeInput: true },
              { ref: 2, type: 'submit', text: 'Submit Application' },
              { ref: 3, type: 'submit', text: 'Confirm Application' }
            ],
            alerts: [],
            confirmationSignals: [],
            crossOriginIframes: []
          };
        }
        if (msg.type === 'GET_PAGE_CONTENT') {
          return { title: 'Apply - Citi', mainText: 'Data Analyst SQL Python Power BI role at Citi.', headings: [], visibleResults: [] };
        }
        if (msg.type === 'GET_JOB_DETAILS') {
          return { company: 'Citi', title: 'Data Analyst', description: 'Looking for SQL, Python, Power BI skills.' };
        }
        if (msg.type === 'PERFORM_ACTION') {
          if (msg.action.type === 'upload_resume') uploadedPayloads.push(msg.action.resume);
          return { success: true };
        }
        return { ok: true };
      }
    }
  );

  // 1. Read-only READ_ACTIVE_TAB_DATA must NOT turn on dialog auto-acceptance
  await new Promise((resolve) => bg.listeners[0]({ type: 'READ_ACTIVE_TAB_DATA', payload: { tabId: 202 } }, {}, resolve));
  assert.equal(scriptCalls.some((c) => c.files?.includes('auto_dialogs.js')), false);

  // 2. Chat turn attaches Citi's tailored PDF and pauses on first Submit
  const turn1 = await bg.runChatAgentTurn({
    sessionId: 'chat-resume-1',
    prompt: 'Fill and upload my resume',
    tabId: 202,
    config: { providerMode: 'nvidia', nvidiaApiKey: 'nvapi-test' }
  });
  assert.equal(resumeQueries.length, 1);
  assert.equal(resumeQueries[0].company, 'Citi');
  assert.equal(resumeQueries[0].role, 'Data Analyst');
  assert.match(resumeQueries[0].skills, /SQL, Python, Power BI/);
  assert.match(resumeQueries[0].tab_url, /myworkdayjobs\.com/);
  assert.equal(uploadedPayloads[0]?.filename, 'Manthanraj_Patil_Citi_Data-Analyst_Resume.pdf');
  assert.equal(turn1.awaitingApproval, true);
  assert.match(turn1.approvalSummary, /Submit Application/i);

  // Dialog handler must be disabled in finally when turn returns awaitingApproval
  const dialogToggles = scriptCalls.filter((c) => c.world === 'MAIN' && Array.isArray(c.args)).map((c) => c.args[0]);
  assert.equal(dialogToggles[dialogToggles.length - 1], false);

  // 3. Approving Submit Application only authorizes that single action, and re-gates Confirm Application!
  const turn2 = await bg.resumePendingChatApproval({ approve: true });
  assert.equal(turn2.awaitingApproval, true);
  assert.match(turn2.approvalSummary, /Confirm Application/i);
  const dialogToggles2 = scriptCalls.filter((c) => c.world === 'MAIN' && Array.isArray(c.args)).map((c) => c.args[0]);
  assert.equal(dialogToggles2[dialogToggles2.length - 1], false);
});

test('showStatusBanner renders text safely without injecting HTML elements', async () => {
  const created = [];
  const listeners = [];
  const banner = {
    style: {},
    children: [],
    replaceChildren(...nodes) { this.children = nodes; }
  };
  const ctx = vm.createContext({
    Event,
    MutationObserver: class { observe() {} },
    addEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
    chrome: { runtime: { id: 'test', onMessage: { addListener: (fn) => listeners.push(fn) }, sendMessage(_m, cb) { if (cb) cb({}); } } },
    document: {
      body: { appendChild() {} },
      addEventListener() {},
      querySelector: () => null,
      querySelectorAll: () => [],
      createTextNode: (t) => ({ nodeType: 3, textContent: t }),
      createElement: (tag) => {
        if (created.length === 0) {
          created.push(banner);
          return banner;
        }
        const span = { tagName: tag.toUpperCase(), textContent: '' };
        created.push(span);
        return span;
      }
    }
  });
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);
  const imgXss = '<img src=x onerror=alert(1)>';
  await new Promise((resolve) => listeners[0]({
    type: 'PERFORM_ACTION',
    action: { type: 'type', question: imgXss, ref: 999, value: 'ok' }
  }, {}, resolve));
  assert.equal(banner.innerHTML, undefined);
  assert.ok(banner.children.some((n) => String(n.textContent || '').includes(imgXss)));
});
