const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const EXT_DIR = path.join(__dirname, '..', 'ai-agent-extension');

function loadAiAgentBackground(fetchImpl, opts = {}) {
  const storageLocal = { ...(opts.storageLocal || {}) };
  const storageSession = { ...(opts.storageSession || {}) };
  const listeners = [];
  const runtimeMessages = [];
  const sentTabMessages = [];
  const executedScripts = [];
  const tabUpdates = [];
  const tabsById = new Map((opts.tabs || [{ id: 101, url: 'https://boards.greenhouse.io/acme/jobs/1', active: true, status: 'complete', windowId: 1 }]).map((t) => [t.id, t]));

  const context = {
    __listeners: listeners,
    __runtimeMessages: runtimeMessages,
    __sentTabMessages: sentTabMessages,
    __executedScripts: executedScripts,
    __tabUpdates: tabUpdates,
    chrome: {
      storage: {
        local: {
          async get(keys) {
            if (typeof keys === 'string') return { [keys]: storageLocal[keys] };
            if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, storageLocal[k]]));
            return { ...storageLocal };
          },
          async set(vals) { Object.assign(storageLocal, vals); },
        },
        session: {
          async get(keys) {
            if (typeof keys === 'string') return { [keys]: storageSession[keys] };
            if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, storageSession[k]]));
            return { ...storageSession };
          },
          async set(vals) { Object.assign(storageSession, vals); },
        },
      },
      runtime: {
        onMessage: { addListener(fn) { listeners.push(fn); } },
        onInstalled: { addListener() {} },
        sendMessage(msg) {
          runtimeMessages.push(msg);
          return Promise.resolve({ ok: true });
        },
        lastError: null,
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
        async remove(id) { opts.onTabRemoved?.(id); tabsById.delete(id); },
        async get(tabId) {
          return tabsById.get(tabId) || null;
        },
        async query(q) {
          const all = Array.from(tabsById.values());
          if (q && q.active) return all.filter((t) => t.active);
          return all;
        },
        async sendMessage(tabId, msg, sendOpts) {
          sentTabMessages.push({ tabId, msg, sendOpts: sendOpts || null });
          if (opts.onTabMessage) {
            return await opts.onTabMessage(tabId, msg, sendOpts);
          }
          return { ok: true };
        },
        async update(tabId, props) {
          tabUpdates.push({ tabId, props });
          const cur = tabsById.get(tabId) || { id: tabId };
          tabsById.set(tabId, { ...cur, ...props });
          return tabsById.get(tabId);
        },
        async captureVisibleTab() {
          return opts.screenshotUrl || 'data:image/jpeg;base64,ZmFrZQ==';
        },
      },
      scripting: {
        async executeScript(arg) {
          executedScripts.push(arg);
          if (opts.onExecuteScript) return await opts.onExecuteScript(arg);
          return [{ frameId: 0, result: true }];
        },
      },
      sidePanel: { setPanelBehavior() { return Promise.resolve(); } },
    },
    fetch: fetchImpl,
    AbortController,
    crypto: require('node:crypto').webcrypto,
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
  const src = `${fs.readFileSync(path.join(EXT_DIR, 'background.js'), 'utf8')}
;globalThis.__bg = {
  callNVIDIA,
  callLLM,
  parseNvidiaJsonResponse,
  stripThinkingBlocks,
  sanitizeApiKey,
  buildLeanProfile,
  numericAnswerSupported,
  isGoogleFormUrl,
  runJobAgentLoop,
  runDirectFeed,
  stopActiveExecution,
  setTrackedAppTab,
  getTrackedAppTab,
  listeners: __listeners,
  runtimeMessages: __runtimeMessages,
  sentTabMessages: __sentTabMessages,
  executedScripts: __executedScripts,
  tabUpdates: __tabUpdates,
  isRunning: () => isAgentRunning,
};`;
  vm.runInContext(src, context);
  return { bg: context.__bg, storageLocal, storageSession };
}

test('capture preserves zero and decimals, serializes edits, and requires review after a correction', async () => {
  const { bg, storageLocal } = loadAiAgentBackground();
  const send = msg => new Promise(resolve => bg.listeners[0](structuredClone(msg), {}, resolve));
  const record = (question, answer) => send({type: 'RECORD_QA', question, answer});
  await Promise.all([record('Notice period in days', '0'), record('Years using SQL?', '1.50')]);
  assert.deepEqual(Array.from(storageLocal.qaMemory, r => [r.answer, r.approved]), [['1.50', false], ['0', false]]);
  const before = {...storageLocal.qaMemory[0]};
  const after = {...before, approved: true, source: 'reviewed'};
  assert.equal((await send({type: 'EDIT_QA_MEMORY', payload: {edits: [{before, after}]}})).ok, true);
  await record('Years using SQL?', '0.5');
  await record('Years using SQL?', '0.5');
  assert.equal(storageLocal.qaMemory.length, 3);
  assert.equal(storageLocal.qaMemory.some(r => r.approved), false);
  assert.equal((await send({type: 'EDIT_QA_MEMORY', payload: {edits: [{before: after, after: null}]}})).ok, false);
});

