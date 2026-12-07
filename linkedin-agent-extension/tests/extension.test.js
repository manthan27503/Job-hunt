const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { webcrypto } = require("node:crypto");

const extensionRoot = path.resolve(__dirname, "..");
const contentSource = fs.readFileSync(path.join(extensionRoot, "content.js"), "utf8");
const backgroundSource = fs.readFileSync(path.join(extensionRoot, "background.js"), "utf8");

class FakeEvent {
  constructor(type, options = {}) {
    this.type = type;
    Object.assign(this, options);
  }
}

function makeElement(options = {}) {
  const attrs = { ...(options.attrs || {}) };
  const element = {
    tagName: options.tagName || "BUTTON",
    innerText: options.innerText || "",
    textContent: options.textContent || options.innerText || "",
    className: options.className || "",
    disabled: Boolean(options.disabled),
    isConnected: options.isConnected !== false,
    style: {},
    rect: options.rect || { width: 120, height: 32, left: 0, top: 0 },
    getBoundingClientRect() { return this.rect; },
    required: Boolean(options.required),
    placeholder: options.placeholder || "",
    id: options.id || "",
    name: options.name || "",
    type: options.type || "",
    value: options.value || "",
    checked: Boolean(options.checked),
    selectedIndex: options.selectedIndex ?? 0,
    options: options.options || [],
    children: options.children || [],
    parentElement: options.parentElement || null,
    closest: options.closest || (() => null),
    querySelector: options.querySelector || (() => null),
    querySelectorAll: options.querySelectorAll || (() => []),
    scrollIntoView() {},
    focus() {},
    dispatchEvent: options.dispatchEvent || (() => {}),
    addEventListener() {},
    removeEventListener() {},
    getRootNode() { return null; },
    getAttribute(name) { return attrs[name] ?? null; },
    setAttribute(name, value) { attrs[name] = String(value); },
    removeAttribute(name) { delete attrs[name]; },
    onClick: options.onClick || null,
    matches(selector) {
      if (options.matches) return options.matches(selector);
      if (selector === "a[href]" && this.tagName === "A" && attrs.href !== undefined) return true;
      if (selector.includes("data-control-name=\"discard_application_confirm_btn\"")) {
        return attrs["data-control-name"] === "discard_application_confirm_btn";
      }
      return false;
    },
    click() {
      if (this.onClick) this.onClick();
    },
  };
  element.ownerDocument = options.ownerDocument || null;
  return element;
}

function createContentHarness() {
  const location = {
    href: "https://www.linkedin.com/jobs/search/?keywords=analyst",
    origin: "https://www.linkedin.com",
    pathname: "/jobs/search/",
    assign(nextUrl) { this.href = nextUrl; },
  };
  const window = {
    innerHeight: 800,
    innerWidth: 1280,
    scrollY: 0,
    location,
    addEventListener() {},
    removeEventListener() {},
    scrollTo() {},
    scrollBy() {},
    getComputedStyle() {
      return { display: "block", visibility: "visible", opacity: "1", overflowY: "hidden" };
    },
  };
  window.window = window;
  const document = {
    body: {
      innerText: "",
      scrollHeight: 800,
      clientHeight: 800,
      scrollTop: 0,
      click() {},
    },
    documentElement: { scrollTop: 0, scrollHeight: 800 },
    scrollingElement: { scrollTop: 0, scrollHeight: 800 },
    defaultView: window,
    querySelectorAll() { return []; },
    querySelector() { return null; },
    addEventListener() {},
    removeEventListener() {},
  };
  window.document = document;
  const context = {
    window,
    document,
    location,
    ShadowRoot: class ShadowRoot {},
    chrome: {
      runtime: {
        sendMessage: async () => ({ ok: false }),
        onMessage: { addListener() {} },
      },
    },
    console,
    crypto: webcrypto,
    TextEncoder,
    Uint8Array,
    URL,
    URLSearchParams,
    PointerEvent: FakeEvent,
    MouseEvent: FakeEvent,
    KeyboardEvent: FakeEvent,
    Event: FakeEvent,
    CSS: { escape: (value) => value },
    setTimeout: () => 0,
    clearTimeout() {},
    Math,
    Date,
  };
  vm.createContext(context);
  const injection = `
    globalThis.__jobhuntTest = {
      detectApply,
      getDetailRoot,
      findEasyApplyButton,
      findActiveEasyApplyContainer,
      queryAllDeep,
      waitForDetail,
      parseDetail,
      detailTitle,
      topCard,
      expandDescription,
      cleanDescriptionText,
      sanitizeJobForMessaging,
      processSingleJobCandidate,
      findNextPageButton,
      loadCards,
      promoteToCardContainer,
      clickCard,
      findListRoot,
      isAlreadyAppliedInRightPane,
      isSupportedListingUrl,
      checkLinkedInSubmitConfirmation,
      attachResumePdfIfPresent,
      handleLinkedInEasyApplyModal,
      fillAndSolveLinkedInStep,
      runUnifiedPage,
      applyToCurrentJob,
      evaluateJobExperience,
      evaluateAnalystResponsibilities,
      buildSearchUrl,
      setHooks(hooks) {
        for (const [name, value] of Object.entries(hooks)) {
          eval(name + " = value");
        }
      }
    };
  `;
  const marker = "})();";
  const index = contentSource.lastIndexOf(marker);
  assert.notEqual(index, -1);
  const source = contentSource.slice(0, index) + injection + contentSource.slice(index);
  vm.runInContext(source, context, { filename: "content.js" });
  return { context, api: context.__jobhuntTest, document, window };
}

function makeApplyScope(nodes) {
  return {
    getAttribute() { return null; },
    querySelectorAll(selector) {
      if (selector === "button, a, [role='button']") return nodes;
      if (selector === "a[href]") return nodes.filter((node) => node.tagName === "A");
      return [];
    },
  };
}

test("detectApply keeps generic Apply external and explicit Easy Apply internal", () => {
  const { api } = createContentHarness();
  const external = makeElement({ className: "jobs-apply-button", innerText: "Apply" });
  assert.equal(api.detectApply(makeApplyScope([external]), null).method, "confirmed_external");

  const externalLink = makeElement({
    tagName: "A",
    className: "jobs-apply-button",
    innerText: "Apply",
    attrs: { href: "https://jobs.example.com/apply/123" },
  });
  assert.deepEqual(
    api.detectApply(makeApplyScope([externalLink]), null).externalUrl,
    "https://jobs.example.com/apply/123"
  );

  const easyApply = makeElement({ className: "jobs-apply-button", innerText: "Easy Apply" });
  assert.equal(api.detectApply(makeApplyScope([easyApply]), null).method, "easy_apply");
});

test("findNextPageButton selects Next instead of another numbered page", () => {
  const { api } = createContentHarness();
  const wrongPage = makeElement({ innerText: "2", attrs: { "aria-label": "Page 2" } });
  const nextPage = makeElement({
    innerText: "Next",
    className: "artdeco-pagination__button--next",
    attrs: { "aria-label": "Next" },
  });
  const nodes = [wrongPage, nextPage];
  const matches = (node, selectorList) => selectorList.split(",").some((raw) => {
    const selector = raw.trim();
    if (selector === 'button[aria-label="View next page"]') return node.getAttribute("aria-label") === "View next page";
    if (selector === 'button[aria-label="Next"]') return node.getAttribute("aria-label") === "Next";
    if (selector.includes('button[aria-label*="Page"')) return /page/i.test(node.getAttribute("aria-label") || "");
    if (selector.includes("artdeco-pagination__button--next")) return node.className.includes("artdeco-pagination__button--next");
    if (selector.includes('button[aria-label*="next"')) return /next/i.test(node.getAttribute("aria-label") || "");
    return false;
  });
  api.setHooks({
    queryAllDeep: (selector) => selector.includes("aria-label") ? nodes.filter((node) => matches(node, selector)) : [],
  });
  assert.equal(api.findNextPageButton(), nextPage);
});

