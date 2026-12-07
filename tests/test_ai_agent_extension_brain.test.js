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
    (opts.tabs || [{ id: 101, url: 'https://job-boards.greenhouse.io/acme/jobs/1', active: true, status: 'complete', windowId: 1 }])
      .map((t) => [t.id, t])
  );

  const defaultFetch = async () => ({ ok: false, status: 503, async json() { return null; } });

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
  buildCandidateFactProfile,
  buildJobContext,
  evaluatePresetRule,
  scoreQuestionSimilarity,
  prepareQAContextForPage,
  validateAndNormalizeAction,
  pickBestExperienceOptionFromList,
  saveLearnedAnswers,
  migrateSanitizePoisonedNumericQA,
  fetchResumeForJob,
  setTrackedAppTab,
  saveSubmissionConfirmation,
  checkActiveTabForManualSubmission,
  runJobAgentLoop,
  runJobhuntFeedLoop,
  callAI,
  listeners: __listeners,
  runtimeMessages: __runtimeMessages,
  sentTabMessages: __sentTabMessages,
  tabUpdates: __tabUpdates
};`;
  vm.runInContext(src, context);
  return { bg: context.__bg, storageLocal };
}

test('buildCandidateFactProfile preserves 0.5 yrs (6 months) experience and parsed education/links', () => {
  const { bg } = loadBackground();
  const facts = bg.buildCandidateFactProfile({
    firstName: 'Manthanraj',
    lastName: 'Patil',
    email: 'patilmanthanraje@gmail.com',
    phone: '+91-7038991421',
    location: 'Pune, Maharashtra, India',
    education: 'B.Tech in Environmental Engineering, IIT (ISM) Dhanbad (Oct 2022 - May 2026, GPA: 7.23/10.00)',
    currentTitle: 'Growth Marketing Associate at Predis.ai (June 2026 - Present)',
    linkedIn: 'https://linkedin.com/in/manthanraj-patil-a887a5255',
    portfolio: 'https://github.com/manthan27503',
    skills: 'SQL, Python, Power BI, Excel'
  });
  assert.equal(facts.totalExperienceYears, 0.5);
  assert.equal(facts.totalExperienceMonths, 6);
  assert.equal(facts.city, 'Pune');
  assert.equal(facts.country, 'India');
  assert.equal(facts.graduationYear, '2026');
  assert.equal(facts.gpa, '7.23');
  assert.equal(facts.phone10Digits, '7038991421');
  assert.equal(facts.linkedIn, 'https://linkedin.com/in/manthanraj-patil-a887a5255');
  assert.equal(facts.github, 'https://github.com/manthan27503');
});

test('semantic Q&A matching resolves differently worded questions & respects remote/India conditions', () => {
  const { bg } = loadBackground();
  const noisyMemory = Array.from({ length: 55 }, (_, i) => ({
    id: `noise-${i}`,
    question: `Unrelated custom question ${i}`,
    answer: `Value ${i}`,
    source: 'user'
  }));
  noisyMemory.push(
    { id: 'exp', question: 'What is your total years of experience?', answer: '0.5', source: 'user' },
    { id: 'notice', question: 'What is your current notice period?', answer: '15 days', source: 'user' }
  );

  const presetRules = [
    {
      question_contains: ['expected ctc', 'salary expectation', 'desired compensation'],
      answer: '13 LPA',
      answer_remote: '11 LPA',
      not_if_question_has: ['month', 'hour', 'usd', '$']
    },
    {
      question_contains: ['authorized to work', 'legally authorized', 'eligible to work'],
      answer: 'Yes',
      only_if_job_in_india: true
    }
  ];

  const remoteIndiaJob = bg.buildJobContext(
    { company: 'Acme', role: 'Data Analyst (Remote)', location: 'Remote, India', description: 'Looking for 0-1 years experience in SQL and Power BI.' },
    {},
    {}
  );
  assert.equal(remoteIndiaJob.isRemote, true);
  assert.equal(remoteIndiaJob.isIndia, true);
  assert.ok(remoteIndiaJob.jdExperienceRequirements.some((s) => /0-1 years/i.test(s)));

  const qaCtx = bg.prepareQAContextForPage({
    qaMemory: noisyMemory,
    presetRules,
    pageElements: [
      { ref: 1, type: 'number', q: 'Total yrs of exp you have?' },
      { ref: 2, type: 'text', q: 'Earliest start date / how soon can you join?' },
      { ref: 3, type: 'text', q: 'Desired compensation package?' },
      { ref: 4, type: 'radio', q: 'Are you legally eligible to work in this country?' }
    ],
    jobContext: remoteIndiaJob
  });

  // Noise past 45 items did NOT evict relevant saved experience/notice answers!
  assert.ok(qaCtx.rankedSavedQA.some((x) => x.q.includes('total years of experience') && x.a === '0.5'));
  assert.ok(qaCtx.rankedSavedQA.some((x) => x.q.includes('notice period') && x.a === '15 days'));

  const h1 = qaCtx.fieldSemanticHints.find((h) => h.ref === 1);
  assert.equal(h1.matches[0].a, '0.5');

  const h2 = qaCtx.fieldSemanticHints.find((h) => h.ref === 2);
  assert.equal(h2.matches[0].a, '15 days');

  const h3 = qaCtx.fieldSemanticHints.find((h) => h.ref === 3);
  assert.equal(h3.matches[0].a, '11 LPA'); // remote variant picked!

  // Outside India -> India-only work auth rule does NOT apply
  const usJob = bg.buildJobContext(
    { company: 'US Corp', role: 'Data Analyst', location: 'New York, United States', description: 'Based in USA.' },
    {},
    {}
  );
  assert.equal(usJob.isIndia, false);
  const usEval = bg.evaluatePresetRule(presetRules[1], 'Are you legally authorized to work in the United States?', usJob);
  assert.equal(usEval.applicable, false);
});

test('validateAndNormalizeAction guards 0.5 yrs / 6 mos experience, units, skills, and avoids random numbers', () => {
  const { bg } = loadBackground();
  const candidateFacts = bg.buildCandidateFactProfile({});
  const jobContext = bg.buildJobContext(
    { company: 'Capco', role: 'Business Analyst', location: 'Pune, India', description: '0-1 years experience in SQL, Excel, Power BI.' },
    {},
    {}
  );

  const pageState = {
    elements: [
      { ref: 1, type: 'number', q: 'What is your total years of experience?', allowsDecimal: true },
      { ref: 2, type: 'number', q: 'Total years of experience', allowsDecimal: false, step: '1' },
      { ref: 3, type: 'number', q: 'How many months of work experience do you have?' },
      { ref: 4, type: 'number', q: 'Years of experience using Kubernetes' },
      { ref: 5, type: 'number', q: 'Years of experience using SQL', allowsDecimal: true },
      { ref: 6, type: 'select-one', q: 'Experience Level', options: ['Select...', '0 - 1 years', '1 - 3 years', '3+ years'] },
      { ref: 7, type: 'number', q: 'Notice period in months', allowsDecimal: true },
      { ref: 8, type: 'number', q: 'Expected Annual Salary (INR)' },
      { ref: 9, type: 'number', q: 'Expected salary in USD' },
      { ref: 10, type: 'number', q: 'CGPA (out of 10)' },
      { ref: 11, type: 'tel', q: 'Mobile number', maxLength: 10 }
    ]
  };
  const ctx = { candidateFacts, jobContext, combinedInstructions: '', overrides: {}, qaMemory: [] };

  // 1. Hallucinated "5" or "6" in years -> corrected to "0.5"
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 1, value: '5' }, pageState, ctx).action.value, '0.5');
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 1, value: '6' }, pageState, ctx).action.value, '0.5');
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 1, value: '0.5' }, pageState, ctx).action.value, '0.5');

  // 2. Integer-only years -> adapts "0.5" to "1" (fits 0-1 yrs JD without HTML5 validation failure)
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 2, value: '0.5' }, pageState, ctx).action.value, '1');

  // 3. Months input -> converts "0.5" or "24" to "6"
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 3, value: '0.5' }, pageState, ctx).action.value, '6');
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 3, value: '24' }, pageState, ctx).action.value, '6');

  // 4. Unknown skill Kubernetes -> corrects "2" to "0"
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 4, value: '2' }, pageState, ctx).action.value, '0');

  // 5. Known skill SQL -> corrects "4" to "0.5"
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 5, value: '4' }, pageState, ctx).action.value, '0.5');

  // 6. Dropdown experience -> fixes "1 - 3 years" or "0.5" to "0 - 1 years"
  assert.equal(bg.validateAndNormalizeAction({ type: 'select', ref: 6, value: '1 - 3 years' }, pageState, ctx).action.value, '0 - 1 years');
  assert.equal(bg.validateAndNormalizeAction({ type: 'select', ref: 6, value: '0.5' }, pageState, ctx).action.value, '0 - 1 years');

  // 7. Notice period in months -> converts "15" days to "0.5" months
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 7, value: '15' }, pageState, ctx).action.value, '0.5');

  // 8. Annual INR salary -> converts "13" LPA to "1300000"
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 8, value: '13' }, pageState, ctx).action.value, '1300000');

  // 9. Foreign currency USD without saved answer -> blocked instead of guessing 13
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 9, value: '13' }, pageState, ctx).blocked, true);

  // 10. CGPA 72.3 -> corrected to 7.23
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 10, value: '72.3' }, pageState, ctx).action.value, '7.23');

  // 11. 10-digit phone -> strips +91-
  assert.equal(bg.validateAndNormalizeAction({ type: 'type', ref: 11, value: '+91-7038991421' }, pageState, ctx).action.value, '7038991421');
});

test('saveLearnedAnswers preserves zero/decimals, protects user answers, and migration cleans stale guesses', async () => {
  const { bg, storageLocal } = loadBackground(null, {
    storageLocal: {
      qaMemory: [
        { id: 'old-bad', question: 'Years of experience with SQL', answer: '5' },
        { id: 'old-mos', question: 'Total years of work experience', answer: '6' },
        { id: 'user-ok', question: 'Notice period', answer: '15 days', source: 'user' }
      ]
    }
  });

  const mig = await bg.migrateSanitizePoisonedNumericQA();
  assert.equal(mig.cleanedCount, 2);
  assert.equal(storageLocal.qaMemory.some((x) => x.id === 'old-bad'), false);
  assert.equal(storageLocal.qaMemory.find((x) => x.id === 'old-mos').answer, '0.5');

  await bg.saveLearnedAnswers([{ question: 'Years of Docker experience', answer: '0', source: 'user' }]);
  assert.equal(storageLocal.qaMemory.find((x) => x.question.includes('Docker')).answer, '0');
  // Unverified source must NOT overwrite user answer
  await bg.saveLearnedAnswers([{ question: 'Notice period', answer: '30 days', source: 'auto' }]);
  assert.equal(storageLocal.qaMemory.find((x) => x.question === 'Notice period').answer, '15 days');
});

test('content.js ignores untrusted synthetic fills, records user edits, and avoids partial digit select matches', async () => {
  const listeners = [];
  const events = {};
  const messages = [];
  const field = {
    tagName: 'SELECT',
    type: 'select-one',
    value: 'opt-10',
    selectedIndex: 0,
    isConnected: true,
    dataset: {},
    options: [
      { value: '', textContent: 'Select...' },
      { value: 'opt-10', textContent: '10' },
      { value: 'opt-01', textContent: '0 - 1 years' }
    ],
    getBoundingClientRect: () => ({ width: 40, height: 20 }),
    getAttribute: (name) => (name === 'aria-label' ? 'Total years of experience?' : null),
    closest() {},
    scrollIntoView() {},
    dispatchEvent() {}
  };

  const ctx = vm.createContext({
    Event,
    MutationObserver: class {},
    getComputedStyle: () => ({}),
    addEventListener() {},
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout() {},
    chrome: {
      runtime: {
        id: 'test',
        onMessage: { addListener: (fn) => listeners.push(fn) },
        sendMessage: (msg, cb) => { messages.push(msg); if (cb) cb({}); }
      }
    },
    document: {
      addEventListener: (type, fn) => (events[type] ||= []).push(fn),
      querySelector: () => field,
      querySelectorAll: () => [field]
    }
  });
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);

  const select = (value) =>
    new Promise((resolve) => listeners[0]({ type: 'PERFORM_ACTION', action: { type: 'select', ref: '#sel', value } }, {}, resolve));

  // "1" must NOT match "10"!
  assert.equal((await select('1')).success, false);
  // "0.5" maps cleanly to "0 - 1 years"
  assert.equal((await select('0.5')).success, true);
  assert.equal(field.value, 'opt-01');
  // "10" matches "10"
  assert.equal((await select('10')).success, true);
  assert.equal(field.value, 'opt-10');

  // Synthetic change (isTrusted: false) must NOT auto-save!
  events.change.forEach((fn) => fn({ target: field, isTrusted: false }));
  assert.equal(messages.length, 0);

  // Trusted user change MUST auto-save visible label "10" (not internal "opt-10")!
  field.selectedIndex = 1;
  events.change.forEach((fn) => fn({ target: field, isTrusted: true }));
  assert.equal(messages.length, 1);
  assert.equal(messages[0].type, 'AUTO_SAVE_QA');
  assert.deepEqual(
    JSON.parse(JSON.stringify(messages[0].pairs.map((p) => [p.question, p.answer, p.source]))),
    [['Total years of experience?', '10', 'user']]
  );
});

test('runJobAgentLoop uses embedded iframe in-place, corrects hallucinated LLM numbers, and blocks Do Not Submit', async () => {
  const typedValues = {};
  let llmPromptSeen = '';
  const { bg } = loadBackground(
    async (url, init) => {
      if (String(url).includes('127.0.0.1:8765')) {
        return {
          ok: true,
          async json() {
            return {
              defaults: {
                answers: [
                  { question_contains: ['expected ctc'], answer: '13 LPA', answer_remote: '11 LPA' }
                ]
              }
            };
          }
        };
      }
      const body = JSON.parse(init.body);
      llmPromptSeen = body.contents[0].parts[0].text;
      return {
        ok: true,
        async json() {
          return {
            candidates: [{
              content: {
                parts: [{
                  text: JSON.stringify({
                    thought: 'Fill experience and submit',
                    actions: [
                      { type: 'type', ref: 1, question: 'What are your total yrs of experience?', value: '4' },
                      { type: 'click', ref: 2, text: 'Submit Application' }
                    ],
                    isDone: false
                  })
                }]
              }
            }]
          };
        }
      };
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
              inputCount: 2,
              hasFileInput: false,
              sampleLabels: ['Total yrs of experience']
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
          return {
            url: 'https://boards.greenhouse.io/embed/job_app?for=acme&token=1',
            title: 'Apply',
            pageType: 'application_form',
            elements: [
              { ref: 1, type: 'number', q: 'What are your total yrs of experience?', allowsDecimal: true },
              { ref: 2, type: 'submit', text: 'Submit Application' }
            ],
            alerts: [],
            confirmationSignals: []
          };
        }
        if (msg.type === 'GET_JOB_DETAILS') {
          return { company: 'Acme', title: 'Data Analyst', location: 'Remote, India', description: 'Need 0-1 years experience in SQL and Excel.' };
        }
        if (msg.type === 'PERFORM_ACTION') {
          assert.equal(sendOpts?.frameId, 7);
          if (msg.action.type === 'type') typedValues[msg.action.ref] = msg.action.value;
          return { success: true };
        }
      }
    }
  );

  const outcome = await bg.runJobAgentLoop({
    prompt: 'Do not click final submit application.',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com', experienceYears: '0.5', experienceMonths: '6' },
    qaMemory: [{ id: 'qa-0', question: 'What is your total years of experience?', answer: '0.5', source: 'user' }],
    config: { apiKey: 'test-key', maxSteps: 3, stepDelay: 1 },
    targetTabId: 55
  });

  // 1. Embedded iframe handled in-place (no tab navigation)
  assert.equal(bg.tabUpdates.length, 0);
  // 2. LLM prompt received JD requirements, semantic match, and remote preset
  assert.match(llmPromptSeen, /0-1 years experience in SQL and Excel/);
  assert.match(llmPromptSeen, /11 LPA/);
  // 3. Guard corrected hallucinated "4" -> "0.5"
  assert.equal(typedValues[1], '0.5');
  // 4. Do Not Submit blocked final click
  assert.equal(outcome.result, 'needs_you');
  assert.match(outcome.reason, /Do Not Submit/i);
});

test('fetchResumeForJob falls back to bundled master_resume.pdf when Jobhunt database/server fails', async () => {
  const masterBytes = fs.readFileSync(path.join(EXT_DIR, 'master_resume.pdf'));
  assert.ok(masterBytes.length > 1000, 'master_resume.pdf must exist and be non-empty');

  const { bg } = loadBackground(async (url) => {
    const u = String(url);
    if (u.startsWith('chrome-extension://test/master_resume.pdf')) {
      return {
        ok: true,
        status: 200,
        async arrayBuffer() {
          return masterBytes.buffer.slice(masterBytes.byteOffset, masterBytes.byteOffset + masterBytes.byteLength);
        }
      };
    }
    throw new Error('Sync server unreachable');
  });

  const resume = await bg.fetchResumeForJob({ company: 'Capco', role: 'Business Analyst', skills: 'SQL' });
  assert.ok(resume);
  assert.equal(resume.filename, 'Manthanraj_Patil_Resume_2026.pdf');
  assert.equal(resume.kind, 'master');
  assert.equal(Buffer.from(resume.base64, 'base64').length, masterBytes.length);
});

test('manual submissions on custom domains record once bridge is online and retry if queued offline', async () => {
  let bridgeOnline = false;
  const recordedPayloads = [];
  const { bg } = loadBackground(
    async (url, init) => {
      if (String(url).includes('/api/record_outcome')) {
        if (!bridgeOnline) throw new Error('Connection refused');
        recordedPayloads.push(JSON.parse(init.body));
        return { ok: true, status: 200, async json() { return { ok: true, recorded: true }; } };
      }
      return { ok: false, status: 404, async json() { return null; } };
    },
    {
      tabs: [{ id: 88, url: 'https://careers.capco.com/jobs/1234/apply', title: 'Business Analyst - Capco', active: true, status: 'complete', windowId: 1 }]
    }
  );

  // Track manual job context on custom company career domain (not a hardcoded ATS host)
  await new Promise((resolve) => {
    bg.listeners[0](
      {
        type: 'TRACK_MANUAL_JOB_CONTEXT',
        payload: { url: 'https://careers.capco.com/jobs/1234/apply', details: { company: 'Capco', title: 'Business Analyst', location: 'Pune' } }
      },
      { tab: { id: 88, url: 'https://careers.capco.com/jobs/1234/apply', title: 'Business Analyst - Capco' } },
      resolve
    );
  });

  // First attempt while bridge offline -> must NOT poison duplicate dedupe cache
  const offlineRes = await new Promise((resolve) => {
    bg.listeners[0](
      {
        type: 'PASSIVE_SUBMISSION_CONFIRMED',
        payload: {
          url: 'https://careers.capco.com/jobs/1234/confirm',
          signals: ['your application to capco has been submitted'],
          hasJobOrFormContext: true,
          details: { company: 'Capco', title: 'Business Analyst' }
        }
      },
      { tab: { id: 88, url: 'https://careers.capco.com/jobs/1234/confirm', title: 'Application Submitted' } },
      resolve
    );
  });
  assert.equal(offlineRes.queued, true);
  assert.equal(offlineRes.recorded, false);

  // Bridge comes online -> manual check via sidepanel succeeds and records to Jobhunt
  bridgeOnline = true;
  const manualRes = await bg.saveSubmissionConfirmation({
    tabId: 88,
    tabUrl: 'https://careers.capco.com/jobs/1234/confirm',
    tabTitle: 'Application Submitted',
    payload: {
      url: 'https://careers.capco.com/jobs/1234/confirm',
      signals: ['your application to capco has been submitted'],
      hasJobOrFormContext: true,
      details: { company: 'Capco', title: 'Business Analyst' }
    },
    manualForce: false
  });
  assert.equal(manualRes.recorded, true);
  assert.equal(recordedPayloads.length, 1);
  assert.equal(recordedPayloads[0].company, 'Capco');
  assert.equal(recordedPayloads[0].role, 'Business Analyst');
  assert.equal(recordedPayloads[0].result, 'applied');

  // Subsequent passive check on same URL+tabId dedupes cleanly
  const dupRes = await bg.saveSubmissionConfirmation({
    tabId: 88,
    tabUrl: 'https://careers.capco.com/jobs/1234/confirm',
    payload: { url: 'https://careers.capco.com/jobs/1234/confirm', hasJobOrFormContext: true },
    manualForce: false
  });
  assert.equal(dupRes.duplicate, true);
});

test('content.js detects Capco-style confirmation wording and skips topFrameOnly inside iframes', async () => {
  const listeners = [];
  const headingEl = {
    innerText: 'Application Submitted',
    isConnected: true,
    getBoundingClientRect: () => ({ width: 120, height: 24 }),
    getAttribute: () => null,
    closest: () => null
  };
  const docStub = {
    body: {
      innerText: 'Thank you. Your application to Capco has been submitted and is under review.',
      cloneNode: () => ({
        innerText: 'Thank you. Your application to Capco has been submitted and is under review.',
        querySelectorAll: () => []
      })
    },
    title: 'Confirmation - Capco Careers',
    head: null,
    documentElement: null,
    addEventListener() {},
    querySelector: () => null,
    querySelectorAll: (sel) => (sel === 'h1, h2, h3' ? [headingEl] : [])
  };
  const ctx = vm.createContext({
    Event,
    URLSearchParams,
    MutationObserver: class { observe() {} },
    location: { href: 'https://careers.capco.com/confirmation', hostname: 'careers.capco.com', pathname: '/confirmation', search: '' },
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    addEventListener() {},
    setTimeout: (fn) => 1,
    clearTimeout() {},
    chrome: {
      runtime: {
        id: 'test',
        onMessage: { addListener: (fn) => listeners.push(fn) },
        sendMessage: (_msg, cb) => { if (cb) cb({}); }
      }
    },
    document: docStub
  });
  // Simulate iframe window (window !== window.top)
  vm.runInContext('self = window = globalThis; window.top = { other: true };', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);

  // Top-frame-only message must be ignored inside an iframe (returns false, no response)
  assert.equal(listeners[0]({ type: 'GET_PAGE_STATE', topFrameOnly: true }, {}, () => {}), false);

  // CHECK_CONFIRMATION_NOW works in any frame and catches confirmation phrasing
  const check = await new Promise((resolve) => listeners[0]({ type: 'CHECK_CONFIRMATION_NOW' }, {}, resolve));
  assert.equal(check.isConfirmation, true);
  assert.ok(check.signals.some((s) => /application to capco has been submitted/i.test(s)));
});

test('content.js handles div combobox typing without Illegal invocation, blocks file typing, and supports submit action', async () => {
  const listeners = [];
  let submitted = false;
  const comboDiv = {
    tagName: 'DIV',
    isConnected: true,
    dataset: {},
    getBoundingClientRect: () => ({ width: 100, height: 30 }),
    getAttribute: (n) => (n === 'role' ? 'combobox' : null),
    closest: () => null,
    scrollIntoView() {},
    focus() {},
    click() {},
    dispatchEvent() {},
    querySelector: () => null
  };
  const fileEl = {
    tagName: 'INPUT',
    type: 'file',
    isConnected: true,
    dataset: {},
    getBoundingClientRect: () => ({ width: 10, height: 10 }),
    getAttribute: () => null,
    closest: () => null,
    scrollIntoView() {},
    focus() {},
    dispatchEvent() {}
  };
  const submitBtn = {
    tagName: 'BUTTON',
    type: 'submit',
    disabled: false,
    innerText: 'Submit Application',
    isConnected: true,
    getBoundingClientRect: () => ({ width: 100, height: 30 }),
    getAttribute: () => null,
    closest: () => null,
    scrollIntoView() {},
    focus() {},
    dispatchEvent() {},
    click() { submitted = true; }
  };

  const ctx = vm.createContext({
    Event,
    MutationObserver: class { observe() {} },
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
    addEventListener() {},
    setTimeout: (fn) => { fn(); return 1; },
    clearTimeout() {},
    chrome: {
      runtime: {
        id: 'test',
        onMessage: { addListener: (fn) => listeners.push(fn) },
        sendMessage: (_m, cb) => { if (cb) cb({}); }
      }
    },
    document: {
      addEventListener() {},
      querySelector: () => null,
      querySelectorAll: (sel) => {
        if (sel.includes('#combo')) return [comboDiv];
        if (sel.includes('#file')) return [fileEl];
        if (sel.includes('#sub')) return [submitBtn];
        return [];
      }
    }
  });
  vm.runInContext('self = window = globalThis', ctx);
  vm.runInContext(fs.readFileSync(path.join(EXT_DIR, 'content.js'), 'utf8'), ctx);

  const perform = (action) => new Promise((resolve) => listeners[0]({ type: 'PERFORM_ACTION', action }, {}, resolve));

  // Must NOT throw Illegal invocation on <div role="combobox">
  const comboRes = await perform({ type: 'type', ref: '#combo', value: 'India' });
  assert.equal(comboRes.success, false);
  assert.doesNotMatch(String(comboRes.error || ''), /Illegal invocation/i);

  // Must refuse typing into <input type="file">
  const fileRes = await perform({ type: 'type', ref: '#file', value: 'Cover letter text' });
  assert.equal(fileRes.success, false);
  assert.match(String(fileRes.error || ''), /file input/i);

  // Must handle action.type === 'submit'
  const subRes = await perform({ type: 'submit', ref: '#sub' });
  assert.equal(subRes.success, true);
  assert.equal(submitted, true);
});

test('callAI fails over on timeout instead of throwing Stopped by user, and runJobhuntFeedLoop skips stuck/login jobs to finish remaining feed', async () => {
  const createdTabs = [];
  const recorded = [];
  let aiCalls = 0;

  const { bg } = loadBackground(
    async (url, init) => {
      const u = String(url);
      if (u.includes('/api/feed')) {
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              jobs: [
                { job_id: 'j1', company: 'LoginCo', role: 'Analyst', job_url: 'https://example.com/1', form_url: 'https://example.com/1', ats_site: 'greenhouse', score: 80 },
                { job_id: 'j2', company: 'GoodCo', role: 'Data Analyst', job_url: 'https://example.com/2', form_url: 'https://example.com/2', ats_site: 'greenhouse', score: 90 }
              ],
              answers: []
            };
          }
        };
      }
      if (u.includes('/api/record_outcome')) {
        recorded.push(JSON.parse(init.body));
        return { ok: true, status: 200, async json() { return { recorded: true }; } };
      }
      if (u.includes('generativelanguage.googleapis.com')) {
        aiCalls++;
        if (aiCalls === 1) {
          const abortErr = new Error('The operation timed out');
          abortErr.name = 'AbortError';
          throw abortErr;
        }
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              candidates: [{ content: { parts: [{ text: JSON.stringify({ thought: 'ok', actions: [], isDone: true, outcome: 'applied', isSubmittedVerified: true, reason: 'Confirmed' }) }] } }]
            };
          }
        };
      }
      return { ok: false, status: 404, async json() { return null; } };
    },
    {
      tabs: [],
      onTabMessage: async (tabId, msg) => {
        if (msg.type === 'GET_JOB_DETAILS') {
          return { company: tabId === 101 ? 'LoginCo' : 'GoodCo', title: 'Analyst', description: 'SQL' };
        }
        if (msg.type === 'GET_PAGE_STATE') {
          createdTabs.push(tabId);
          if (tabId === 101) {
            // Login gate with >= 8 links must STILL be skipped immediately!
            return {
              url: 'https://example.com/1',
              title: 'Sign in',
              pageType: 'login_gate',
              isLoginGate: true,
              isStrictLoginGate: true,
              elements: Array.from({ length: 12 }, (_, i) => ({ ref: i + 1, type: 'link', text: `Link ${i}` })),
              alerts: [],
              confirmationSignals: []
            };
          }
          return {
            url: 'https://example.com/2/thanks',
            title: 'Thank you',
            pageType: 'confirmation',
            elements: [],
            alerts: [],
            confirmationSignals: ['Thank you for applying']
          };
        }
        return { ok: true };
      }
    }
  );

  // 1. AbortError timeout when parent signal is NOT aborted must fail over to next model (not throw Stopped by user)
  const ctrl = new AbortController();
  const aiRes = await bg.callAI({
    geminiApiKey: 'test-key',
    providerMode: 'gemini',
    systemPrompt: 'sys',
    userMessage: 'usr',
    signal: ctrl.signal,
    quiet: true
  });
  assert.equal(aiRes.data.outcome, 'applied');

  // 2. Feed loop skips LoginCo (j1) and completes GoodCo (j2)
  await bg.runJobhuntFeedLoop({
    limit: 5,
    directOnly: true,
    prompt: '',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com' },
    qaMemory: [],
    config: { geminiApiKey: 'test-key', stepDelay: 1 }
  });
  assert.equal(recorded.length, 2);
  assert.equal(recorded[0].job_id, 'j1');
  assert.equal(recorded[0].result, 'needs_you');
  assert.equal(recorded[1].job_id, 'j2');
  assert.equal(recorded[1].result, 'applied');
});

test('Auto-Fill Tab preserves tracked jobId, ignores generic placeholders, sends JD skills, and attaches job-specific DB PDF', async () => {
  const resumeRequests = [];
  const uploaded = [];
  const specificB64 = Buffer.from('%PDF-1.4\nHuronSpecific').toString('base64');
  let aiCall = 0;

  const { bg } = loadBackground(
    async (url) => {
      const u = new URL(String(url));
      if (u.pathname === '/api/resume') {
        resumeRequests.push(Object.fromEntries(u.searchParams.entries()));
        return {
          ok: true,
          status: 200,
          async json() {
            return {
              filename: 'Manthanraj_Patil_Huron_Associate-Consultant-Analytics_Resume.pdf',
              mimeType: 'application/pdf',
              base64: specificB64,
              kind: 'tailored',
              match_reason: 'Matched job_id (Huron: Associate Consultant -Analytics)'
            };
          }
        };
      }
      if (u.pathname.includes('/api/linkedin/')) {
        return { ok: false, status: 404, async json() { return null; } };
      }
      aiCall++;
      const resJson = aiCall === 1
        ? { thought: 'Upload resume', actions: [{ type: 'upload_resume', ref: 1, question: 'Resume' }], isDone: false }
        : { thought: 'Done', actions: [], isDone: true, outcome: 'needs_you', reason: 'Ready for review' };
      return {
        ok: true,
        status: 200,
        async json() {
          return { candidates: [{ content: { parts: [{ text: JSON.stringify(resJson) }] } }] };
        }
      };
    },
    {
      tabs: [{ id: 77, url: 'https://careers.huronconsultinggroup.com/apply/form', title: 'Apply', active: true, status: 'complete', windowId: 1 }],
      onTabMessage: async (_tabId, msg) => {
        if (msg.type === 'GET_PAGE_STATE') {
          return {
            url: 'https://careers.huronconsultinggroup.com/apply/form',
            title: 'Apply',
            pageType: 'application_form',
            visibleSummary: 'First Name Last Name Email Phone Attach Resume',
            elements: [{ ref: 1, type: 'file', q: 'Resume', resumeInput: true }],
            alerts: [],
            confirmationSignals: [],
            crossOriginIframes: []
          };
        }
        if (msg.type === 'GET_JOB_DETAILS') {
          return {
            company: 'Hiring Team',
            title: 'Analyst / Growth Role',
            description: 'Huron Associate Consultant Analytics requires SQL, Power BI, and Python.'
          };
        }
        if (msg.type === 'PERFORM_ACTION') {
          if (msg.action.type === 'upload_resume') uploaded.push(msg.action.resume);
          return { success: true };
        }
        return { ok: true };
      }
    }
  );

  // Prior job listing tab stored jobId + company + role before user navigated to /apply/form
  await bg.setTrackedAppTab(77, {
    jobId: '0fd2b99fde92b172',
    company: 'Huron',
    role: 'Associate Consultant -Analytics',
    url: 'https://careers.huronconsultinggroup.com/jobs/123',
    description: 'SQL, Power BI, Python analytics consulting'
  });

  await bg.runJobAgentLoop({
    prompt: 'Fill form and attach resume',
    userProfile: { firstName: 'Manthanraj', lastName: 'Patil', email: 'patilmanthanraje@gmail.com' },
    qaMemory: [],
    config: { geminiApiKey: 'test-key', maxSteps: 3, stepDelay: 1 },
    targetTabId: 77
  });

  assert.equal(resumeRequests.length, 1);
  assert.equal(resumeRequests[0].job_id, '0fd2b99fde92b172');
  assert.equal(resumeRequests[0].company, 'Huron');
  assert.equal(resumeRequests[0].role, 'Associate Consultant -Analytics');
  assert.match(resumeRequests[0].skills, /SQL, Power BI/);
  assert.equal(uploaded.length, 1);
  assert.equal(uploaded[0].filename, 'Manthanraj_Patil_Huron_Associate-Consultant-Analytics_Resume.pdf');
});