test('numeric decision uses the same question and units, not another number in the profile', () => {
  const { bg } = loadAiAgentBackground();
  const check = (q, value, instructions = '') => bg.numericAnswerSupported({type: 'number', q}, {type: 'type', value},
    [{question: 'Years using SQL?', answer: '0.5'}], {noticePeriod: '15 days'}, instructions);
  assert.equal(check('Years using SQL?', '0.5'), true);
  assert.equal(check('Years using SQL?', '5'), false);
  assert.equal(check('Years using Python?', '0.5'), false);
  assert.equal(check('Notice period in months', '15'), false);
  assert.equal(check('Notice period in days', '15'), true);
  assert.equal(check('Notice period in days', '0', 'Notice period in days: 0'), true);
});

test('only committed user changes are recorded; select saves the visible label and refuses partial numbers', async () => {
  const listeners = [], events = {}, messages = [];
  const field = {tagName: 'SELECT', type: 'select-one', value: 'internal-42', selectedIndex: 0, isConnected: true,
    options: [{value: 'internal-42', textContent: '10'}], getBoundingClientRect: () => ({width: 40, height: 20}),
    getAttribute: name => name === 'aria-label' ? 'Experience' : null, closest() {}, scrollIntoView() {}, dispatchEvent() {}};
  const ctx = vm.createContext({Event, MutationObserver: class {}, getComputedStyle: () => ({}), addEventListener() {},
    chrome: {runtime: {id: 'test', onMessage: {addListener: fn => listeners.push(fn)}, sendMessage: async msg => {messages.push(msg); return {ok: true};}}},
    document: {addEventListener: (type, fn) => (events[type] ||= []).push(fn), querySelector: () => field}});
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);
  const select = value => new Promise(resolve => listeners[0]({type: 'PERFORM_ACTION', action: {type: 'select', ref: '#select', value}}, {}, resolve));
  assert.equal((await select('1')).success, false);
  assert.equal((await select('10')).success, true);
  const change = isTrusted => events.change.forEach(fn => fn({target: field, isTrusted}));
  change(false);
  assert.equal(messages.length, 0);
  change(true);
  assert.deepEqual(messages.map(m => [m.question, m.answer]), [['Experience', '10']]);
  Object.assign(field, {tagName: 'INPUT', type: 'number', value: '0', getAttribute: key => key === 'aria-label' ? 'Notice period in days' : null});
  change(true);
  assert.equal(messages[1].answer, '0');
});

test('content listener replies on type, cancellation and rejection, including after reinjection', async () => {
  const listeners = [];
  const field = { isConnected: true, tagName: 'INPUT', getAttribute() {}, scrollIntoView() {}, focus() {}, dispatchEvent() {} };
  const ctx = vm.createContext({ HTMLInputElement: class {}, Event, MutationObserver: class {},
    chrome: { runtime: { id: 'test', onMessage: { addListener: fn => listeners.push(fn) } } },
    addEventListener() {}, document: { addEventListener() {}, querySelector: () => field } });
  const src = fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8');
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(src, ctx);
  vm.runInContext(src, ctx);
  assert.equal(listeners.length, 1);
  const type = () => new Promise(resolve => listeners[0]({ type: 'PERFORM_ACTION', action: { type: 'type', ref: '#name', value: 'Example' } }, {}, resolve));
  assert.equal((await type()).success, true);
  assert.equal(field.value, 'Example');
  ctx.__AUTOPILOT_CONTENT__.state.actionsCancelled = true;
  assert.match((await type()).error, /cancelled/);
  ctx.__AUTOPILOT_CONTENT__.state.actionsCancelled = false;
  Object.defineProperty(field, 'isConnected', { get() { throw Error('document replaced'); } });
  assert.match((await type()).error, /document replaced/);
});