test("loadCards allows delayed hydration before declaring noScrollPossible", async () => {
  const { api } = createContentHarness();
  let cards = [
    { key: "id:1", id: "1" },
    { key: "id:2", id: "2" },
  ];
  let collectionCalls = 0;
  let sleeps = 0;
  api.setHooks({
    isCancelled: () => false,
    isSingleJobView: () => false,
    isSupportedListingUrl: () => true,
    findNextPageButton: () => null,
    findSeeMoreJobs: () => null,
    findScrollableListContainer: () => null,
    findListRoot: () => ({ querySelectorAll: () => [] }),
    cancellableSleep: async () => { sleeps++; return true; },
    collectCards: () => cards,
    rememberVisibleCards: (found, current) => {
      collectionCalls++;
      if (collectionCalls >= 10) {
        cards = [
          { key: "id:1", id: "1" },
          { key: "id:2", id: "2" },
          { key: "id:3", id: "3" },
          { key: "id:4", id: "4" },
          { key: "id:5", id: "5" },
        ];
      }
      for (const card of cards) {
        found.set(card.key, { key: card.key, id: card.id, element: card, fallback: {} });
      }
      return found;
    },
  });

  const result = await api.loadCards(5, 1, async () => {}, new Set(["id:existing"]));
  assert.equal(result.completionReason, "maxJobsReached");
  assert.equal(result.length, 5);
  assert.ok(sleeps >= 5, `expected hydration retries, got ${sleeps}`);
});

test("optional unresolved controls do not block Easy Apply", async () => {
  const { api } = createContentHarness();
  const optionalSelect = makeElement({
    tagName: "SELECT",
    placeholder: "Optional preference",
    options: [{ text: "Select an option", value: "" }, { text: "Yes", value: "yes" }],
  });
  api.setHooks({
    isCancelled: () => false,
    attachResumePdfIfPresent: async () => ({ filename: "" }),
    safeSendMessage: async () => ({ answers: {} }),
    queryAllDeep: (selector) => selector === "select" ? [optionalSelect] : [],
  });

  const result = await api.fillAndSolveLinkedInStep({}, "Analyst", "Example", {}, [], () => {});
  assert.equal(result.unresolvedLabels.length, 0);

  optionalSelect.required = true;
  const requiredResult = await api.fillAndSolveLinkedInStep({}, "Analyst", "Example", {}, [], () => {});
  assert.equal(requiredResult.unresolvedLabels.length, 1);
  assert.equal(requiredResult.unresolvedLabels[0], "Optional preference");
});

test("modal disappearance alone is not an Easy Apply success confirmation", async () => {
  const { api, context } = createContentHarness();
  let fakeNow = 1000;
  context.Date = class extends Date {
    static now() { return fakeNow; }
  };
  let submitted = false;
  const modal = makeElement({ tagName: "DIV", innerText: "Easy Apply" });
  const submit = makeElement({ innerText: "Submit application" });
  submit.onClick = () => {
    submitted = true;
    modal.rect = { width: 0, height: 0, left: 0, top: 0 };
  };
  const openButton = makeElement({ innerText: "Easy Apply" });
  api.setHooks({
    isCancelled: () => false,
    findEasyApplyButton: () => openButton,
    findActiveEasyApplyContainer: () => submitted ? null : { type: "modal", el: modal },
    dismissForeignModals: () => {},
    fillAndSolveLinkedInStep: async () => ({ errMsgs: [], unresolvedLabels: [], attachedResume: "" }),
    checkLinkedInSubmitConfirmation: () => false,
    closeAndDiscardEasyApplyModal: async () => true,
    cancellableSleep: async (ms) => { fakeNow += Math.max(ms, 400); return true; },
    queryAllDeep: (selector) => {
      if (selector === '[data-live-test-easy-apply-submit-button]') return [submit];
      return [];
    },
  });

  const result = await api.handleLinkedInEasyApplyModal(
    { autoSubmit: true }, {}, [], "Analyst", "Example", () => {}, true, false, "", "", null
  );
  assert.equal(result.status, "COULDNT");
  assert.notEqual(result.status, "APPLIED");
});

function createBackgroundHarness() {
  const data = { pendingLiSyncs: [] };
  let storageGate = null;
  let messageListener = null;
  const context = {
    console,
    URL,
    URLSearchParams,
    AbortController,
    fetch: async () => { throw new Error("Unexpected fetch"); },
    setTimeout,
    clearTimeout,
    chrome: {
      storage: {
        local: {
          async get(keys) {
            if (storageGate) await storageGate;
            if (typeof keys === "string") return { [keys]: data[keys] };
            const result = {};
            for (const key of keys) result[key] = data[key];
            return result;
          },
          async set(values) { Object.assign(data, values); },
        },
      },
      runtime: {
        sendMessage: async () => ({}),
        onMessage: { addListener(listener) { messageListener = listener; } },
        onInstalled: { addListener() {} },
      },
      tabs: {
        query: async () => [],
        get: async () => null,
        update: async () => ({}),
        sendMessage: async () => ({}),
        onRemoved: { addListener() {} },
        onUpdated: { addListener() {} },
      },
      scripting: { executeScript: async () => [] },
    },
  };
  vm.createContext(context);
  const injection = `
    globalThis.__backgroundTest = {
      flushPendingSyncs,
      saveUnifiedRun,
      setHooks(hooks) {
        for (const [name, value] of Object.entries(hooks)) {
          eval(name + " = value");
        }
      }
    };
  `;
  vm.runInContext(backgroundSource + injection, context, { filename: "background.js" });
  return {
    context,
    data,
    api: context.__backgroundTest,
    dispatch(message, sender = {}) {
      return new Promise((resolve) => {
        const keepOpen = messageListener(message, sender, resolve);
        assert.equal(keepOpen, true);
      });
    },
    gateStorage(promise) { storageGate = promise; },
  };
}

test("concurrent pending-sync flushes send each queued item once", async () => {
  const { api, data } = createBackgroundHarness();
  data.pendingLiSyncs = [{ endpoint: "/api/save_job", payload: { jobId: "123" } }];
  let requests = 0;
  api.setHooks({
    requestReceiver: async () => {
      requests++;
      await new Promise((resolve) => setTimeout(resolve, 20));
      return { ok: true };
    },
  });

  const results = await Promise.all([api.flushPendingSyncs(), api.flushPendingSyncs()]);
  assert.equal(requests, 1);
  assert.deepEqual(results.map((result) => result.flushed), [1, 1]);
  assert.equal(data.pendingLiSyncs.length, 0);
});

test("a second START_UNIFIED_RUN cannot enter while the first start is pending", async () => {
  const harness = createBackgroundHarness();
  let releaseStorage;
  harness.gateStorage(new Promise((resolve) => { releaseStorage = resolve; }));
  const first = harness.dispatch({
    type: "START_UNIFIED_RUN",
    queries: ["analyst"],
    config: { mode: "current_page" },
  });
  const second = await harness.dispatch({
    type: "START_UNIFIED_RUN",
    queries: ["analyst"],
    config: { mode: "current_page" },
  });
  assert.equal(second.ok, false);
  assert.match(second.error, /already in progress/i);
  releaseStorage();
  const firstResult = await first;
  assert.equal(firstResult.ok, false);
  assert.match(firstResult.error, /No LinkedIn Jobs tab/i);
});

test("buildSearchUrl adds Easy Apply and entry-level filters", () => {
  const { api } = createContentHarness();
  const url = api.buildSearchUrl("analyst", { easyApplyOnly: true, entryLevelOnly: true });
  const params = new URL(url).searchParams;
  assert.equal(params.get("f_AL"), "true");
  assert.equal(params.get("f_E"), "1,2");
  const plain = api.buildSearchUrl("analyst", {});
  assert.equal(new URL(plain).searchParams.get("f_AL"), null);
});

test("evaluateJobExperience rejects senior titles and multi-year requirements", () => {
  const { api } = createContentHarness();
  assert.equal(api.evaluateJobExperience("Senior Analyst", "", "").eligible, false);
  assert.equal(api.evaluateJobExperience("Analyst", "", "Requires 3+ years experience").eligible, false);
  assert.equal(api.evaluateJobExperience("Analyst", "", "Experience: 2-4 years").eligible, false);
  assert.equal(api.evaluateJobExperience("Analyst", "", "Minimum 2 years required").eligible, false);
  assert.equal(api.evaluateJobExperience("Analyst", "", "0-1 years experience preferred").eligible, true);
  assert.equal(api.evaluateJobExperience("Analyst", "", "Entry level role").eligible, true);
});

