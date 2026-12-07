const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const BACKGROUND_PATH = path.join(__dirname, '..', 'linkedin-search-agent', 'background.js');

function makeBackground(fetchImpl) {
  const context = {
    chrome: {
      storage: { local: { async get() { return {}; } } },
      runtime: { onMessage: { addListener() {} } },
      tabs: { onRemoved: { addListener() {} }, query() {}, sendMessage() {} },
      scripting: { executeScript() {} },
    },
    fetch: fetchImpl,
    AbortController,
    URL,
    URLSearchParams,
    Promise,
    setTimeout,
    clearTimeout,
    console,
  };
  vm.createContext(context);
  const source = `${fs.readFileSync(BACKGROUND_PATH, 'utf8')}\n;globalThis.__bgTest = { syncJobsInBatches: typeof syncJobsInBatches === 'function' ? syncJobsInBatches : null };`;
  vm.runInContext(source, context, { filename: BACKGROUND_PATH });
  return context.__bgTest;
}

function response(data, ok = true, status = 200) {
  return { ok, status: ok ? status : status, async text() { return JSON.stringify(data); } };
}

test('automatic and preview saves batch every job within the receiver limit', async () => {
  const sizes = [];
  const api = makeBackground(async (_url, options) => {
    const payload = JSON.parse(options.body);
    sizes.push(payload.jobs.length);
    return response({
      ok: true, dry_run: false, added: payload.jobs.length, duplicates: 0,
      rejected: 0, kept: payload.jobs.length, easy_apply: 0,
      total_in_store: payload.jobs.length, results: payload.jobs.map((job) => ({ status: 'added', jobId: job.jobId })),
      reports_changed: ['REPORT-latest.html'], truncated: false, truncated_count: 0,
    });
  });
  assert.equal(typeof api.syncJobsInBatches, 'function');
  const jobs = Array.from({ length: 450 }, (_, index) => ({ jobId: String(100000 + index) }));
  const result = await api.syncJobsInBatches({ source: 'linkedin_search', jobs });
  assert.deepEqual(sizes, [200, 200, 50]);
  assert.equal(result.ok, true);
  assert.equal(result.data.added, 450);
  assert.equal(result.data.results.length, 450);
  assert.equal(result.data.batches, 3);
  assert.equal(result.data.truncated, false);
});

test('a failed later batch reports an error so the full payload remains retryable', async () => {
  let calls = 0;
  const api = makeBackground(async (_url, options) => {
    calls += 1;
    const payload = JSON.parse(options.body);
    if (calls === 2) return response({ error: 'temporary receiver failure' }, false, 500);
    return response({ ok: true, added: payload.jobs.length, duplicates: 0, rejected: 0, kept: payload.jobs.length, results: [] });
  });
  const jobs = Array.from({ length: 250 }, (_, index) => ({ jobId: String(100000 + index) }));
  const result = await api.syncJobsInBatches({ source: 'linkedin_search', jobs });
  assert.equal(calls, 2);
  assert.equal(result.ok, false);
  assert.match(result.error, /temporary receiver failure/);
  assert.equal(result.data.added, 200);
});