test('direct feed delivers each job PDF only to its resume field and skips a bridge fallback', async () => {
  const jobs = ['missing', 'two', 'one'].map(id => ({job_id: id, tailored_resume: `C:\\tailored\\${id}.pdf`, job_url: `https://example.test/jobs/${id}`}));
  const bytes = id => Buffer.from(`%PDF-1.7\n${id}`).toString('base64');
  const uploads = [];
  const selected = new Map();
  const submitted = new Set(), closed = [];
  const { bg } = loadAiAgentBackground(async (url, init) => {
    const u = new URL(url);
    if (u.pathname === '/api/feed') return {ok: true, json: async () => ({jobs})};
    if (u.pathname === '/api/resume') {
      const id = u.searchParams.get('job_id');
      return {ok: true, json: async () => ({filename: id === 'missing' ? 'base.pdf' : `${id}.pdf`, base64: bytes(id), mimeType: 'application/pdf', kind: id === 'missing' ? 'base' : 'tailored', match_reason: 'Matched job_id (test)'})};
    }
    if (u.pathname === '/api/record_outcome') {
      const item = JSON.parse(init.body);
      assert.equal(item.url, `https://example.test/jobs/${item.job_id}`);
      assert.equal(item.result, item.job_id === 'one' ? 'applied' : 'needs_you');
      return {ok:true, json:async () => ({recorded:true, job_id:item.job_id, result:item.result})};
    }
    for (const job of jobs) assert.ok(!init.body.includes(bytes(job.job_id)));
    return {ok: true, json: async () => ({choices: [{message: {content: '{"actions":[{"type":"click","ref":3}]}'}}]})};
  }, {onTabRemoved: id => closed.push(id), storageLocal: {nvidiaApiKey: 'test', stepDelay: 1}, onTabMessage: async (id, msg) => {
    if (msg.type === 'GET_PAGE_STATE') return {manualChallenge: selected.get(id) === 'two.pdf', confirmationSignals: submitted.has(id) ? ['Your application was received.'] : [], elements: [{ref: 1, type: 'file', q: 'Cover letter'}, {ref: 2, type: 'file', resumeInput: true, attachedResume: selected.get(id)}, {ref: 3, type: 'submit', text: 'Submit application'}]};
    if (msg.type === 'PERFORM_ACTION') {
      if (msg.action.type === 'click') { submitted.add(id); return {success: true}; }
      uploads.push([msg.action.ref, msg.action.resume.filename, msg.action.resume.base64]);
      selected.set(id, msg.action.resume.filename);
      return {success: true};
    }
  }});
  const outcome = await bg.runDirectFeed({limit: 3, directOnly: true, allowSubmit: true, resumeFilename: 'stale.pdf'});
  assert.equal(outcome.applied, 1);
  assert.equal(outcome.success, true);
  assert.ok(bg.runtimeMessages.some(m => /continuing the feed.*CAPTCHA/.test(m.text)));
  assert.deepEqual(closed, [...submitted]);
  assert.deepEqual(uploads, [[2, 'two.pdf', bytes('two')], [2, 'one.pdf', bytes('one')]]);
  assert.ok(bg.runtimeMessages.some(m => m.text?.includes('Bridge did not return the tailored PDF')));
});

test('resume action sets the exact PDF bytes, rejects empty PDFs and leaves cover letters untouched', async () => {
  const listeners = [], events = [];
  const field = { tagName: 'INPUT', type: 'file', name: 'resume', isConnected: true, getAttribute() {}, closest() {}, dispatchEvent(e) { events.push(e.type); } };
  const ctx = vm.createContext({ atob, File: require('node:buffer').File, Event, HTMLInputElement: class {}, MutationObserver: class {},
    DataTransfer: class { files = []; items = { add: file => this.files.push(file) }; },
    chrome: { runtime: { id: 'test', onMessage: { addListener: fn => listeners.push(fn) } } },
    addEventListener() {}, document: { addEventListener() {}, querySelector: () => field } });
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);
  const upload = bytes => new Promise(resolve => listeners[0]({ type: 'PERFORM_ACTION', action: { type: 'upload_resume', ref: '#field', resume: {filename: 'job.pdf', base64: Buffer.from(bytes).toString('base64')} } }, {}, resolve));
  assert.equal((await upload('')).success, false);
  assert.equal((await upload('%PDF-1.7\nexample')).success, true);
  assert.equal(field.files[0].name, 'job.pdf');
  assert.equal(await field.files[0].text(), '%PDF-1.7\nexample');
  field.name = 'cover_letter';
  assert.equal((await upload('%PDF-1.7\nexample')).success, false);
  assert.deepEqual(events, ['input', 'change']);
});

test('feed acknowledges before completion, rejects duplicate starts, and exposes reconnect status', async () => {
  let finish;
  const { bg } = loadAiAgentBackground(() => new Promise(resolve => { finish = resolve; }));
  const request = type => new Promise(resolve => bg.listeners[0]({type, payload: {}}, {}, resolve));
  assert.equal((await request('RUN_DIRECT_FEED')).accepted, true);
  assert.match((await request('START_AUTO_APPLY')).error, /already active/);
  assert.equal((await request('GET_AGENT_STATUS')).status, 'feed_running');
  finish({ ok: true, json: async () => ({jobs: []}) });
  await new Promise(resolve => setImmediate(resolve));
  assert.match((await request('GET_AGENT_STATUS')).message, /0 applied/);
  const restarted = loadAiAgentBackground(null, { storageSession: { autopilotJob: {status: 'running'} } });
  const status = await new Promise(resolve => restarted.bg.listeners[0]({type: 'GET_AGENT_STATUS'}, {}, resolve));
  assert.match(status.message, /interrupted/);
});