test("evaluateAnalystResponsibilities requires multiple signals", () => {
  const { api } = createContentHarness();
  assert.equal(api.evaluateAnalystResponsibilities("").unknown, true);
  assert.equal(api.evaluateAnalystResponsibilities("Short").unknown, true);
  const rich = "Build SQL dashboards and reporting for stakeholders. Analyze KPIs and deliver insights using Excel and Power BI to support business requirements and data analysis across teams.";
  assert.equal(api.evaluateAnalystResponsibilities(rich).eligible, true);
  const thin = "Manage social media accounts and create content calendars for brand engagement across platforms with creative writing and community management skills.";
  assert.equal(api.evaluateAnalystResponsibilities(thin).eligible, false);
});

test("waitForDetail and parseDetail extract description when URL currentJobId lags behind right pane", async () => {
  const { api, window } = createContentHarness();
  window.location.href = "https://www.linkedin.com/jobs/search/?currentJobId=1111111";

  const card = makeElement({
    tagName: "LI",
    attrs: { "data-occludable-job-id": "2222222" },
    innerText: "Junior Data Analyst\nAcme Analytics\nBengaluru, India",
  });
  const titleEl = makeElement({ tagName: "H1", innerText: "Junior Data Analyst" });
  const compEl = makeElement({ tagName: "A", innerText: "Acme Analytics", attrs: { href: "https://www.linkedin.com/company/acme/" } });
  const descEl = makeElement({
    tagName: "DIV",
    id: "job-details",
    innerText: "Analyze product metrics using SQL and Excel, build dashboards in Power BI, and collaborate with stakeholders on business insights.",
  });
  const eaBtn = makeElement({ tagName: "A", innerText: "Easy Apply", attrs: { href: "https://www.linkedin.com/jobs/view/2222222/?openSDUIApplyFlow=true" } });
  const topEl = {
    isConnected: true,
    innerText: "Junior Data Analyst\nAcme Analytics\nBengaluru, India",
    querySelectorAll(selector) {
      if (selector.includes("h1")) return [titleEl];
      if (selector.includes("company")) return [compEl];
      return [];
    },
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    },
  };
  const rootEl = {
    isConnected: true,
    innerText: `${topEl.innerText}\n${descEl.innerText}`,
    getAttribute() { return null; },
    querySelectorAll(selector) {
      if (selector === "button, a, [role='button']" || selector === "button, [role='button'], a.jobs-apply-button, a[href*=\"openSDUIApplyFlow\"], a[aria-label*=\"Easy Apply\" i], [data-view-name=\"job-apply-button\"]") return [eaBtn];
      if (selector.includes("#job-details")) return [descEl];
      if (selector.includes("h1")) return [titleEl];
      if (selector.includes("company")) return [compEl];
      if (selector.includes("top-card")) return [topEl];
      return [];
    },
    querySelector(selector) {
      return this.querySelectorAll(selector)[0] || null;
    },
  };

  api.setHooks({
    isCancelled: () => false,
    cancellableSleep: async () => true,
    getDetailRoot: () => rootEl,
    topCard: () => topEl,
    expandDescription: async () => {},
  });

  const waitRes = await api.waitForDetail(card, 2000, null, "Previous Job");
  assert.equal(waitRes.matched, true);
  const parsed = await api.parseDetail(waitRes.root, card, waitRes.matched, { title: "Junior Data Analyst", company: "Acme Analytics" }, null);
  assert.equal(parsed.easy_apply, true);
  assert.ok(parsed.description.length >= 80);
});

test("findEasyApplyButton skips search filter pills and accepts SDUI Easy Apply links", () => {
  const { api } = createContentHarness();
  const filterPill = makeElement({
    tagName: "BUTTON",
    innerText: "Easy Apply",
    attrs: { "aria-label": "Easy Apply filter." },
    rect: { width: 90, height: 32, left: 500, top: 80 },
  });
  const sduiApplyLink = makeElement({
    tagName: "A",
    innerText: "Easy Apply",
    attrs: {
      href: "https://www.linkedin.com/jobs/view/3333333/?openSDUIApplyFlow=true",
      "aria-label": "Easy Apply to Junior Data Analyst",
    },
    rect: { width: 140, height: 40, left: 600, top: 200 },
  });
  api.setHooks({
    getDetailRoot: () => null,
    isSingleJobView: () => false,
    queryAllDeep: () => [filterPill, sduiApplyLink],
  });
  assert.equal(api.findEasyApplyButton(), sduiApplyLink);
});

test("queryAllDeep inspects iframe contentDocument and detects Easy Apply iframe container", () => {
  const { api } = createContentHarness();
  const innerBtn = makeElement({ tagName: "BUTTON", innerText: "Next" });
  const iframeDoc = {
    querySelectorAll(selector) {
      if (selector.includes("button")) return [innerBtn];
      return [];
    },
  };
  const iframeEl = makeElement({ tagName: "IFRAME", attrs: { src: "https://www.linkedin.com/easyApply/form" } });
  iframeEl.contentDocument = iframeDoc;

  const found = api.queryAllDeep("button", iframeEl);
  assert.equal(found.length, 1);
  assert.equal(found[0], innerBtn);

  api.setHooks({
    queryAllDeep: (selector, root) => {
      if (selector.includes('iframe[src*="easyApply"]')) return [iframeEl];
      if (root === iframeEl) return [innerBtn];
      return [];
    },
  });
  const container = api.findActiveEasyApplyContainer();
  assert.equal(container?.type, "iframe");
  assert.equal(container?.el, iframeEl);
});

test("processSingleJobCandidate counts already-applied jobs first and submits Easy Apply without forced analyst gate", async () => {
  const { api } = createContentHarness();
  const recorded = [];
  let modalCalls = 0;
  api.setHooks({
    isAlreadyAppliedInRightPane: () => true,
    safeSendMessage: async (msg) => {
      recorded.push(msg);
      return { ok: true, data: {} };
    },
  });

  const statsAppliedBefore = { scanned: 1, skipped: 0, applied: 0, newApplied: 0, alreadyApplied: 0, eligible: 0, review: 0, eaFailed: 0, savedExternal: 0, duplicates: 0, rejected: 0, unknown: 0 };
  await api.processSingleJobCandidate({
    job: { jobId: "1", title: "Analyst", company: "Beta", apply_method: "easy_apply", description: "" },
    config: { easyApplyOnly: true, filterExperience: true, requireAnalystResponsibilities: true },
    userProfile: {},
    qaMemory: [],
    stats: statsAppliedBefore,
    externalBatch: [],
    isBatchMode: true,
    runId: null,
  });
  assert.equal(statsAppliedBefore.alreadyApplied, 1);
  assert.equal(statsAppliedBefore.review, 0);

  api.setHooks({
    isAlreadyAppliedInRightPane: () => false,
    handleLinkedInEasyApplyModal: async () => { modalCalls++; return { status: "APPLIED", resume: "cv.pdf" }; },
    safeSendMessage: async (msg) => {
      recorded.push(msg);
      return { ok: true, data: {} };
    },
  });
  const statsNew = { scanned: 1, skipped: 0, applied: 0, newApplied: 0, alreadyApplied: 0, eligible: 0, review: 0, eaFailed: 0, savedExternal: 0, duplicates: 0, rejected: 0, unknown: 0 };
  await api.processSingleJobCandidate({
    job: { jobId: "2", title: "Operations Associate", company: "Gamma", apply_method: "easy_apply", description: "" },
    config: { easyApplyOnly: true, filterExperience: true, requireAnalystResponsibilities: false, autoSubmit: true },
    userProfile: {},
    qaMemory: [],
    stats: statsNew,
    externalBatch: [],
    isBatchMode: true,
    runId: null,
  });
  assert.equal(modalCalls, 1);
  assert.equal(statsNew.eligible, 1);
  assert.equal(statsNew.newApplied, 1);
  assert.equal(statsNew.review, 0);
});

  test("processSingleJobCandidate persists a review card for every job counted as Needs Review", async () => {
    const { api } = createContentHarness();
    const recorded = [];
    let modalCalls = 0;
    api.setHooks({
      isAlreadyAppliedInRightPane: () => false,
      handleLinkedInEasyApplyModal: async () => { modalCalls++; return { status: "APPLIED", resume: "" }; },
      safeSendMessage: async (msg) => {
        recorded.push(msg);
        return { ok: true, data: {} };
      },
    });

    const baseStats = () => ({ scanned: 0, skipped: 0, applied: 0, newApplied: 0, alreadyApplied: 0, eligible: 0, review: 0, eaFailed: 0, savedExternal: 0, duplicates: 0, rejected: 0, unknown: 0 });
    const reviewCards = () => recorded.filter((m) => m.type === "RECORD_EASY_APPLY_OUTCOME" && m.payload?.issue_kind === "needs_review");

    // Easy Apply job whose JD is too short to verify: counted as review AND saved as an actionable card
    const eaStats = baseStats();
    await api.processSingleJobCandidate({
      job: { jobId: "10", title: "Analyst", company: "Beta", apply_method: "easy_apply", description: "Short JD" },
      config: { easyApplyOnly: true, filterExperience: false, requireAnalystResponsibilities: true },
      userProfile: {}, qaMemory: [], stats: eaStats, externalBatch: [], isBatchMode: true, runId: null,
    });
    assert.equal(eaStats.review, 1);
    assert.equal(modalCalls, 0);
    assert.equal(reviewCards().length, 1);
    assert.equal(reviewCards()[0].payload.status, "NEEDS_YOU");

    // Scan-only mode still saves the review card as dryRun so the counter stays actionable
    const scanStats = baseStats();
    recorded.length = 0;
    await api.processSingleJobCandidate({
      job: { jobId: "11", title: "Analyst", company: "Beta", apply_method: "easy_apply", description: "Short JD" },
      config: { easyApplyOnly: true, filterExperience: false, requireAnalystResponsibilities: true, scanOnly: true },
      userProfile: {}, qaMemory: [], stats: scanStats, externalBatch: [], isBatchMode: true, runId: null,
    });
    assert.equal(scanStats.review, 1);
    assert.equal(reviewCards().length, 1);
    assert.equal(reviewCards()[0].payload.dryRun, true);

    // Non-Easy-Apply job with an unreadable JD is a screening skip, never a phantom review entry
    const extStats = baseStats();
    recorded.length = 0;
    await api.processSingleJobCandidate({
      job: { jobId: "12", title: "Analyst", company: "Beta", apply_method: "confirmed_external", description: "Short JD" },
      config: { easyApplyOnly: false, filterExperience: false, requireAnalystResponsibilities: true },
      userProfile: {}, qaMemory: [], stats: extStats, externalBatch: [], isBatchMode: true, runId: null,
    });
    assert.equal(extStats.review, 0);
    assert.equal(extStats.skipped, 1);
    assert.equal(reviewCards().length, 0);
  });

