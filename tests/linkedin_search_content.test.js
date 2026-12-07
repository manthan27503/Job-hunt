const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const CONTENT_PATH = path.join(__dirname, '..', 'linkedin-search-agent', 'content.js');

class FakeNode {
  constructor(options = {}) {
    this.innerText = options.innerText || '';
    this.textContent = options.textContent == null ? this.innerText : options.textContent;
    this.isConnected = options.isConnected !== false;
    this.queries = options.queries || {};
    this.attributes = options.attributes || {};
    this.parentElement = options.parentElement || null;
    this.tagName = options.tagName || 'DIV';
    this.clicks = 0;
    this.onClick = options.onClick || null;
  }
  querySelectorAll(selector) { return this.queries[selector] || []; }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  getAttribute(name) { return Object.prototype.hasOwnProperty.call(this.attributes, name) ? this.attributes[name] : null; }
  getBoundingClientRect() { return { width: 300, height: 80, top: 0, left: 0 }; }
  matches() { return false; }
  closest() { return null; }
  contains(other) { return other === this; }
  click() { this.clicks += 1; if (this.onClick) this.onClick(); }
  focus() {}
  scrollIntoView() {}
}

function makeHarness() {
  const storage = {};
  const location = {
    href: 'https://www.linkedin.com/jobs/search/',
    origin: 'https://www.linkedin.com',
    assign(value) { this.href = value; },
  };
  const body = new FakeNode();
  const document = {
    body,
    queryCalls: 0,
    root: null,
    querySelector(selector) {
      this.queryCalls += 1;
      if (selector === '.jobs-search__job-details--container') return this.root;
      return null;
    },
    querySelectorAll() { return []; },
  };
  const window = {
    location,
    innerWidth: 1400,
    innerHeight: 900,
    getComputedStyle() { return { display: 'block', visibility: 'visible', opacity: '1', overflowY: 'auto' }; },
    addEventListener() {},
    removeEventListener() {},
    scrollBy() {},
  };
  let clock = 0;
  class FakeDate extends Date {
    constructor(...args) { super(...(args.length ? args : [clock])); }
    static now() { clock += 100; return clock; }
  }
  const harness = {
    syncResponse: { ok: true, data: {} },
    storage,
    document,
    window,
    location,
  };
  const chrome = {
    storage: {
      local: {
        async get(keys) {
          if (typeof keys === 'string') return { [keys]: storage[keys] };
          if (Array.isArray(keys)) return Object.fromEntries(keys.map((key) => [key, storage[key]]));
          return { ...storage };
        },
        async set(values) { Object.assign(storage, values); },
        async remove(keys) { for (const key of Array.isArray(keys) ? keys : [keys]) delete storage[key]; },
      },
    },
    runtime: {
      onMessage: { addListener() {} },
      sendMessage(message, callback) {
        const response = message && message.type === 'SYNC_JOBS' ? harness.syncResponse : { ok: true };
        if (callback) { queueMicrotask(() => callback(response)); return undefined; }
        return Promise.resolve(response);
      },
      lastError: null,
    },
  };
  const context = {
    window,
    document,
    location,
    chrome,
    crypto: webcrypto,
    TextEncoder,
    URL,
    URLSearchParams,
    Date: FakeDate,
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
    PointerEvent: class PointerEvent {},
    MouseEvent: class MouseEvent {},
    setTimeout(fn) { fn(); return 0; },
    clearTimeout() {},
    queueMicrotask,
    console,
  };
  vm.createContext(context);
  let source = fs.readFileSync(CONTENT_PATH, 'utf8');
  source = source.replace(/\}\)\(\);\s*$/, `
    window.__liTest = {
      parseDescription,
      waitForDetail,
      resumeSearch,
      rememberVisibleCards: typeof rememberVisibleCards === 'function' ? rememberVisibleCards : null,
      get scanState() { return scanState; },
    };
  })();`);
  vm.runInContext(source, context, { filename: CONTENT_PATH });
  harness.api = window.__liTest;
  return harness;
}

function descriptionFixture({ expanded = false } = {}) {
  const short = `About the job\n${'Visible responsibility. '.repeat(15)}`;
  const full = `${short}\n${'Complete qualification. '.repeat(15)}\nTAIL_MARKER_COMPLETE_DESCRIPTION`;
  const desc = new FakeNode({ innerText: expanded ? short : full, textContent: expanded ? short : full });
  const button = new FakeNode({ innerText: expanded ? '…more' : '', tagName: 'BUTTON' });
  const container = new FakeNode({ parentElement: null });
  const root = new FakeNode();
  container.parentElement = root;
  desc.parentElement = container;
  button.parentElement = container;
  const buttonsSelector = "button, a[role='button'], span[role='button'], [role='button']";
  root.queries['#job-details'] = [desc];
  container.queries[buttonsSelector] = expanded ? [button] : [];
  root.queries[buttonsSelector] = expanded ? [button] : [];
  if (expanded) {
    button.onClick = () => { desc.innerText = full; desc.textContent = full; };
  }
  return { root, desc, button, short, full };
}

test('description uses the complete textContent even when visible text is long', async () => {
  const h = makeHarness();
  const { root, short } = descriptionFixture();
  // Force a collapsed innerText with no ellipsis; textContent still has the posting.
  const desc = root.queries['#job-details'][0];
  desc.innerText = desc.innerText.slice(0, 360);
  const value = await h.api.parseDescription(root);
  assert.ok(value.length > short.length);
  assert.match(value, /Complete qualification/);
  assert.match(value, /TAIL_MARKER_COMPLETE_DESCRIPTION/);
});