test('Stop aborts a pending feed fetch and returns to idle without starting a job', {timeout:2000}, async () => {
  let started;
  const pending = new Promise(resolve => { started = resolve; });
  const {bg} = loadAiAgentBackground((url, {signal}) => new Promise((_, reject) => {
    started(signal);
    signal.addEventListener('abort', () => reject(Error('aborted')), {once:true});
  }));
  const request = type => new Promise(resolve => bg.listeners[0]({type, payload:{}}, {}, resolve));
  await request('RUN_DIRECT_FEED');
  const signal = await pending;
  assert.equal((await request('STOP_AGENT')).ok, true);
  assert.equal(signal.aborted, true);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal((await request('GET_AGENT_STATUS')).message, 'Stopped by user.');
  assert.ok(!bg.sentTabMessages.some(({msg}) => msg.type === 'PERFORM_ACTION'));
});

test('Stop while reading model response body cancels before any page action', {timeout:3000}, async () => {
  let reading;
  const pending = new Promise(resolve => { reading = resolve; });
  const {bg} = loadAiAgentBackground(async (_, {signal}) => ({ok:true, json:() => new Promise((_, reject) => {
    reading(); signal.addEventListener('abort', () => reject(Error('aborted')), {once:true});
  })}), {onTabMessage:async () => ({elements:[{type:'text',q:'Name',ref:1}]})});
  const run = bg.runJobAgentLoop({targetTabId:101,config:{nvidiaApiKey:'test'}});
  await pending;
  await bg.stopActiveExecution();
  assert.equal((await run).reason, 'Stopped by user');
  assert.ok(!bg.sentTabMessages.some(({msg}) => msg.type === 'PERFORM_ACTION'));
});

test('empty forms wait outside the action budget; delayed controls and empty timeout are distinct', async () => {
  for (const delayed of [true, false]) {
    let scans = 0;
    const { bg } = loadAiAgentBackground(async () => ({ok: true, json: async () => ({choices: [{message: {content: '{"isDone":true,"actions":[]}'}}]})}), {onTabMessage: async () => {
      scans++;
      if (delayed && scans > 1) return {elements: [{ref: 1, type: 'text', q: 'Name'}]};
      return {elements: []};
    }});
    const result = await bg.runJobAgentLoop({targetTabId: 101, config: {nvidiaApiKey: 'test', maxSteps: 1}});
    assert.ok(scans > 1);
    if (delayed) assert.equal(bg.runtimeMessages.some(m => m.text?.includes('1 form elements detected')), true);
    else assert.match(result.reason, /No form controls appeared/);
  }
});

test('country click and type execute on the same combobox before rescanning; other frames may be unavailable', async () => {
  const calls = [];
  const {bg} = loadAiAgentBackground(async () => ({ok: true, json: async () => ({choices: [{message: {content: JSON.stringify({actions: [{type:'click',ref:100},{type:'type',ref:100,value:'India'}]})}}]})}), {
    onExecuteScript: async () => [{frameId:0},{frameId:24}],
    onTabMessage: async (_, msg, target) => {
      if (target.frameId === 24) throw Error('Receiving end does not exist.');
      if (msg.type === 'GET_PAGE_STATE') return {elements:[{ref:100,type:'combobox',q:'Country'}]};
      calls.push(msg.action); return {success:true};
    }
  });

  await bg.runJobAgentLoop({targetTabId:101,config:{nvidiaApiKey:'test',maxSteps:1,stepDelay:1}});
  assert.deepEqual(calls.map(a => [a.type,a.value]), [['click',undefined],['type','India']]);
});

  test('vision-enabled run sends a viewport only for the active target tab', async () => {
    for (const active of [true, false]) {
      const messages = [];
      const {bg} = loadAiAgentBackground(async (_, init) => {
        messages.push(JSON.parse(init.body).messages.at(-1).content);
        return {ok:true, json:async () => ({choices:[{message:{content:'{"actions":[],"isDone":true}'}}]})};
      }, {tabs:[{id:101, windowId:1, active, url:'https://example.test/jobs/one'}], onTabMessage:async () => ({elements:[{ref:1,type:'text',q:'Name'}]})});
      await bg.runJobAgentLoop({targetTabId:101, config:{nvidiaApiKey:'test', useVision:true, maxSteps:1}});
      assert.equal(Array.isArray(messages[0]), active);
      if (active) assert.equal(messages[0][1].image_url.url, 'data:image/jpeg;base64,ZmFrZQ==');
    }
  });

  test('manual receipt save needs a matching tracked page, receipt and bridge acknowledgement', async () => {
    let receipt = false, acknowledged = false;
    const {bg} = loadAiAgentBackground(async (_, init) => {
      const data = JSON.parse(init.body);
      assert.equal(data.job_id, 'one');
      return {ok:true,json:async () => ({recorded:acknowledged,job_id:'one',result:'applied'})};
    }, {onTabMessage:async () => ({elements:[],url:'https://boards.greenhouse.io/thanks',confirmationSignals:receipt ? ['Application submitted'] : []})});
    const url = 'https://boards.greenhouse.io/acme/jobs/1';
    await bg.setTrackedAppTab(101,{url, origin:new URL(url).origin,job_id:'one'});
    const save = () => new Promise(resolve => bg.listeners[0]({type:'SAVE_VISIBLE_RECEIPT',tabId:101,expectedUrl:url},{},resolve));
    assert.match((await save()).error,/No submission receipt/);
    receipt = true;
    assert.match((await save()).error,/did not acknowledge/);
    acknowledged = true;
    assert.equal((await save()).ok,true);
    assert.match((await save()).error,/already saved/);
  });