test("getDetailRoot climbs past About-the-job sub-section to include title and Easy Apply button", () => {
  const { api } = createContentHarness();
  const textBox = makeElement({ tagName: "DIV", attrs: { "data-testid": "expandable-text-box" }, innerText: "Job details here" });
  const aboutHeading = makeElement({ tagName: "H2", innerText: "About the job" });
  const titleEl = makeElement({ tagName: "H1", innerText: "Junior Data Analyst" });
  const applyEl = makeElement({ tagName: "A", innerText: "Easy Apply", attrs: { href: "https://www.linkedin.com/jobs/view/123/?openSDUIApplyFlow=true" } });

  const rightPane = makeElement({ tagName: "DIV", rect: { width: 620, height: 700, left: 520, top: 70 } });
  const aboutSection = makeElement({ tagName: "SECTION", rect: { width: 600, height: 400, left: 520, top: 250 } });
  aboutSection.parentElement = rightPane;
  textBox.parentElement = aboutSection;

  api.setHooks({
    findListRoot: () => null,
    isSingleJobView: () => false,
    queryAllDeep: (selector, root) => {
      if (selector === "[data-testid='expandable-text-box']") return [textBox];
      if (root === aboutSection) {
        if (selector.includes("h1")) return [];
        if (selector.includes("button")) return [];
        return [];
      }
      if (root === rightPane) {
        if (selector.includes("h1")) return [titleEl];
        if (selector.includes("button")) return [applyEl];
        return [];
      }
      return [];
    },
  });

  assert.equal(api.getDetailRoot(), rightPane);
});

test("evaluateJobExperience allows 0-2 years fresher range while rejecting 1-3+ years", () => {
  const { api } = createContentHarness();
  assert.equal(api.evaluateJobExperience("Data Analyst", "", "0-2 years of experience in SQL").eligible, true);
  assert.equal(api.evaluateJobExperience("Data Analyst", "", "1-3 years of experience in SQL").eligible, false);
});

test("background saveUnifiedRun records run summary in liRunHistory", async () => {
  const { api, data } = createBackgroundHarness();
  await api.saveUnifiedRun({
    serial: 4242,
    mode: "auto_roles",
    queries: ["data analyst"],
    phase: "done",
    running: false,
    stats: { scanned: 5, applied: 2, skipped: 3 },
    startedAt: "2026-12-06T05:00:00Z",
    finishedAt: "2026-12-06T05:01:00Z",
  });
  await new Promise((resolve) => setTimeout(resolve, 25));
  assert.equal(Array.isArray(data.liRunHistory), true);
  assert.equal(data.liRunHistory.length, 1);
  assert.equal(data.liRunHistory[0].serial, 4242);
  assert.equal(data.liRunHistory[0].stats.applied, 2);
});