test('description expands a sibling ellipsis-more control', async () => {
  const h = makeHarness();
  const { root, button } = descriptionFixture({ expanded: true });
  const value = await h.api.parseDescription(root);
  assert.equal(button.clicks, 1);
  assert.match(value, /Complete qualification/);
  assert.match(value, /TAIL_MARKER_COMPLETE_DESCRIPTION/);
});

test('a changed currentJobId does not validate a stale titled detail pane', async () => {
  const h = makeHarness();
  h.location.href = 'https://www.linkedin.com/jobs/search/?currentJobId=123456';
  const title = new FakeNode({ innerText: 'Previous vacancy title' });
  const desc = new FakeNode({ innerText: 'Previous vacancy description that is certainly long enough to be accepted.' });
  const root = new FakeNode();
  root.queries['.job-details-jobs-unified-top-card__job-title h1'] = [title];
  root.queries['h1, .job-details-jobs-unified-top-card__job-title, .jobs-unified-top-card__job-title'] = [title];
  root.queries['#job-details'] = [desc];
  title.parentElement = root;
  h.document.root = root;
  const card = new FakeNode({
    innerText: 'Current data analyst\nCurrent company\nBengaluru, India',
    attributes: { 'data-occludable-job-id': '123456' },
  });
  const result = await h.api.waitForDetail(card, 300);
  assert.equal(result.matched, false);
});

test('card discovery retains virtualized cards and their fallback snapshots', () => {
  const h = makeHarness();
  assert.equal(typeof h.api.rememberVisibleCards, 'function');
  const found = new Map();
  const first = new FakeNode({ innerText: 'Data Analyst\nAcme\nIndia', attributes: { 'data-occludable-job-id': '123456' } });
  const second = new FakeNode({ innerText: 'BI Analyst\nBeta\nIndia', attributes: { 'data-occludable-job-id': '223456' } });
  h.api.rememberVisibleCards(found, [first, second]);
  first.isConnected = false;
  const third = new FakeNode({ innerText: 'Product Analyst\nGamma\nIndia', attributes: { 'data-occludable-job-id': '323456' } });
  h.api.rememberVisibleCards(found, [second, third]);
  assert.equal(found.size, 3);
  assert.equal(found.get('id:123456').fallback.title, 'Data Analyst');
  assert.equal(found.get('id:123456').element, first);
});

test('resume during syncing does not harvest again and restores counters', async () => {
  const h = makeHarness();
  const job = { jobId: '123456', title: 'Data Analyst', company: 'Acme', description: 'Complete posting' };
  h.storage.liSearchState = {
    running: true, phase: 'syncing', queries: ['data analyst'], currentIndex: 0,
    accumulated: [job], options: { saveMode: 'preview' }, serial: 1,
  };
  h.storage.liSearchScanState = { running: true, phase: 'syncing', scanned: 7, external: 4, easyApply: 2, unknown: 1, serial: 1 };
  h.document.queryCalls = 0;
  assert.equal(await h.api.resumeSearch(), true);
  assert.equal(h.document.queryCalls, 0);
  assert.equal(h.storage.liSearchPreview.length, 1);
  assert.equal(h.api.scanState.scanned, 7);
  assert.equal(h.api.scanState.external, 4);
});

test('automatic saves retain duplicate and rejected outcomes', async () => {
  const h = makeHarness();
  const jobs = [
    { jobId: '123456', title: 'Data Analyst', company: 'Acme', description: 'Duplicate posting' },
    { jobId: '223456', title: 'Training Analyst', company: 'Bad Training', description: 'Rejected posting' },
  ];
  h.storage.liSearchState = {
    running: true, phase: 'syncing', queries: ['data analyst'], currentIndex: 0,
    accumulated: jobs, options: { saveMode: 'auto' }, serial: 1,
  };
  h.storage.liSearchScanState = { running: true, phase: 'syncing', scanned: 2, serial: 1 };
  h.syncResponse = {
    ok: true,
    data: {
      added: 0, duplicates: 1, rejected: 1, kept: 1, total_in_store: 1,
      results: [{ status: 'duplicate', jobId: '123456' }, { status: 'rejected', jobId: '223456' }],
      reports_changed: ['REPORT-latest.html'],
    },
  };
  assert.equal(await h.api.resumeSearch(), true);
  assert.equal(h.api.scanState.duplicates, 1);
  assert.equal(h.api.scanState.filtered, 1);
  assert.equal(h.api.scanState.results.length, 2);
  assert.equal(h.api.scanState.lastSync.totalInStore, 1);
  assert.equal(h.storage.liSearchPreview, undefined);
});

test('a failed automatic save preserves jobs for explicit retry', async () => {
  const h = makeHarness();
  const job = { jobId: '123456', title: 'Data Analyst', company: 'Acme', description: 'Complete posting' };
  h.storage.liSearchState = {
    running: true, phase: 'syncing', queries: ['data analyst'], currentIndex: 0,
    accumulated: [job], options: { saveMode: 'auto' }, serial: 1,
  };
  h.storage.liSearchScanState = { running: true, phase: 'syncing', scanned: 1, serial: 1 };
  h.syncResponse = { ok: false, error: 'receiver offline' };
  assert.equal(await h.api.resumeSearch(), true);
  assert.equal(h.storage.liSearchPreview.length, 1);
  assert.match(h.api.scanState.syncError, /receiver offline/);
});