test('callLLM sends string messages for text, filters vision models for images, and falls back from chat_template_kwargs 400', async () => {
  const calls = [];
  const { bg } = loadAiAgentBackground(async (url, init) => {
    const body = JSON.parse(init.body);
    calls.push({ url, model: body.model, body });
    // First call with chat_template_kwargs returns 400 -> must retry same model without it
    if (calls.length === 1 && body.chat_template_kwargs) {
      return {
        ok: false,
        status: 400,
        async text() { return JSON.stringify({ error: { message: 'Unsupported chat_template_kwargs' } }); },
      };
    }
    return {
      ok: true,
      status: 200,
      async json() {
        return {
          choices: [{
            message: {
              content: '<think>reasoning trace</think>{"thought":"fill name","actions":[{"type":"type","ref":1,"value":"Manthanraj"}],"isDone":false}'
            }
          }]
        };
      },
    };
  });

  const res = await bg.callLLM(
    { nvidiaApiKey: '  "Bearer nvapi-test-123"  ', nvidiaModel: 'nvidia/nemotron-3.5-lightning-30b-a3b' },
    'SYSTEM',
    'USER',
    true,
    null
  );
  assert.equal(res.thought, 'fill name');
  assert.equal(calls.length, 2);
  assert.equal(calls[0].body.messages[0].role, 'system');
  assert.equal(typeof calls[0].body.messages[1].content, 'string');
  assert.equal(calls[1].body.chat_template_kwargs, undefined);

  // Vision test: must ONLY try vision models when imageBase64 is attached, never text-only lightning/bolt!
  const visionModelsTried = [];
  const { bg: bg2 } = loadAiAgentBackground(async (_url, init) => {
    const body = JSON.parse(init.body);
    visionModelsTried.push({ model: body.model, hasImage: Array.isArray(body.messages[1].content) });
    if (Array.isArray(body.messages[1].content)) {
      return { ok: false, status: 429, async text() { return '{"error":{"message":"rate limit"}}'; } };
    }
    return {
      ok: true,
      status: 200,
      async json() { return { choices: [{ message: { content: '{"thought":"text fallback ok","actions":[]}' } }] }; },
    };
  });

  const vRes = await bg2.callLLM(
    { nvidiaApiKey: 'nvapi-test', nvidiaModel: 'nvidia/nemotron-3.5-lightning-30b-a3b' },
    'SYS',
    'USR',
    true,
    'ZmFrZQ=='
  );
  assert.equal(vRes.thought, 'text fallback ok');
  const imageCalls = visionModelsTried.filter((c) => c.hasImage).map((c) => c.model);
  assert.deepEqual(imageCalls, ['nvidia/nemotron-3.5-super-vl-120b-a12b', 'nvidia/nemotron-3-nano-omni-30b-a3b-reasoning']);
  assert.equal(visionModelsTried.some((c) => c.model === 'nvidia/nemotron-3.5-lightning-30b-a3b' && c.hasImage), false);
});

test('parseNvidiaJsonResponse handles reasoning_content and truncated <think> tags cleanly', () => {
  const { bg } = loadAiAgentBackground(async () => ({ ok: true, async json() { return {}; } }));
  const parsed = bg.parseNvidiaJsonResponse('<think>analysis with {braces}</think>\n```json\n{"thought":"ok","actions":[]}\n```');
  assert.equal(parsed.thought, 'ok');

  assert.throws(() => bg.parseNvidiaJsonResponse('<think>unfinished reasoning without closing tag'), /truncated inside reasoning block/i);
});

test('buildLeanProfile preserves linkedIn, portfolio, and parsed education/location fields', () => {
  const { bg } = loadAiAgentBackground(async () => ({ ok: true, async json() { return {}; } }));
  const p = bg.buildLeanProfile({
    firstName: 'Manthanraj',
    lastName: 'Patil',
    email: 'patilmanthanraje@gmail.com',
    phone: '+91-7038991421',
    location: 'Pune, Maharashtra, India',
    education: 'B.Tech in Environmental Engineering, IIT (ISM) Dhanbad (Oct 2022 - May 2026, GPA: 7.23/10.00)',
    linkedIn: 'https://linkedin.com/in/manthanraj-patil-a887a5255',
    portfolio: 'https://github.com/manthan27503',
    currentTitle: 'Growth Marketing Associate at Predis.ai',
    skills: 'SQL, Python',
  });
  assert.equal(p.city, 'Pune');
  assert.equal(p.country, 'India');
  assert.equal(p.linkedIn, 'https://linkedin.com/in/manthanraj-patil-a887a5255');
  assert.equal(p.github, 'https://github.com/manthan27503');
  assert.equal(p.graduationYear, '2026');
  assert.equal(p.gpa, '7.23/10.00');
});