test("BUG-01: parseDetail omits apply_button and processSingleJobCandidate strips circular DOM nodes before CHECK_JOB", async () => {
  const { api } = createContentHarness();
  const eaBtn = makeElement({ tagName: "BUTTON", innerText: "Easy Apply" });
  const titleEl = makeElement({ tagName: "H1", innerText: "Data Analyst" });
  const compEl = makeElement({ tagName: "A", innerText: "Acme", attrs: { href: "https://www.linkedin.com/company/acme/" } });
  const descEl = makeElement({ tagName: "DIV", id: "job-details", innerText: "Analyze SQL and Power BI dashboards for stakeholders across teams." });
  const rootEl = {
    isConnected: true,
    innerText: "Data Analyst\nAcme\nAnalyze SQL and Power BI dashboards for stakeholders across teams.",
    getAttribute() { return null; },
    querySelectorAll(sel) {
      if (sel.includes("button")) return [eaBtn];
      if (sel.includes("h1")) return [titleEl];
      if (sel.includes("company")) return [compEl];
      if (sel.includes("#job-details")) return [descEl];
      return [];
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  api.setHooks({
    topCard: () => rootEl,
    expandDescription: async () => {},
  });

  const parsed = await api.parseDetail(rootEl, null, true, null, null);
  assert.equal("apply_button" in parsed, false);
  assert.equal(parsed.easy_apply, true);

  // Inject circular React-like DOM node onto job and verify CHECK_JOB receives JSON-serializable payload only
  const circularDom = { nodeType: 1, tagName: "BUTTON" };
  circularDom.__reactFiber$abc = { stateNode: circularDom };
  const sent = [];
  api.setHooks({
    isAlreadyAppliedInRightPane: () => false,
    handleLinkedInEasyApplyModal: async () => ({ status: "APPLIED", resume: "" }),
    safeSendMessage: async (msg) => {
      sent.push(msg);
      return { ok: true, data: { hard_reject: false } };
    },
  });
  await api.processSingleJobCandidate({
    job: {
      ...parsed,
      apply_button: circularDom,
      topText: "top",
      directFromCardNoPane: false,
      extraCircular: circularDom,
    },
    config: { easyApplyOnly: true, autoSubmit: true },
    userProfile: {},
    qaMemory: [],
    stats: { scanned: 1, skipped: 0, applied: 0, newApplied: 0, alreadyApplied: 0, eligible: 0, review: 0, eaFailed: 0, savedExternal: 0, duplicates: 0, rejected: 0, unknown: 0 },
    externalBatch: [],
    isBatchMode: true,
    runId: null,
  });

  const checkMsg = sent.find((m) => m.type === "CHECK_JOB");
  assert.ok(checkMsg);
  assert.equal("apply_button" in checkMsg.payload.job, false);
  assert.equal("extraCircular" in checkMsg.payload.job, false);
  assert.doesNotThrow(() => JSON.stringify(checkMsg.payload.job));
});

test("BUG-02: handleLinkedInEasyApplyModal strips target=_blank, persists pendingEasyApply before click, and clears on in-page finish", async () => {
  const { api } = createContentHarness();
  const sduiLink = makeElement({
    tagName: "A",
    innerText: "Easy Apply",
    attrs: {
      href: "https://www.linkedin.com/jobs/view/7777777/?openSDUIApplyFlow=true",
      target: "_blank",
    },
  });
  const modal = makeElement({ tagName: "DIV", innerText: "Easy Apply" });
  const submit = makeElement({ innerText: "Submit application" });
  let clickedTargetBeforeClick = "unset";
  sduiLink.onClick = () => {
    clickedTargetBeforeClick = sduiLink.getAttribute("target");
  };
  const updates = [];
  api.setHooks({
    isCancelled: () => false,
    findEasyApplyButton: () => sduiLink,
    findActiveEasyApplyContainer: () => ({ type: "modal", el: modal }),
    dismissForeignModals: () => {},
    fillAndSolveLinkedInStep: async () => ({ errMsgs: [], unresolvedLabels: [], attachedResume: "" }),
    checkLinkedInSubmitConfirmation: () => true,
    cancellableSleep: async () => true,
    safeSendMessage: async (msg) => {
      if (msg.type === "UPDATE_UNIFIED_RUN") updates.push(msg.patch);
      return { ok: true };
    },
    queryAllDeep: (selector) => (selector === '[data-live-test-easy-apply-submit-button]' ? [submit] : []),
  });

  const res = await api.handleLinkedInEasyApplyModal(
    { autoSubmit: true }, {}, [], "Data Analyst", "Acme", () => {}, true, false,
    "https://www.linkedin.com/jobs/view/7777777/", "", null, { runSerial: 901 }
  );
  assert.equal(res.status, "APPLIED");
  assert.equal(clickedTargetBeforeClick, null);
  assert.equal(sduiLink.getAttribute("target"), null);
  assert.equal(updates.length, 2);
  assert.equal(updates[0].pendingEasyApply.jobId, "7777777");
  assert.equal(updates[1].pendingEasyApply, null);
});

test("BUG-02: runUnifiedPage resumes pendingEasyApply on openSDUIApplyFlow via alreadyOpened even if seenIds contains jobId", async () => {
  const { api, window } = createContentHarness();
  const startUrl = "https://www.linkedin.com/jobs/search/?keywords=analyst";
  window.location.href = "https://www.linkedin.com/jobs/view/8888888/?openSDUIApplyFlow=true";

  assert.equal(
    api.isSupportedListingUrl("https://www.linkedin.com/jobs/apply/8888888/", startUrl, { jobId: "8888888" }),
    true
  );

  const modal = makeElement({ tagName: "DIV", innerText: "Easy Apply" });
  const submit = makeElement({ innerText: "Submit application" });
  const sent = [];
  let assignedUrl = "";
  window.location.assign = (u) => { assignedUrl = u; };

  api.setHooks({
    isSignInOrChallengePage: () => false,
    dismissForeignModals: () => {},
    findEasyApplyButton: () => { throw new Error("Should not need Easy Apply button when alreadyOpened"); },
    findActiveEasyApplyContainer: () => ({ type: "modal", el: modal }),
    fillAndSolveLinkedInStep: async () => ({ errMsgs: [], unresolvedLabels: [], attachedResume: "cv.pdf" }),
    checkLinkedInSubmitConfirmation: () => true,
    cancellableSleep: async () => true,
    safeSendMessage: async (msg) => {
      sent.push(msg);
      return { ok: true, data: { saved: true } };
    },
    queryAllDeep: (selector) => (selector === '[data-live-test-easy-apply-submit-button]' ? [submit] : []),
  });

  await api.runUnifiedPage({
    serial: 555,
    mode: "current_page",
    queries: ["__current_page__"],
    currentIndex: 0,
    startPageUrl: startUrl,
    returnSearchUrl: startUrl,
    seenJobIds: ["id:8888888"],
    pendingEasyApply: {
      jobId: "8888888",
      cardKey: "id:8888888",
      title: "BI Analyst",
      company: "Beta Corp",
      url: "https://www.linkedin.com/jobs/view/8888888/",
      returnSearchUrl: startUrl,
      startPageUrl: startUrl,
      matchedSkills: ["sql"],
      matchScore: 70,
    },
    config: { autoSubmit: true, maxJobs: 10 },
    userProfile: {},
    qaMemory: [],
    stats: { scanned: 1, eligible: 1 },
  });

  const outcome = sent.find((m) => m.type === "RECORD_EASY_APPLY_OUTCOME");
  assert.ok(outcome);
  assert.equal(outcome.payload.applied, true);
  assert.equal(outcome.payload.status, "APPLIED");
  assert.equal(outcome.payload.jobId, "8888888");
  const cleared = sent.some((m) => m.type === "UPDATE_UNIFIED_RUN" && m.patch?.pendingEasyApply === null);
  assert.equal(cleared, true);
  assert.equal(assignedUrl, startUrl);
});

test("BUG-03: getDetailRoot skips incomplete [data-view-name*='job-detail'] sub-section and climbs to full container", () => {
  const { api } = createContentHarness();
  const titleEl = makeElement({ tagName: "H1", innerText: "Junior Data Analyst" });
  const applyEl = makeElement({ tagName: "A", innerText: "Easy Apply", attrs: { href: "https://www.linkedin.com/jobs/view/999/?openSDUIApplyFlow=true" } });
  const descEl = makeElement({ tagName: "DIV", id: "job-details", innerText: "Full job description text" });

  const fullPane = makeElement({ tagName: "DIV", rect: { width: 620, height: 700, left: 520, top: 70 } });
  const subSection = makeElement({
    tagName: "DIV",
    attrs: { "data-view-name": "job-detail-description" },
    rect: { width: 600, height: 400, left: 520, top: 250 },
    parentElement: fullPane,
  });
  descEl.parentElement = subSection;
  descEl.closest = (sel) => (sel.includes("job-detail") ? subSection : null);

  api.setHooks({
    findListRoot: () => null,
    isSingleJobView: () => false,
    queryAllDeep: (selector, root) => {
      if (selector === "[data-view-name*='job-detail']") return [subSection];
      if (selector === "#job-details") return [descEl];
      if (root === subSection) return [];
      if (root === fullPane) {
        if (selector.includes("h1")) return [titleEl];
        if (selector.includes("button")) return [applyEl];
      }
      return [];
    },
  });

  assert.equal(api.getDetailRoot(), fullPane);
});

test("BUG-03: waitForDetail waits for delayed Easy Apply hydration after description loads", async () => {
  const { api, context } = createContentHarness();
  let fakeNow = 1000;
  context.Date = class extends Date { static now() { return fakeNow; } };

  const card = makeElement({ tagName: "LI", attrs: { "data-occludable-job-id": "4444444" }, innerText: "Data Analyst\nAcme" });
  const titleEl = makeElement({ tagName: "H1", innerText: "Data Analyst" });
  const compEl = makeElement({ tagName: "A", innerText: "Acme", attrs: { href: "/company/acme/" } });
  const descEl = makeElement({ tagName: "DIV", id: "job-details", innerText: "Detailed analytics description with SQL and Power BI responsibilities over forty chars." });
  const eaBtn = makeElement({ tagName: "BUTTON", innerText: "Easy Apply" });
  let polls = 0;

  const rootEl = {
    isConnected: true,
    innerText: "Data Analyst\nAcme",
    getAttribute() { return null; },
    querySelectorAll(sel) {
      if (sel.includes("button")) return polls >= 3 ? [eaBtn] : [];
      if (sel.includes("#job-details")) return [descEl];
      if (sel.includes("h1")) return [titleEl];
      if (sel.includes("company")) return [compEl];
      return [];
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  };
  api.setHooks({
    isCancelled: () => false,
    getDetailRoot: () => rootEl,
    topCard: () => rootEl,
    cancellableSleep: async (ms) => { polls++; fakeNow += ms; return true; },
  });

  const res = await api.waitForDetail(card, 4000, null, "");
  assert.equal(res.matched, true);
  assert.ok(polls >= 3, `expected delayed apply polling, got ${polls}`);
  assert.equal(api.detectApply(res.root, card).method, "easy_apply");
});

test("BUG-03: findEasyApplyButton unwraps wrapper div, supports textContent fallback, dialog-wrapped panes, and Continue applying", () => {
  const { api } = createContentHarness();
  const innerLink = makeElement({
    tagName: "A",
    innerText: "",
    textContent: "Continue applying",
    attrs: { href: "https://www.linkedin.com/jobs/view/5555555/?openSDUIApplyFlow=true" },
  });
  const wrapperDiv = makeElement({
    tagName: "DIV",
    innerText: "Continue applying",
    attrs: { "data-view-name": "job-apply-button" },
  });
  const dialogPane = makeElement({
    tagName: "DIV",
    attrs: { role: "dialog" },
    rect: { width: 600, height: 600, left: 500, top: 80 },
  });
  innerLink.closest = (sel) => (sel.includes("dialog") ? dialogPane : null);
  wrapperDiv.closest = (sel) => (sel.includes("dialog") ? dialogPane : null);

  api.setHooks({
    getDetailRoot: () => dialogPane,
    findListRoot: () => null,
    isSingleJobView: () => false,
    queryAllDeep: (sel, scope) => {
      if (scope === wrapperDiv) return [innerLink];
      if (scope === dialogPane) return [wrapperDiv, innerLink];
      return [];
    },
  });

  assert.equal(api.findEasyApplyButton(), innerLink);
  assert.equal(api.detectApply(dialogPane, null).method, "easy_apply");
});

test("BUG-04: promoteToCardContainer climbs past inner lockup to include Easy Apply footer", () => {
  const { api } = createContentHarness();
  const jobLink = makeElement({
    tagName: "A",
    innerText: "Data Analyst",
    attrs: { href: "https://www.linkedin.com/jobs/view/6666666/" },
  });
  const companyLink = makeElement({
    tagName: "A",
    innerText: "Acme",
    attrs: { href: "https://www.linkedin.com/company/acme/" },
  });
  const lockupDiv = makeElement({
    tagName: "DIV",
    innerText: "Data Analyst\nAcme",
    rect: { width: 320, height: 60, left: 0, top: 0 },
    querySelector: (sel) => (sel.includes("/company/") ? companyLink : null),
    querySelectorAll: () => [jobLink],
  });
  const cardDiv = makeElement({
    tagName: "DIV",
    innerText: "Data Analyst\nAcme\nEasy Apply",
    rect: { width: 320, height: 110, left: 0, top: 0 },
    querySelector: (sel) => (sel.includes("/company/") ? companyLink : null),
    querySelectorAll: () => [jobLink],
  });
  const listDiv = makeElement({ tagName: "UL" });
  jobLink.parentElement = lockupDiv;
  lockupDiv.parentElement = cardDiv;
  cardDiv.parentElement = listDiv;

  assert.equal(api.promoteToCardContainer(jobLink, listDiv), cardDiv);
});

test("BUG-04: clickCard skips Dismiss/Save controls, findListRoot works wide without detail pane, and isAlreadyAppliedInRightPane ignores expandable-text-box", () => {
  const { api, window } = createContentHarness();
  window.innerWidth = 1280;

  let clicked = "";
  const dismissBtn = makeElement({
    tagName: "DIV",
    attrs: { role: "button", "aria-label": "Dismiss job" },
    innerText: "Dismiss",
    onClick: () => { clicked = "dismiss"; },
  });
  const jobLink = makeElement({
    tagName: "A",
    innerText: "Analyst",
    attrs: { href: "https://www.linkedin.com/jobs/view/1234567/" },
    onClick: () => { clicked = "link"; },
  });
  const card = makeElement({
    tagName: "DIV",
    querySelector: (sel) => (sel.includes("/jobs/view/") ? jobLink : null),
    querySelectorAll: (sel) => (sel.includes("[role='button']") ? [dismissBtn] : []),
  });
  api.clickCard(card, false);
  assert.equal(clicked, "link");

  // findListRoot allows wide (>65%) single-column list when getDetailRoot() is null
  const wideList = makeElement({
    tagName: "DIV",
    rect: { width: 1100, height: 500, left: 40, top: 80 },
    children: [],
  });
  api.setHooks({
    getDetailRoot: () => null,
    isSingleJobView: () => false,
    countListCandidateNodes: (el) => (el === wideList ? 5 : 0),
  });
  const prevDocQSA = api.findListRoot;
  assert.equal(typeof prevDocQSA, "function");
  const { document: doc2, api: api2, window: win2 } = createContentHarness();
  win2.innerWidth = 1280;
  doc2.querySelectorAll = (sel) => (sel.includes("main") ? [wideList] : []);
  api2.setHooks({
    getDetailRoot: () => null,
    isSingleJobView: () => false,
    countListCandidateNodes: (el) => (el === wideList ? 5 : 0),
  });
  assert.equal(api2.findListRoot(), wideList);

  // isAlreadyAppliedInRightPane ignores "Applied" inside [data-testid='expandable-text-box']
  const jdAppliedSpan = makeElement({
    tagName: "SPAN",
    innerText: "Applied",
    closest: (sel) => (sel.includes("expandable-text-box") ? {} : null),
  });
  const rightPane = makeElement({ tagName: "DIV" });
  api2.setHooks({
    getDetailRoot: () => rightPane,
    topCard: () => rightPane,
    queryAllDeep: (sel) => (sel === "span, div, p" ? [jdAppliedSpan] : []),
  });
  assert.equal(api2.isAlreadyAppliedInRightPane(), false);
});

test("BUG-05: modal waits for disabled Next after resume attach, handles multi-step SDUI without stuckRetries, uses Escape instead of body.click, skips multi-option checkboxes, and detects shadow confirmation", async () => {
  const { api, context, document } = createContentHarness();
  let fakeNow = 1000;
  context.Date = class extends Date { static now() { return fakeNow; } };

  // 1. Multi-step SDUI modal (3 steps with equal input counts, no [aria-valuenow]) + disabled Next after resume
  let step = 1;
  let step2Sleeps = 0;
  let waitedForDisabledNext = false;
  const step1Input = makeElement({ tagName: "INPUT", placeholder: "Email" });
  const step2Input = makeElement({ tagName: "INPUT", placeholder: "Notice Period" });
  const step3Input = makeElement({ tagName: "INPUT", placeholder: "Expected CTC" });
  const heading1 = makeElement({ tagName: "H2", innerText: "Contact Info" });
  const heading2 = makeElement({ tagName: "H2", innerText: "Resume" });
  const heading3 = makeElement({ tagName: "H2", innerText: "Additional Questions" });
  const nextBtn = makeElement({
    tagName: "BUTTON",
    innerText: "Next",
    onClick: () => { step++; step2Sleeps = 0; },
  });
  const submitBtn = makeElement({
    tagName: "BUTTON",
    innerText: "Submit application",
    onClick: () => { step = 4; },
  });
  const modal = makeElement({ tagName: "DIV", innerText: "Easy Apply" });
  const openBtn = makeElement({ tagName: "BUTTON", innerText: "Easy Apply" });

  api.setHooks({
    isCancelled: () => false,
    findEasyApplyButton: () => openBtn,
    findActiveEasyApplyContainer: () => (step <= 3 ? { type: "dialog", el: modal } : null),
    dismissForeignModals: () => {},
    fillAndSolveLinkedInStep: async () => ({
      errMsgs: [],
      unresolvedLabels: [],
      attachedResume: step === 2 ? "resume.pdf" : "",
    }),
    checkLinkedInSubmitConfirmation: () => step >= 4,
    cancellableSleep: async (ms) => {
      fakeNow += ms;
      if (step === 2) {
        step2Sleeps++;
        if (ms === 250) waitedForDisabledNext = true;
      }
      return true;
    },
    queryAllDeep: (sel) => {
      if (sel === "h1, h2, h3, [role='heading']") {
        return [step === 1 ? heading1 : (step === 2 ? heading2 : heading3)];
      }
      if (sel === "input, select, textarea") {
        return [step === 1 ? step1Input : (step === 2 ? step2Input : step3Input)];
      }
      if (sel.includes("submit")) return step === 3 ? [submitBtn] : [];
      if (sel.includes("next")) {
        if (step === 1) { nextBtn.disabled = false; return [nextBtn]; }
        if (step === 2) {
          nextBtn.disabled = step2Sleeps < 4;
          return [nextBtn];
        }
        return [];
      }
      if (sel === 'button, [role="button"], a[role="button"]') {
        if (step === 3) return [submitBtn];
        if (step === 1) { nextBtn.disabled = false; return [nextBtn]; }
        if (step === 2) {
          nextBtn.disabled = step2Sleeps < 4;
          return [nextBtn];
        }
      }
      return [];
    },
  });

  const modalRes = await api.handleLinkedInEasyApplyModal(
    { autoSubmit: true }, {}, [], "Analyst", "Acme", () => {}, true, false, "", "", null
  );
  assert.equal(waitedForDisabledNext, true);
  assert.equal(modalRes.status, "APPLIED");
  assert.equal(modalRes.resume, "resume.pdf");

  // 2. Unresolved ARIA dropdown uses Escape (never document.body.click()) + multi-option fieldset checkbox not blindly checked
  let bodyClicked = false;
  document.body.click = () => { bodyClicked = true; };
  const dispatchedKeys = [];
  const dd = makeElement({
    tagName: "BUTTON",
    attrs: { "aria-haspopup": "listbox", "aria-label": "Work authorization" },
    innerText: "Select an option",
    dispatchEvent: (ev) => { if (ev.type === "keydown") dispatchedKeys.push(ev.key); },
  });
  const opt1 = makeElement({ tagName: "LI", innerText: "Option A" });
  const multiFs = { getAttribute: (k) => (k === "aria-required" ? "true" : null) };
  const skillCb1 = makeElement({ tagName: "INPUT", type: "checkbox", attrs: { "aria-label": "Python" }, closest: (s) => (s === "fieldset" ? multiFs : null) });
  const skillCb2 = makeElement({ tagName: "INPUT", type: "checkbox", attrs: { "aria-label": "SQL" }, closest: (s) => (s === "fieldset" ? multiFs : null) });
  const consentCb = makeElement({ tagName: "INPUT", type: "checkbox", attrs: { "aria-label": "I agree to terms" } });

  api.setHooks({
    attachResumePdfIfPresent: async () => ({ filename: "" }),
    safeSendMessage: async () => ({ answers: {} }),
    cancellableSleep: async () => true,
    queryAllDeep: (sel, root) => {
      if (root === multiFs) return [skillCb1, skillCb2];
      if (sel.includes('aria-haspopup="listbox"')) return [dd];
      if (sel.includes('[role="option"]')) return [opt1];
      if (sel === 'input[type="checkbox"]') return [skillCb1, skillCb2, consentCb];
      return [];
    },
  });
  await api.fillAndSolveLinkedInStep({}, "Analyst", "Acme", {}, [], () => {});
  assert.equal(bodyClicked, false);
  assert.ok(dispatchedKeys.includes("Escape"));
  assert.equal(skillCb1.checked, false);
  assert.equal(skillCb2.checked, false);
  assert.equal(consentCb.checked, true);

  // 3. checkLinkedInSubmitConfirmation detects non-heading/shadow dialog text
  const shadowDialog = makeElement({ tagName: "DIV", attrs: { role: "dialog" } });
  const msgPara = makeElement({ tagName: "P", innerText: "Your application was sent to Acme!" });
  api.setHooks({
    getDetailRoot: () => null,
    queryAllDeep: (sel, root) => {
      if (sel.includes('[role="dialog"]')) return [shadowDialog];
      if (root === shadowDialog && sel.includes("p")) return [msgPara];
      return [];
    },
  });
  assert.equal(api.checkLinkedInSubmitConfirmation(), true);
});

test("BUG-06 & BUG-07 (M3): auto_roles updates startPageUrl/boundTabUrl across queries, findNextPageButton matches View next page, and applyToCurrentJob passes stats/outcome", async () => {
  const { api, window } = createContentHarness();
  const updates = [];
  let assignedUrl = "";
  window.location.assign = (u) => { assignedUrl = u; };

  api.setHooks({
    isSignInOrChallengePage: () => false,
    isSearchPageUrl: () => true,
    dismissForeignModals: () => {},
    findActiveEasyApplyContainer: () => null,
    loadCards: async () => { const arr = []; arr.completionReason = "noScrollPossible"; return arr; },
    cancellableSleep: async () => true,
    safeSendMessage: async (msg) => {
      if (msg.type === "UPDATE_UNIFIED_RUN") updates.push(msg.patch);
      return { ok: true };
    },
  });

  await api.runUnifiedPage({
    serial: 777,
    mode: "auto_roles",
    queries: ["data analyst", "business analyst"],
    currentIndex: 0,
    startPageUrl: "https://www.linkedin.com/jobs/search/?keywords=data+analyst",
    config: { location: "India", dateRange: "Past 7 days", maxJobs: 10 },
    userProfile: {},
    qaMemory: [],
    stats: {},
  });

  const nextQueryUpdate = updates.find((p) => p.currentIndex === 1);
  assert.ok(nextQueryUpdate);
  const expectedQuery2Url = api.buildSearchUrl("business analyst", { location: "India", dateRange: "Past 7 days" });
  assert.equal(nextQueryUpdate.startPageUrl, expectedQuery2Url);
  assert.equal(nextQueryUpdate.boundTabUrl, expectedQuery2Url);
  assert.equal(assignedUrl, expectedQuery2Url);

  // findNextPageButton finds standalone button[aria-label="View next page"] outside <nav>
  const standaloneNext = makeElement({ tagName: "BUTTON", innerText: "Next", attrs: { "aria-label": "View next page" } });
  api.setHooks({
    queryAllDeep: (sel) => (sel.includes('aria-label="View next page"') ? [standaloneNext] : []),
  });
  assert.equal(api.findNextPageButton(), standaloneNext);

  // applyToCurrentJob sends { stats, outcome, title, company } in SINGLE_APPLY_FINISHED
  const sent = [];
  const rootEl = makeElement({ tagName: "DIV" });
  api.setHooks({
    dismissForeignModals: () => {},
    getDetailRoot: () => rootEl,
    parseDetail: async () => ({
      jobId: "123",
      title: "Data Analyst",
      company: "Gamma",
      apply_method: "easy_apply",
      description: "SQL Python Power BI",
    }),
    processSingleJobCandidate: async ({ stats }) => {
      stats.applied = 1;
      stats.newApplied = 1;
    },
    safeSendMessage: async (msg) => { sent.push(msg); return { ok: true }; },
  });
  await api.applyToCurrentJob({ autoSubmit: true }, {}, []);
  const fin = sent.find((m) => m.type === "SINGLE_APPLY_FINISHED");
  assert.ok(fin);
  assert.equal(fin.outcome, "applied");
  assert.equal(fin.title, "Data Analyst");
  assert.equal(fin.company, "Gamma");
  assert.equal(fin.stats.newApplied, 1);
});

test("SDUI title, JD-free location, and '... more' expansion prevent 'Role' and sentence-location bugs", async () => {
  const { api, document, window } = createContentHarness();
  window.location.href = "https://www.linkedin.com/jobs/view/4498529942/";
  document.title = "Associate Business Analyst | thinkbridge | LinkedIn";

  const titleSpan = makeElement({
    tagName: "P",
    innerText: "Associate Business Analyst",
    attrs: { "data-testid": "job-title" },
  });
  const compLink = makeElement({
    tagName: "A",
    innerText: "thinkbridge",
    attrs: { href: "https://www.linkedin.com/company/thinkbridge/" },
  });
  const moreBtn = makeElement({ tagName: "BUTTON", innerText: "… more" });
  let expanded = false;
  moreBtn.onClick = () => { expanded = true; };
  const jdBox = makeElement({
    tagName: "DIV",
    attrs: { "data-testid": "expandable-text-box" },
    innerText: "Priority degree areas are Industrial Engineering, Industrial Engineering and Management, Production Engineering\n… more",
  });
  const eaBtn = makeElement({
    tagName: "A",
    innerText: "Easy Apply",
    attrs: { href: "https://www.linkedin.com/jobs/view/4498529942/?openSDUIApplyFlow=true" },
  });

  const root = makeElement({
    tagName: "DIV",
    innerText: "Associate Business Analyst\nthinkbridge\nIndia\nAbout the job\nPriority degree areas are Industrial Engineering, Industrial Engineering and Management, Production Engineering",
    querySelectorAll(sel) {
      if (sel.includes("job-title")) return [titleSpan];
      if (sel.includes("company")) return [compLink];
      if (sel.includes("expandable-text-box")) return [jdBox];
      if (sel.includes("button")) return [eaBtn, moreBtn];
      return [];
    },
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; },
  });
  titleSpan.closest = () => null;
  compLink.closest = () => null;
  jdBox.closest = (sel) => (sel.includes("expandable-text-box") ? jdBox : null);

  api.setHooks({
    isCancelled: () => false,
    cancellableSleep: async () => true,
    queryAllDeep: (sel, scope) => {
      if (scope === jdBox && sel.includes("button")) return [moreBtn];
      if (sel.includes("job-title")) return [titleSpan];
      if (sel.includes("company")) return [compLink];
      if (sel.includes("expandable-text-box")) return [jdBox];
      if (sel === "button, a, [role='button']" || sel.includes("button")) return [eaBtn, moreBtn];
      return [];
    },
  });

  const parsed = await api.parseDetail(root, null, true, null, null);
  assert.equal(parsed.title, "Associate Business Analyst");
  assert.equal(parsed.company, "thinkbridge");
  assert.equal(expanded, true);
  assert.equal(parsed.location, "");
  assert.equal(/…\s*more$/i.test(parsed.description), false);
});

test("Easy Apply ignores noise child iframes, retries click once if modal lags, and detects SDUI/iframe-body modals", async () => {
  const { api, context, window } = createContentHarness();
  let fakeNow = 1000;
  context.Date = class extends Date { static now() { return fakeNow; } };

  // 1. Noise child frame (hidden inputs / preload URL) must NOT hijack into "Modal not found inside iframe"
  let clickCount = 0;
  const openBtn = makeElement({
    tagName: "BUTTON",
    innerText: "Easy Apply",
    onClick: () => { clickCount++; },
  });
  const modal = makeElement({ tagName: "DIV", attrs: { "aria-modal": "true" }, innerText: "Contact info" });
  const submitBtn = makeElement({ tagName: "BUTTON", innerText: "Submit application" });
  const delegatedFrames = [];

  api.setHooks({
    isCancelled: () => false,
    findEasyApplyButton: () => openBtn,
    findActiveEasyApplyContainer: () => (clickCount >= 2 ? { type: "dialog", el: modal } : null),
    dismissForeignModals: () => {},
    fillAndSolveLinkedInStep: async () => ({ errMsgs: [], unresolvedLabels: [], attachedResume: "" }),
    checkLinkedInSubmitConfirmation: () => true,
    cancellableSleep: async (ms) => { fakeNow += ms; return true; },
    safeSendMessage: async (msg) => {
      if (msg.type === "SCAN_CROSS_FRAMES") {
        return {
          frames: [
            { frameId: 1, isMain: false, href: "https://www.linkedin.com/preload/", hasModal: false, inputsCount: 3 },
            { frameId: 2, isMain: false, href: "about:blank", hasModal: true, inputsCount: 1 },
          ],
        };
      }
      if (msg.type === "RUN_MODAL_IN_FRAME") delegatedFrames.push(msg.frameId);
      return { ok: true };
    },
    queryAllDeep: (sel) => (sel.includes("submit") ? [submitBtn] : []),
  });

  const retryRes = await api.handleLinkedInEasyApplyModal(
    { autoSubmit: true }, {}, [], "Business Analyst", "thinkbridge", () => {}, true, false,
    "https://www.linkedin.com/jobs/view/4498529942/", "", null
  );
  assert.equal(clickCount, 2);
  assert.equal(retryRes.status, "APPLIED");
  assert.equal(delegatedFrames.length, 0);

  // 2. If modal truly never opens and only noise child frames exist, report clean main-frame reason, never iframe hijack
  clickCount = 0;
  api.setHooks({
    findActiveEasyApplyContainer: () => null,
  });
  const failRes = await api.handleLinkedInEasyApplyModal(
    { autoSubmit: true }, {}, [], "Business Analyst", "thinkbridge", () => {}, true, false,
    "https://www.linkedin.com/jobs/view/4498529942/", "", null
  );
  assert.equal(failRes.status, "COULDNT");
  assert.equal(failRes.reason, "Easy Apply modal failed to open after clicking");
  assert.equal(delegatedFrames.length, 0);

  // 3. Inside an actual child iframe (window !== window.top), form/body with Next button is detected as iframe-body
  window.top = { name: "top" };
  const iframeForm = makeElement({ tagName: "FORM" });
  const nextBtn = makeElement({ tagName: "BUTTON", innerText: "Next" });
  api.setHooks({
    findActiveEasyApplyContainer: undefined,
  });
  const { api: frameApi, window: frameWin } = createContentHarness();
  frameWin.top = { name: "top" };
  frameApi.setHooks({
    queryAllDeep: (sel, scope) => {
      if (sel === "form, main") return [iframeForm];
      if (scope === iframeForm && sel.includes("button")) return [nextBtn];
      return [];
    },
  });
  const detected = frameApi.findActiveEasyApplyContainer();
  assert.equal(detected?.type, "iframe-body");
  assert.equal(detected?.el, iframeForm);
});

test("background CHECK_UNIFIED_OWNERSHIP rejects child frames (frameId > 0)", async () => {
  const harness = createBackgroundHarness();
  await harness.api.saveUnifiedRun({
    serial: 123,
    boundTabId: 42,
    running: true,
    stopRequested: false,
    awaitingInitialMessage: false,
    mode: "auto_roles",
    queries: ["business analyst"],
    stats: {},
  });

  const topRes = await harness.dispatch({ type: "CHECK_UNIFIED_OWNERSHIP" }, { tab: { id: 42 }, frameId: 0 });
  assert.equal(topRes.ok, true);

  const childRes = await harness.dispatch({ type: "CHECK_UNIFIED_OWNERSHIP" }, { tab: { id: 42 }, frameId: 7 });
  assert.equal(childRes.ok, false);
  assert.equal(childRes.run, null);
});

test("findActiveEasyApplyContainer rejects LinkedIn's Send Feedback dialog as the apply modal", () => {
  const { api } = createContentHarness();
  const feedbackHeading = makeElement({ tagName: "H2", innerText: "Send Feedback" });
  const feedbackSubmit = makeElement({ tagName: "BUTTON", innerText: "Submit" });
  const feedbackDialog = makeElement({
    tagName: "DIV",
    innerText: "Send Feedback",
    attrs: { role: "dialog" },
  });
  feedbackDialog.querySelector = (sel) => {
    if (/h1, h2, h3, h4|heading/.test(sel)) return [feedbackHeading];
    return [];
  };
  feedbackDialog.querySelectorAll = (sel) => {
    if (/button|role="button"/.test(sel)) return [feedbackSubmit];
    if (/input, select, textarea/.test(sel)) return [];
    if (/h1, h2, h3/.test(sel)) return [feedbackHeading];
    return [];
  };
  feedbackDialog.getAttribute = (name) => (name === "role" ? "dialog" : null);
  feedbackDialog.matches = () => false;
  feedbackDialog.closest = () => null;

  api.setHooks({
    queryAllDeep: (selector) => {
      if (selector === '[role="dialog"], dialog, [aria-modal="true"], .artdeco-modal') return [feedbackDialog];
      if (selector === "input, select, textarea") return [];
      return [];
    },
  });
  assert.equal(api.findActiveEasyApplyContainer(), null);
});

test("findEasyApplyButton accepts LinkedIn SDUI plain Apply CTA in the job detail pane", () => {
  const { api } = createContentHarness();
  const externalApply = makeElement({
    tagName: "BUTTON",
    innerText: "Apply",
    attrs: { "aria-label": "Apply on company website" },
    rect: { width: 120, height: 36, left: 600, top: 300 },
  });
  const sduiCta = makeElement({
    tagName: "BUTTON",
    innerText: "Apply",
    rect: { width: 130, height: 38, left: 610, top: 200 },
  });
  const detailPane = makeElement({ tagName: "DIV", rect: { width: 620, height: 700, left: 520, top: 60 } });
  api.setHooks({
    getDetailRoot: () => detailPane,
    isSingleJobView: () => false,
    isFilterPillControl: () => false,
    queryAllDeep: (selector, root) => {
      if (selector === 'button, a, [role="button"], [data-view-name="job-apply-button"]') {
        return root === detailPane ? [externalApply, sduiCta] : [externalApply, sduiCta];
      }
      return [];
    },
  });
  assert.equal(api.findEasyApplyButton(), sduiCta);
});