test('runJobAgentLoop targets embedded cross-origin ATS iframe in-place, resets cancel on step 1, handles click navigation disconnect, and finishes cleanly', async () => {
  let stepCount = 0;
  let firstName = '', submitted = false;
  const { bg } = loadAiAgentBackground(
    async (url) => {
      if (String(url).includes('127.0.0.1:8765')) {
        return { ok: false, status: 503, async json() { return null; } };
      }
      stepCount++;
      if (stepCount === 1) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              choices: [{
                message: {
                  content: JSON.stringify({
                    thought: 'Fill first name and click Submit',
                    actions: [
                      { type: 'type', ref: 1, question: 'First Name', value: 'Manthanraj' },
                      { type: 'click', ref: 2, text: 'Submit Application' }
                    ],
                    isDone: false
                  })
                }
              }]
            };
          }
        };
      }
      return { ok: true, status: 200, async json() { return { choices: [{ message: { content: '{"actions":[{"type":"click","ref":2}]}' } }] }; } };
    },
    {
      tabs: [{ id: 55, url: 'https://company.example.com/careers/apply', active: true, status: 'complete', windowId: 1 }],
      onExecuteScript: async (arg) => {
        if (arg.func && arg.target?.allFrames && arg.world !== 'MAIN') {
          return [{
            frameId: 7,
            result: {
              frameUrl: 'https://boards.greenhouse.io/embed/job_app?for=acme&token=1',
              title: 'Greenhouse Embedded',
              inputCount: 4,
              buttonCount: 1,
              hasFileInput: true,
              sampleLabels: ['First Name', 'Email', 'Resume']
            }
          }];
        }
        return [];
      },
      onTabMessage: async (_tabId, msg, sendOpts) => {
        if (msg.type === 'GET_PAGE_STATE') {
          if (!sendOpts?.frameId) {
            return {
              url: 'https://company.example.com/careers/apply',
              title: 'Company Careers',
              pageType: 'job_posting',
              elements: [],
              crossOriginIframes: ['https://boards.greenhouse.io/embed/job_app?for=acme&token=1'],
              alerts: [],
              confirmationSignals: []
            };
          }
          assert.equal(sendOpts.frameId, 7);
          if (!submitted) {
            return {
              url: 'https://boards.greenhouse.io/embed/job_app?for=acme&token=1',
              title: 'Apply',
              pageType: 'application_form',
              elements: [
                { ref: 1, type: 'text', q: 'First Name', value: firstName },
                { ref: 2, type: 'submit', text: 'Submit Application' }
              ],
              alerts: [],
              confirmationSignals: []
            };
          }
          return {
            url: 'https://boards.greenhouse.io/embed/job_app/confirmation',
            title: 'Thank you',
            pageType: 'confirmation',
            elements: [],
            alerts: [],
            confirmationSignals: ['Thank you for applying!']
          };
        }
        if (msg.type === 'PERFORM_ACTION') {
          assert.equal(sendOpts?.frameId, 7);
          if (msg.action.type === 'type') firstName = msg.action.value;
          if (msg.action.type === 'click') {
            assert.equal(firstName, 'Manthanraj');
            submitted = true;
            throw new Error('A listener indicated an asynchronous response by returning true, but the message channel closed before a response was received');
          }
          return { success: true };
        }
        return { company: 'Acme', title: 'Data Analyst', description: 'SQL role' };
      }
    }
  );

  const outcome = await bg.runJobAgentLoop({
    prompt: '',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com', phone: '+91-7038991421', location: 'Pune, India' },
    qaMemory: [{ id: 'qa-1', question: 'Work Auth', answer: 'Yes', approved: true }],
    config: { nvidiaApiKey: 'nvapi-test', maxSteps: 5, stepDelay: 10, allowSubmit: true },
    targetTabId: 55
  });

  assert.equal(outcome.result, 'applied');
  assert.equal(outcome.confirmed, true);
  assert.equal(bg.tabUpdates.length, 0, 'Should automate embedded iframe in-place without navigating away');
  const firstGet = bg.sentTabMessages.find((m) => m.msg.type === 'GET_PAGE_STATE');
  assert.equal(firstGet.msg.resetCancel, true);
  assert.equal(bg.isRunning(), false);
});

test('runJobAgentLoop bounds recovery for an unsupported upload with fields remaining', async () => {
  let llmCalls = 0;
  const { bg } = loadAiAgentBackground(
    async (url) => {
      if (String(url).includes('127.0.0.1:8765')) {
        throw new Error('connect ECONNREFUSED');
      }
      llmCalls++;
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            choices: [{
              message: {
                content: JSON.stringify({
                  thought: 'Upload resume',
                  actions: [{ type: 'upload_resume', ref: 1, question: 'Resume' }],
                  isDone: false
                })
              }
            }]
          };
        }
      };
    },
    {
      tabs: [{ id: 88, url: 'https://jobs.lever.co/acme/123/apply', active: true, status: 'complete', windowId: 1 }],
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://jobs.lever.co/acme/123/apply',
            title: 'Lever Apply',
            pageType: 'application_form',
            elements: [{ ref: 1, type: 'file', q: 'Resume/CV' }, { ref: 2, type: 'text', q: 'Full name' }],
            alerts: [],
            confirmationSignals: []
          };
        }
        return { company: 'Acme', title: 'Analyst', description: '' };
      }
    }
  );

  const outcome = await bg.runJobAgentLoop({
    prompt: '',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com' },
    qaMemory: [],
    config: { nvidiaApiKey: 'nvapi-test', maxSteps: 15, stepDelay: 10 },
    targetTabId: 88
  });

  assert.equal(outcome.result, 'needs_you');
  assert.equal(llmCalls, 9);
});

test('a blocked field does not skip later edits; eight recovery passes use only matching approved memory', async () => {
  const writes = [], values = {};
  let passes = 0;
  const {bg} = loadAiAgentBackground(async () => {
    const actions = passes++ ? [{type:'click',ref:4}] : [
      {type:'type',ref:1,value:'7'}, {type:'click',ref:4}, {type:'type',ref:2,value:'Test'}
    ];
    return {ok:true,json:async () => ({choices:[{message:{content:JSON.stringify({actions})}}]})};
  }, {onTabMessage:async (_, msg) => {
    if (msg.type === 'GET_PAGE_STATE') return {elements:[
      {ref:1,type:'number',q:'Experience',required:true}, {ref:2,type:'text',q:'Name',value:values[2]},
      {ref:3,type:'number',q:'Notice in days',value:values[3]}, {ref:4,type:'button',text:'Next'}
    ]};
    if (msg.type === 'PERFORM_ACTION') {
      writes.push([msg.action.ref,msg.action.value]); values[msg.action.ref] = msg.action.value;
      return {success:true};
    }
  }});
  const outcome = await bg.runJobAgentLoop({targetTabId:101,config:{nvidiaApiKey:'test',maxSteps:1,stepDelay:1},
    qaMemory:[{question:'Notice in days',answer:0,approved:true},{question:'Experience',answer:7,approved:false}]});
  assert.deepEqual(writes, [[2,'Test'],[3,'0']]);
  assert.equal(passes,9);
  assert.match(outcome.reason,/8 recovery passes: Experience/);
});

test('runJobAgentLoop includes approved qaMemory in prompt, blocks final submit under doNotSubmit, and AUTO_SAVE_QA gates properly', async () => {
  let capturedSystemPrompt = '';
  const { bg, storageLocal } = loadAiAgentBackground(
    async (url, init) => {
      if (String(url).includes('127.0.0.1:8765')) {
        return { ok: false, status: 503, async json() { return null; } };
      }
      const body = JSON.parse(init.body);
      capturedSystemPrompt = body.messages[0].content;
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            choices: [{
              message: {
                content: JSON.stringify({
                  thought: 'Click Submit',
                  actions: [{ type: 'click', ref: 1, text: 'Submit Application' }],
                  isDone: false
                })
              }
            }]
          };
        }
      };
    },
    {
      tabs: [{ id: 77, url: 'https://jobs.ashbyhq.com/acme/1/application', active: true, status: 'complete', windowId: 1 }],
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://jobs.ashbyhq.com/acme/1/application',
            title: 'Ashby Apply',
            pageType: 'application_form',
            elements: [{ ref: 1, type: 'submit', text: 'Submit Application' }],
            alerts: [],
            confirmationSignals: []
          };
        }
        return { company: 'Acme', title: 'Analyst', description: '' };
      }
    }
  );

  // While idle, AUTO_SAVE_QA must reject
  const listener = bg.listeners[0];
  const idleSave = await new Promise((resolve) => {
    listener(
      { type: 'AUTO_SAVE_QA', pairs: [{ question: 'Idle Q', answer: 'Idle A' }] },
      { tab: { id: 77, url: 'https://jobs.ashbyhq.com/acme/1/application' } },
      resolve
    );
  });
  assert.equal(idleSave.saved, false);
  assert.equal(storageLocal.qaMemory, undefined);

  const outcome = await bg.runJobAgentLoop({
    prompt: 'Do not click final submit application.',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com' },
    qaMemory: [
      { id: 'qa-1', question: 'Are you authorized?', answer: 'Yes', approved: true },
      { id: 'qa-unapproved', question: 'Secret unapproved?', answer: 'IgnoreMe', approved: false }
    ],
    config: { nvidiaApiKey: 'nvapi-test', maxSteps: 3, stepDelay: 10 },
    targetTabId: 77
  });

  assert.equal(outcome.result, 'needs_you');
  assert.match(outcome.reason, /Do Not Submit/i);
  assert.match(capturedSystemPrompt, /Are you authorized\?/);
  assert.doesNotMatch(capturedSystemPrompt, /Secret unapproved/);
});

test('isGoogleFormUrl detects Google Forms URLs and rejects other ATS URLs', () => {
  const { bg } = loadAiAgentBackground(async () => ({ ok: true, async json() { return {}; } }));
  assert.equal(bg.isGoogleFormUrl('https://docs.google.com/forms/d/e/1FAIpQLSf/viewform'), true);
  assert.equal(bg.isGoogleFormUrl('https://docs.google.com/forms/u/0/d/e/1FAIpQLSf/viewform'), true);
  assert.equal(bg.isGoogleFormUrl('https://boards.greenhouse.io/acme/jobs/1'), false);
  assert.equal(bg.isGoogleFormUrl('https://jobs.lever.co/acme/123/apply'), false);
  assert.equal(bg.isGoogleFormUrl(''), false);
  assert.equal(bg.isGoogleFormUrl(undefined), false);
});

test('runJobAgentLoop fills Google Form fields and never submits (fill-only, manual review)', async () => {
  let callCount = 0;
  const { bg } = loadAiAgentBackground(
    async (url, init) => {
      if (String(url).includes('127.0.0.1:8765')) {
        return { ok: false, status: 503, async json() { return null; } };
      }
      callCount++;
      if (callCount === 1) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              choices: [{
                message: {
                  content: JSON.stringify({
                    thought: 'Fill name and advance to next page',
                    actions: [
                      { type: 'type', ref: 1, value: 'Manthanraj' },
                      { type: 'click', ref: 3, text: 'Next' }
                    ],
                    isDone: false
                  })
                }
              }]
            };
          }
        };
      }
      if (callCount === 2) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              choices: [{
                message: {
                  content: JSON.stringify({
                    thought: 'All reachable fields filled; stopping for user review',
                    actions: [],
                    isDone: true
                  })
                }
              }]
            };
          }
        };
      }
      return { ok: true, status: 200, async json() { return { choices: [{ message: { content: '{}' } }] }; } };
    },
    {
      tabs: [{ id: 66, url: 'https://docs.google.com/forms/d/e/1FAIpQLSf/viewform', active: true, status: 'complete', windowId: 1 }],
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://docs.google.com/forms/d/e/1FAIpQLSf/viewform',
            title: 'Google Form',
            pageType: 'application_form',
            elements: [
              { ref: 1, type: 'text', q: 'What is your name?', required: true },
              { ref: 2, type: 'radio', q: 'Are you authorized to work?', required: true },
              { ref: 3, type: 'button', text: 'Next' }
            ],
            alerts: [],
            confirmationSignals: []
          };
        }
        if (msg.type === 'PERFORM_ACTION') {
          return { success: true };
        }
        return { company: 'Google', title: 'Form', description: '' };
      }
    }
  );

  const outcome = await bg.runJobAgentLoop({
    prompt: '',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com', location: 'Pune, India' },
    qaMemory: [{ id: 'qa-1', question: 'Are you authorized to work?', answer: 'Yes', approved: true }],
    config: { nvidiaApiKey: 'nvapi-test', maxSteps: 10, stepDelay: 10 },
    targetTabId: 66
  });

  // Filled but never submitted -> left for manual review/submission
  assert.equal(outcome.result, 'needs_you');
  assert.equal(outcome.confirmed, false);
  // No PERFORM_ACTION may target a Submit button
  const submitClicks = bg.sentTabMessages.filter(
    (m) => m.msg.type === 'PERFORM_ACTION' && m.msg.action.type === 'click' && /submit/i.test(m.msg.action.text || '')
  );
  assert.equal(submitClicks.length, 0, 'Google Form must never be submitted automatically');
});

test('runJobAgentLoop blocks Submit click on Google Form even when LLM requests it', async () => {
  const { bg } = loadAiAgentBackground(
    async (url, init) => {
      if (String(url).includes('127.0.0.1:8765')) {
        return { ok: false, status: 503, async json() { return null; } };
      }
      return {
        ok: true,
        status: 200,
        async json() {
          return {
            choices: [{
              message: {
                content: JSON.stringify({
                  thought: 'Submit the form',
                  actions: [{ type: 'click', ref: 1, text: 'Submit' }],
                  isDone: false
                })
              }
            }]
          };
        }
      };
    },
    {
      tabs: [{ id: 67, url: 'https://docs.google.com/forms/d/e/1FAIpQLSf/viewform', active: true, status: 'complete', windowId: 1 }],
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://docs.google.com/forms/d/e/1FAIpQLSf/viewform',
            title: 'Google Form',
            pageType: 'application_form',
            elements: [{ ref: 1, type: 'button', text: 'Submit' }],
            alerts: [],
            confirmationSignals: []
          };
        }
        return { success: true };
      }
    }
  );

  const outcome = await bg.runJobAgentLoop({
    prompt: '',
    userProfile: {},
    qaMemory: [],
    config: { nvidiaApiKey: 'nvapi-test', maxSteps: 5, stepDelay: 10 },
    targetTabId: 67
  });

  assert.equal(outcome.result, 'needs_you');
  assert.match(outcome.reason, /Do Not Submit/i);
});

