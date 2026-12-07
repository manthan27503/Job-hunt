"""End-to-end browser regression tests for linkedin-agent-extension using Microsoft Edge."""

from __future__ import annotations

from pathlib import Path

import pytest

EXT_DIR = Path(__file__).resolve().parent.parent / "linkedin-agent-extension"


def _launch_edge(playwright):
    try:
        return playwright.chromium.launch(channel="msedge")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Edge not available: {exc}")


def test_collect_cards_keeps_company_logo_cards_and_skips_errors_to_report():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    content_src = content_src.replace(
        "  function isLinkedInJobsUrl()",
        "  window.__TEST_API__ = { collectCards, isNonJobElement, clickCard, runUnifiedPage, findListRoot };\n  function isLinkedInJobsUrl()",
    )

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.route(
                "https://www.linkedin.com/jobs/search/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <div class="scaffold-layout__list" style="width:420px;height:600px;overflow-y:auto;">
                      <ul class="scaffold-layout__list-container" id="cards"></ul>
                    </div>
                    <div class="jobs-search__job-details--container" style="margin-left:440px;">
                      <div class="job-details-jobs-unified-top-card">
                        <h1 class="job-details-jobs-unified-top-card__job-title">Initial</h1>
                        <a class="job-details-jobs-unified-top-card__company-name" href="/company/init/">Init</a>
                        <div id="apply-wrap"></div>
                      </div>
                      <div id="job-details">Initial description text long enough to pass forty characters easily.</div>
                    </div>
                    <script>
                      const ul = document.getElementById('cards');
                      for (let i = 1; i <= 25; i++) {
                        const li = document.createElement('li');
                        li.className = 'scaffold-layout__list-item';
                        li.setAttribute('data-occludable-job-id', String(4490000000 + i));
                        li.style.height = '90px';
                        // Deliberately put a /company/... link BEFORE the job link (real LinkedIn DOM pattern!)
                        li.innerHTML = `
                          <div class="job-card-container">
                            <a href="https://www.linkedin.com/company/corp-${i}/">Logo</a>
                            <a class="job-card-list__title" href="https://www.linkedin.com/jobs/view/${4490000000 + i}/">Data Analyst ${i}</a>
                            <div class="job-card-container__company-name">Corp ${i}</div>
                            <div>Bengaluru, India</div>
                            ${i === 2 ? '<div>Easy Apply</div>' : ''}
                          </div>`;
                        li.addEventListener('click', (e) => {
                          if (i === 2) {
                            // Simulate broken/crashing card DOM during job 2
                            document.querySelector('#apply-wrap').innerHTML = '<button id="ea-btn">Easy Apply</button>';
                            const ea = document.getElementById('ea-btn');
                            Object.defineProperty(ea, 'innerText', { get() { throw new Error('Simulated detached DOM node'); } });
                          } else {
                            document.querySelector('#apply-wrap').innerHTML = '<a href="https://careers.example.com/apply/' + i + '">Apply</a>';
                          }
                          document.querySelector('h1.job-details-jobs-unified-top-card__job-title').textContent = 'Data Analyst ' + i;
                          document.querySelector('.job-details-jobs-unified-top-card__company-name').textContent = 'Corp ' + i;
                          document.querySelector('#job-details').textContent = 'SQL Python Power BI Excel analytics role ' + i + ' with detailed responsibilities and requirements.';
                          history.replaceState(null, '', '?currentJobId=' + (4490000000 + i));
                        });
                        ul.appendChild(li);
                      }
                    </script>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.__SENT_MESSAGES__ = [];
                window.chrome = {
                  storage: { local: { async get() { return {}; }, async set() {} } },
                  runtime: {
                    onMessage: { addListener() {} },
                    async sendMessage(msg) {
                      window.__SENT_MESSAGES__.push(msg);
                      if (msg.type === 'CHECK_UNIFIED_OWNERSHIP') return { ok: false };
                      if (msg.type === 'CHECK_JOB') return { ok: true, data: { hard_reject: false } };
                      if (msg.type === 'SYNC_JOBS') {
                        return { ok: true, data: { added: (msg.payload?.jobs || []).length, duplicates: 0, rejected: 0 } };
                      }
                      if (msg.type === 'RECORD_EASY_APPLY_OUTCOME') return { ok: true, data: { saved: true } };
                      return { ok: true };
                    },
                  },
                };
                """
            )
            page.goto("https://www.linkedin.com/jobs/search/?keywords=data+analyst")
            page.evaluate(content_src)

            card_count = page.evaluate("() => window.__TEST_API__.collectCards().length")
            assert card_count == 25, f"Expected all 25 cards despite leading /company/ links, got {card_count}"

            # Run a 5-job current_page batch where job #2 throws an error: run must NOT abort,
            # must record job #2 as an issue/skip for report.html, and must finish syncing the remaining 4 external jobs!
            result = page.evaluate(
                """async () => {
                  await window.__TEST_API__.runUnifiedPage({
                    mode: 'current_page',
                    queries: ['__current_page__'],
                    currentIndex: 0,
                    config: { maxJobs: 5, delayMs: 800, filterExperience: true, dryRun: false },
                    userProfile: {},
                    qaMemory: [],
                    stats: {},
                  });
                  return window.__SENT_MESSAGES__;
                }"""
            )

            # All logs must use CONTENT_UNIFIED_LOG (never raw UNIFIED_LOG directly)
            assert not any(m["type"] == "UNIFIED_LOG" for m in result)
            content_logs = [m["data"]["text"] for m in result if m["type"] == "CONTENT_UNIFIED_LOG"]
            assert any("Finished! Scanned: 5" in t for t in content_logs), content_logs

            # Job #2 error must be sent to RECORD_EASY_APPLY_OUTCOME (report.html), not crash the run
            ea_records = [m["payload"] for m in result if m["type"] == "RECORD_EASY_APPLY_OUTCOME"]
            assert len(ea_records) == 1
            assert ea_records[0]["title"] == "Data Analyst 2"
            assert "Simulated detached DOM node" in ea_records[0]["reason"]

            # The remaining 4 external jobs must still be synced
            sync_batches = [m["payload"]["jobs"] for m in result if m["type"] == "SYNC_JOBS"]
            synced_titles = [j["title"] for batch in sync_batches for j in batch]
            assert synced_titles == ["Data Analyst 1", "Data Analyst 3", "Data Analyst 4", "Data Analyst 5"]
            # Must stay on /jobs/search/ (never navigated away to /jobs/view/)
            assert "/jobs/search/" in page.url
        finally:
            browser.close()


def test_background_no_duplicate_logs_and_ownership_awaiting_gate():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    bg_src = (EXT_DIR / "background.js").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page()
            out = page.evaluate(
                """async (code) => {
                  const storage = {};
                  const uiMessages = [];
                  const tabUpdates = [];
                  const listeners = [];
                  window.chrome = {
                    storage: {
                      local: {
                        async get(k) {
                          if (typeof k === 'string') return { [k]: storage[k] };
                          if (Array.isArray(k)) return Object.fromEntries(k.map(x => [x, storage[x]]));
                          return { ...storage };
                        },
                        async set(v) { Object.assign(storage, v); },
                      },
                    },
                    runtime: {
                      onMessage: { addListener(fn) { listeners.push(fn); } },
                      onInstalled: { addListener() {} },
                      sendMessage(msg) { uiMessages.push(msg); return Promise.resolve({ ok: true }); },
                      lastError: null,
                    },
                    tabs: {
                      onRemoved: { addListener() {} },
                      async query() { return [{ id: 10, active: true, url: 'https://www.linkedin.com/jobs/view/999/' }]; },
                      async update(tabId, info) { tabUpdates.push({ tabId, info }); },
                      sendMessage() {},
                    },
                    scripting: { async executeScript() { return []; } },
                    sidePanel: { async setPanelBehavior() {} },
                  };
                  eval(code);
                  const listener = listeners[0];
                  const send = (msg, sender = {}) => new Promise(res => {
                    let settled = false;
                    const done = (v) => { if (!settled) { settled = true; res(v); } };
                    const ret = listener(msg, sender, done);
                    if (ret !== true) done(ret);
                  });

                  // 1. Start auto_roles from /jobs/view/999/ -> must update tab URL directly without awaitingInitialMessage race
                  const startRes = await send({
                    type: 'START_UNIFIED_RUN',
                    queries: ['business analyst', 'data analyst'],
                    config: { mode: 'auto_roles', location: 'India', dateRange: 'Past 7 days' },
                  });
                  const ownerOk = await send({ type: 'CHECK_UNIFIED_OWNERSHIP' }, { tab: { id: 10 } });

                  // 2. Relay CONTENT_UNIFIED_LOG once to UI, ignore non-tab UNIFIED_LOG echo
                  await send({ type: 'CONTENT_UNIFIED_LOG', data: { text: 'Hello once', level: 'info' } }, { tab: { id: 10 } });
                  const echoed = await send({ type: 'UNIFIED_LOG', data: { text: 'Already from bg', level: 'info' } }, {});

                  return {
                    startOk: startRes.ok,
                    tabUpdates,
                    ownerOk: ownerOk.ok,
                    uiLogs: uiMessages.filter(m => m.type === 'UNIFIED_LOG').map(m => m.data.text),
                    echoed,
                  };
                }""",
                bg_src,
            )
            assert out["startOk"] is True
            assert len(out["tabUpdates"]) == 1
            assert "keywords=business+analyst" in out["tabUpdates"][0]["info"]["url"]
            assert out["ownerOk"] is True
            assert out["uiLogs"] == ["Hello once"]
            assert out["echoed"] is False
        finally:
            browser.close()


def test_virtualized_list_loads_all_25_cards_and_ignores_feedback_dialogs():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    content_src = content_src.replace(
        "  function isLinkedInJobsUrl()",
        "  window.__TEST_API__ = { loadCards, collectCards, findActiveEasyApplyContainer, detailTitle, isUiNoiseTitle };\n  function isLinkedInJobsUrl()",
    )

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 700})
            page.route(
                "https://www.linkedin.com/jobs/search/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <!-- Unrelated visible LinkedIn Send Feedback dialog that must be ignored -->
                    <div role="dialog" style="position:fixed;right:10px;bottom:10px;width:240px;height:120px;">
                      <h2>Send Feedback</h2>
                      <button type="button">Close</button>
                    </div>
                    <!-- Outer wrapper has overflow:visible (NOT scrollable); inner .jobs-search-results-list scrolls -->
                    <div class="scaffold-layout__list" style="width:420px;height:500px;overflow-y:visible;">
                      <div class="jobs-search-results-list" id="scroller" style="height:500px;overflow-y:auto;">
                        <ul class="scaffold-layout__list-container" id="cards"></ul>
                      </div>
                    </div>
                    <div class="jobs-search__job-details--container">
                      <h2>Send Feedback</h2>
                      <div class="job-details-jobs-unified-top-card">
                        <h1 class="job-details-jobs-unified-top-card__job-title">Business Analyst</h1>
                      </div>
                    </div>
                    <script>
                      const ul = document.getElementById('cards');
                      const scroller = document.getElementById('scroller');
                      // Insert a feedback promo <li> + 25 virtualized job <li> slots (only top 3 hydrated initially)
                      const fb = document.createElement('li');
                      fb.className = 'scaffold-layout__list-item';
                      fb.innerHTML = '<div data-test-feedback="1">Are these results helpful? <a href="https://www.linkedin.com/jobs/search/">Send Feedback</a></div>';
                      ul.appendChild(fb);

                      const slots = [];
                      for (let i = 1; i <= 25; i++) {
                        const li = document.createElement('li');
                        li.className = 'scaffold-layout__list-item';
                        li.setAttribute('data-occludable-job-id', String(4491000000 + i));
                        li.style.height = '150px';
                        ul.appendChild(li);
                        slots.push({ li, i });
                      }
                      function hydrateVisible() {
                        const top = scroller.scrollTop;
                        const bot = top + scroller.clientHeight + 160;
                        for (const { li, i } of slots) {
                          if (li.offsetTop < bot && li.offsetTop + 150 >= top - 160 && !li.dataset.hydrated) {
                            li.dataset.hydrated = '1';
                            li.innerHTML = `<div class="job-card-container"><a href="/jobs/view/${4491000000 + i}/">Business Analyst ${i}</a><div>Corp ${i}</div></div>`;
                          }
                        }
                      }
                      scroller.addEventListener('scroll', hydrateVisible);
                      hydrateVisible();
                    </script>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.chrome = {
                  storage: { local: { async get() { return {}; }, async set() {} } },
                  runtime: {
                    onMessage: { addListener() {} },
                    async sendMessage() { return { ok: false }; },
                  },
                };
                """
            )
            page.goto("https://www.linkedin.com/jobs/search/?keywords=business+analyst")
            page.evaluate(content_src)

            res = page.evaluate(
                """async () => {
                  const initial = window.__TEST_API__.collectCards().length;
                  const loaded = await window.__TEST_API__.loadCards(40, null, null);
                  const activeModal = window.__TEST_API__.findActiveEasyApplyContainer();
                  const title = window.__TEST_API__.detailTitle(document.querySelector('.jobs-search__job-details--container'));
                  return {
                    initial,
                    loadedCount: loaded.length,
                    hasFeedback: loaded.some(c => /send feedback/i.test(c.fallback?.title || '')),
                    activeModal: activeModal ? activeModal.type : null,
                    title,
                  };
                }"""
            )
            assert res["initial"] <= 6
            assert res["loadedCount"] == 25, f"Expected all 25 virtualized cards to load, got {res['loadedCount']}"
            assert res["hasFeedback"] is False
            assert res["activeModal"] is None
            assert res["title"] == "Business Analyst"
        finally:
            browser.close()


def test_current_page_never_follows_company_page_links_and_saves_directly_from_jobs_page():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    assert "  function isLinkedInJobsUrl()" in content_src
    content_src = content_src.replace(
        "  function isLinkedInJobsUrl()",
        "  window.__TEST_API__ = { collectCards, findSeeMoreJobs, clickCard, runUnifiedPage, getDetailRoot };\n  function isLinkedInJobsUrl()",
    )

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page()
            page.route(
                "https://www.linkedin.com/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <header><nav>Top Nav</nav></header>
                    <main>
                      <section class="jobs-home-picks">
                        <a href="https://www.linkedin.com/company/pwc/jobs/" class="outside-company-more">Show more</a>
                        <a href="https://www.linkedin.com/company/ey/life/" class="outside-company-life">See more jobs</a>
                        <div class="sdui-feed-item" id="card-1">
                          <div>
                            <a href="https://www.linkedin.com/jobs/view/4490001001/">Business Analyst</a>
                            <div><a href="https://www.linkedin.com/company/pwc-india/">PwC India</a></div>
                            <div>Mumbai, Maharashtra, India</div>
                          </div>
                        </div>
                        <div class="sdui-feed-item" id="card-2">
                          <div>
                            <a href="https://www.linkedin.com/jobs/view/4490001002/">Data Analyst</a>
                            <div><a href="https://www.linkedin.com/company/ey-india/">EY India</a></div>
                            <div>Bengaluru, Karnataka, India (Hybrid)</div>
                            <div>with verification</div>
                          </div>
                        </div>
                        <div class="sdui-feed-item" id="card-3">
                          <div>
                            <a href="https://www.linkedin.com/jobs/view/4490001003/">Product Analyst</a>
                            <div><a href="https://www.linkedin.com/company/deloitte-india/">Deloitte India</a></div>
                            <div>Pune, India</div>
                          </div>
                        </div>
                        <div class="sdui-feed-item" id="card-4">
                          <div>
                            <a href="https://www.linkedin.com/jobs/view/4490001004/">Junior Analyst</a>
                            <div><a href="https://www.linkedin.com/company/accenture-india/">Accenture India</a></div>
                            <div>Chennai, India</div>
                            <div>Easy Apply</div>
                          </div>
                        </div>
                        <div class="sdui-feed-item" id="card-5">
                          <div>
                            <a href="https://www.linkedin.com/jobs/view/4490001005/">BI Analyst</a>
                            <div><a href="https://www.linkedin.com/company/kpmg-india/">KPMG India</a></div>
                            <div>Gurugram, India</div>
                          </div>
                        </div>
                      </section>
                    </main>
                    <script>
                      window.__COMPANY_LINK_CLICKED__ = false;
                      document.querySelectorAll("a[href*='/company/']").forEach((a) => {
                        a.addEventListener("click", (ev) => {
                          ev.preventDefault();
                          window.__COMPANY_LINK_CLICKED__ = true;
                        });
                      });
                    </script>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.__SENT_MESSAGES__ = [];
                window.chrome = {
                  storage: { local: { async get() { return {}; }, async set() {} } },
                  runtime: {
                    onMessage: { addListener() {} },
                    async sendMessage(msg) {
                      window.__SENT_MESSAGES__.push(msg);
                      if (msg.type === 'UNIFIED_PROGRESS' && msg.data?.pendingSingleJobId === '4490001001') {
                        const c5 = document.getElementById('card-5');
                        if (c5) c5.remove();
                      }
                      if (msg.type === 'CHECK_UNIFIED_OWNERSHIP') return { ok: false };
                      if (msg.type === 'CHECK_JOB') return { ok: true, data: { hard_reject: false } };
                      if (msg.type === 'SYNC_JOBS') {
                        return { ok: true, data: { added: (msg.payload?.jobs || []).length, duplicates: 0, rejected: 0 } };
                      }
                      if (msg.type === 'RECORD_EASY_APPLY_OUTCOME') return { ok: true, data: { saved: true } };
                      return { ok: true };
                    },
                  },
                };
                """
            )
            page.goto("https://www.linkedin.com/jobs/")
            page.evaluate(content_src)

            pre = page.evaluate(
                """() => {
                  const cards = window.__TEST_API__.collectCards();
                  const seeMore = window.__TEST_API__.findSeeMoreJobs();
                  const detail = window.__TEST_API__.getDetailRoot();
                  if (cards[0]) window.__TEST_API__.clickCard(cards[0], false);
                  return {
                    cardCount: cards.length,
                    seeMoreIsNull: seeMore === null,
                    detailIsNull: detail === null,
                    companyClickedDuringClickCard: window.__COMPANY_LINK_CLICKED__,
                    innerTexts: cards.map(c => c.innerText),
                  };
                }"""
            )
            assert pre["cardCount"] == 5, pre
            assert pre["seeMoreIsNull"] is True
            assert pre["detailIsNull"] is True
            assert pre["companyClickedDuringClickCard"] is False

            msgs = page.evaluate(
                """async () => {
                  await window.__TEST_API__.runUnifiedPage({
                    mode: 'current_page',
                    queries: ['__current_page__'],
                    currentIndex: 0,
                    config: { maxJobs: 10, delayMs: 800, filterExperience: false, dryRun: false },
                    userProfile: {},
                    qaMemory: [],
                    stats: {},
                  });
                  return {
                    companyClicked: window.__COMPANY_LINK_CLICKED__,
                    url: window.location.href,
                    msgs: window.__SENT_MESSAGES__,
                  };
                }"""
            )

            assert msgs["companyClicked"] is False
            assert msgs["url"] == "https://www.linkedin.com/jobs/"

            sync_jobs = [
                j
                for m in msgs["msgs"]
                if m["type"] == "SYNC_JOBS"
                for j in m["payload"]["jobs"]
            ]
            by_title = {j["title"]: j for j in sync_jobs}
            assert set(by_title.keys()) == {"Business Analyst", "Data Analyst", "Product Analyst", "BI Analyst"}
            assert by_title["Business Analyst"]["company"] == "PwC India"
            assert by_title["Data Analyst"]["company"] == "EY India"
            assert by_title["Data Analyst"]["company_verified"] is True
            assert by_title["Data Analyst"]["work_mode"] == "Hybrid"
            assert by_title["Product Analyst"]["company"] == "Deloitte India"
            assert by_title["BI Analyst"]["company"] == "KPMG India"

            ea_outcomes = [m["payload"] for m in msgs["msgs"] if m["type"] == "RECORD_EASY_APPLY_OUTCOME"]
            assert len(ea_outcomes) == 1
            assert ea_outcomes[0]["title"] == "Junior Analyst"
            assert ea_outcomes[0]["company"] == "Accenture India"
            assert ea_outcomes[0]["issue_kind"] == "needs_you"

            logs = [m["data"]["text"] for m in msgs["msgs"] if m["type"] == "CONTENT_UNIFIED_LOG"]
            assert not any("card disappeared while scrolling" in t for t in logs), logs
            assert any("Finished! Scanned: 5" in t for t in logs), logs
        finally:
            browser.close()


def _install_persistent_bg_bridge(page, initial_run: dict):
    """Persist unified run state across real browser reloads via Playwright expose_function."""
    state = {"run": dict(initial_run), "messages": []}

    def dispatch(msg):
        state["messages"].append(msg)
        mtype = msg.get("type")
        if mtype == "CHECK_UNIFIED_OWNERSHIP":
            run = state["run"]
            ok = bool(run.get("running") and not run.get("stopRequested"))
            return {"ok": ok, "run": run if ok else None}
        if mtype == "UPDATE_UNIFIED_RUN":
            patch = msg.get("patch") or {}
            run = state["run"]
            if patch.get("stats"):
                run["stats"] = {**(run.get("stats") or {}), **patch["stats"]}
                patch = {k: v for k, v in patch.items() if k != "stats"}
            run.update(patch)
            return {"ok": True, "run": run}
        if mtype == "CHECK_JOB":
            return {"ok": True, "data": {"hard_reject": False}}
        if mtype == "SYNC_JOBS":
            jobs = (msg.get("payload") or {}).get("jobs") or []
            return {"ok": True, "data": {"added": len(jobs), "duplicates": 0, "rejected": 0}}
        if mtype == "RECORD_EASY_APPLY_OUTCOME":
            return {"ok": True, "data": {"saved": True}}
        return {"ok": True}

    page.expose_function("__pyBgDispatch", dispatch)
    page.add_init_script(
        """
        window.chrome = {
          storage: { local: { async get() { return {}; }, async set() {} } },
          runtime: {
            onMessage: { addListener() {} },
            async sendMessage(msg) {
              return await window.__pyBgDispatch(msg);
            },
          },
        };
        """
    )
    return state


def test_current_page_spa_single_job_navigation_returns_to_start_page_and_continues():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    start_url = "https://www.linkedin.com/jobs/collections/recommended/"

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 900, "height": 750})
            state = _install_persistent_bg_bridge(
                page,
                {
                    "serial": 1001,
                    "boundTabId": 1,
                    "running": True,
                    "paused": False,
                    "stopRequested": False,
                    "awaitingInitialMessage": False,
                    "mode": "current_page",
                    "queries": ["__current_page__"],
                    "currentIndex": 0,
                    "queryProcessed": 0,
                    "pageTurns": 0,
                    "startPageUrl": start_url,
                    "returnSearchUrl": start_url,
                    "pendingSingleJobId": "",
                    "pendingSingleCardKey": "",
                    "singleViewHops": 0,
                    "seenJobIds": [],
                    "config": {"maxJobs": 10, "delayMs": 800, "filterExperience": False, "autoSubmit": True, "dryRun": False},
                    "userProfile": {"firstName": "Test", "lastName": "User", "email": "t@example.com", "phone": "9999999999"},
                    "qaMemory": [],
                    "stats": {},
                },
            )

            visited_urls = []

            def handle_route(route):
                url = route.request.url
                visited_urls.append(url)
                if "/jobs/collections/recommended/" in url:
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="""<!doctype html><html><body>
                        <main id="app">
                          <div class="scaffold-layout__list">
                            <ul class="scaffold-layout__list-container" id="cards">
                              <li class="scaffold-layout__list-item" data-occludable-job-id="4490002001">
                                <div class="job-card-container">
                                  <a class="job-card-list__title" href="https://www.linkedin.com/jobs/view/4490002001/">Data Analyst 1</a>
                                  <div class="job-card-container__company-name">Alpha Analytics</div>
                                  <div>Bengaluru, India</div>
                                </div>
                              </li>
                              <li class="scaffold-layout__list-item" data-occludable-job-id="4490002002">
                                <div class="job-card-container">
                                  <a class="job-card-list__title" href="https://www.linkedin.com/jobs/view/4490002002/">Business Analyst 2</a>
                                  <div class="job-card-container__company-name">Beta Corp</div>
                                  <div>Pune, India</div>
                                </div>
                              </li>
                              <li class="scaffold-layout__list-item" data-occludable-job-id="4490002003">
                                <div class="job-card-container">
                                  <a class="job-card-list__title" href="https://www.linkedin.com/jobs/view/4490002003/">BI Analyst 3</a>
                                  <div class="job-card-container__company-name">Gamma Systems</div>
                                  <div>Hyderabad, India</div>
                                </div>
                              </li>
                            </ul>
                          </div>
                        </main>
                        <script>
                          // Single-column LinkedIn SPA: clicking any card navigates via pushState to /jobs/view/<id>/
                          // and unmounts all other job cards (no split pane)!
                          document.querySelectorAll('a.job-card-list__title').forEach((a) => {
                            a.addEventListener('click', (ev) => {
                              ev.preventDefault();
                              const href = a.getAttribute('href');
                              const id = href.match(/(\\d+)/)[1];
                              const title = a.textContent;
                              const company = a.parentElement.querySelector('.job-card-container__company-name').textContent;
                              history.pushState({}, '', '/jobs/view/' + id + '/');
                              document.getElementById('app').innerHTML = `
                                <div class="jobs-details__main-content">
                                  <div class="job-details-jobs-unified-top-card">
                                    <h1 class="job-details-jobs-unified-top-card__job-title">${title}</h1>
                                    <a class="job-details-jobs-unified-top-card__company-name" href="/company/x/">${company}</a>
                                    <a href="https://careers.example.com/apply/${id}">Apply</a>
                                  </div>
                                  <div id="job-details">Full detailed SQL Python Power BI analytics job description for ${title} at ${company}.</div>
                                </div>`;
                            });
                          });
                        </script>
                        </body></html>""",
                    )
                else:
                    route.fulfill(status=200, content_type="text/html", body="<html><body>Fallback</body></html>")

            page.route("https://www.linkedin.com/**", handle_route)
            page.on("load", lambda _p: page.evaluate(content_src))
            page.goto(start_url)

            for _ in range(120):
                if not state["run"]["running"]:
                    break
                page.wait_for_timeout(150)

            assert state["run"]["running"] is False
            assert state["run"]["phase"] == "done"
            assert state["run"]["stats"]["scanned"] == 3
            assert page.url == start_url

            synced = [
                j["title"]
                for m in state["messages"]
                if m["type"] == "SYNC_JOBS"
                for j in m["payload"]["jobs"]
            ]
            assert synced == ["Data Analyst 1", "Business Analyst 2", "BI Analyst 3"]
            assert visited_urls.count(start_url) == 4
        finally:
            browser.close()


def test_current_page_full_reload_to_single_job_page_returns_without_double_counting():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    start_url = "https://www.linkedin.com/company/acme-corp/jobs/"

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 950, "height": 750})
            state = _install_persistent_bg_bridge(
                page,
                {
                    "serial": 1002,
                    "boundTabId": 1,
                    "running": True,
                    "paused": False,
                    "stopRequested": False,
                    "awaitingInitialMessage": False,
                    "mode": "current_page",
                    "queries": ["__current_page__"],
                    "currentIndex": 0,
                    "queryProcessed": 0,
                    "pageTurns": 0,
                    "startPageUrl": start_url,
                    "returnSearchUrl": start_url,
                    "pendingSingleJobId": "",
                    "pendingSingleCardKey": "",
                    "singleViewHops": 0,
                    "seenJobIds": [],
                    "config": {"maxJobs": 2, "delayMs": 800, "filterExperience": False, "autoSubmit": True, "dryRun": False},
                    "userProfile": {},
                    "qaMemory": [],
                    "stats": {},
                },
            )

            jobs_meta = {
                "4490003001": ("Product Analyst A", "Acme Corp"),
                "4490003002": ("Data Analyst B", "Acme Corp"),
            }

            def handle_route(route):
                url = route.request.url
                if "/company/acme-corp/jobs/" in url:
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="""<!doctype html><html><body>
                        <div class="scaffold-layout__list">
                          <ul class="scaffold-layout__list-container">
                            <li class="scaffold-layout__list-item" data-occludable-job-id="4490003001">
                              <div class="job-card-container">
                                <a class="job-card-list__title" href="https://www.linkedin.com/jobs/view/4490003001/">Product Analyst A</a>
                                <div class="job-card-container__company-name">Acme Corp</div>
                                <div>Mumbai, India</div>
                              </div>
                            </li>
                            <li class="scaffold-layout__list-item" data-occludable-job-id="4490003002">
                              <div class="job-card-container">
                                <a class="job-card-list__title" href="https://www.linkedin.com/jobs/view/4490003002/">Data Analyst B</a>
                                <div class="job-card-container__company-name">Acme Corp</div>
                                <div>Pune, India</div>
                              </div>
                            </li>
                          </ul>
                        </div>
                        <div class="jobs-search__job-details--container">
                          <div class="job-details-jobs-unified-top-card"><h1>Select a role</h1></div>
                        </div>
                        <script>
                          // Simulate full page navigation when clicking any job card link
                          document.querySelectorAll('a.job-card-list__title').forEach((a) => {
                            a.addEventListener('click', (ev) => {
                              ev.preventDefault();
                              window.location.assign(a.getAttribute('href'));
                            });
                          });
                        </script>
                        </body></html>""",
                    )
                elif "/jobs/view/" in url:
                    jid = url.split("/jobs/view/")[1].strip("/")
                    title, comp = jobs_meta[jid]
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=f"""<!doctype html><html><body>
                        <div class="jobs-details__main-content">
                          <div class="job-details-jobs-unified-top-card">
                            <h1 class="job-details-jobs-unified-top-card__job-title">{title}</h1>
                            <a class="job-details-jobs-unified-top-card__company-name" href="/company/acme-corp/">{comp}</a>
                            <a href="https://careers.acme.example/jobs/{jid}">Apply</a>
                          </div>
                          <div id="job-details">Analytics SQL Python Power BI role {title} at {comp} with full description.</div>
                        </div>
                        </body></html>""",
                    )
                else:
                    route.fulfill(status=200, content_type="text/html", body="<html></html>")

            page.route("https://www.linkedin.com/**", handle_route)
            page.on("load", lambda _p: page.evaluate(content_src))
            page.goto(start_url)

            for _ in range(120):
                if not state["run"]["running"]:
                    break
                page.wait_for_timeout(150)

            assert state["run"]["running"] is False
            assert state["run"]["phase"] == "done"
            assert state["run"]["stats"]["scanned"] == 2
            assert state["run"]["queryProcessed"] == 2
            assert page.url == start_url

            synced = [
                j["title"]
                for m in state["messages"]
                if m["type"] == "SYNC_JOBS"
                for j in m["payload"]["jobs"]
            ]
            assert synced == ["Product Analyst A", "Data Analyst B"]
        finally:
            browser.close()


def test_full_page_scans_all_cards_before_paginating_with_wrapper_and_sdui_cards():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    assert "  function isLinkedInJobsUrl()" in content_src
    content_src = content_src.replace(
        "  function isLinkedInJobsUrl()",
        "  window.__TEST_API__ = { collectCards, runUnifiedPage };\n  function isLinkedInJobsUrl()",
    )

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.route(
                "https://www.linkedin.com/jobs/search/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <div class="scaffold-layout__list" style="width:420px;height:650px;overflow-y:auto;">
                      <!-- Wrapper class/attr that previously collapsed all child cards into 1 -->
                      <div class="job-card-list" data-view-name="job-card-list" id="list-wrap"></div>
                      <button type="button" id="next-btn" aria-label="View next page">Next</button>
                    </div>
                    <div class="jobs-search__job-details--container" style="margin-left:440px;">
                      <div class="job-details-jobs-unified-top-card">
                        <h1 class="job-details-jobs-unified-top-card__job-title">Initial</h1>
                        <a class="job-details-jobs-unified-top-card__company-name" href="/company/init/">Init</a>
                        <div id="apply-wrap"></div>
                      </div>
                      <div id="job-details">Initial description long enough to pass forty characters easily.</div>
                    </div>
                    <script>
                      const wrap = document.getElementById('list-wrap');
                      let currentPage = 1;
                      function renderPage(pg) {
                        currentPage = pg;
                        wrap.innerHTML = '';
                        const count = pg === 1 ? 4 : 3;
                        for (let i = 1; i <= count; i++) {
                          const title = `P${pg} Role ${i}`;
                          const company = `P${pg} Corp ${i}`;
                          const id = String(pg * 1000000 + i);
                          const card = document.createElement('div');
                          card.setAttribute('data-view-name', 'job-search-job-card');
                          card.style.height = '100px';
                          // Only card 1 on each page has an <a> job link; cards 2..N are pure SDUI cards without <a> or data-job-id
                          if (i === 1) {
                            card.innerHTML = `<a href="https://www.linkedin.com/jobs/view/${id}/">${title}</a><div>${company}</div><div>Bengaluru, India</div>`;
                          } else {
                            card.innerHTML = `<div role="button"><strong>${title}</strong><div>${company}</div><div>Pune, India</div></div>`;
                          }
                          card.addEventListener('click', (ev) => {
                            ev.preventDefault();
                            document.querySelector('h1.job-details-jobs-unified-top-card__job-title').textContent = title;
                            document.querySelector('.job-details-jobs-unified-top-card__company-name').textContent = company;
                            document.querySelector('#apply-wrap').innerHTML = `<a href="https://careers.example.com/${id}">Apply</a>`;
                            document.querySelector('#job-details').textContent = `Detailed SQL Python Power BI analytics role ${title} at ${company}.`;
                          });
                          wrap.appendChild(card);
                        }
                        if (pg === 2) {
                          document.getElementById('next-btn').disabled = true;
                        }
                      }
                      document.getElementById('next-btn').addEventListener('click', () => {
                        if (currentPage === 1) renderPage(2);
                      });
                      renderPage(1);
                    </script>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.__SENT_MESSAGES__ = [];
                window.chrome = {
                  storage: { local: { async get() { return {}; }, async set() {} } },
                  runtime: {
                    onMessage: { addListener() {} },
                    async sendMessage(msg) {
                      window.__SENT_MESSAGES__.push(msg);
                      if (msg.type === 'CHECK_UNIFIED_OWNERSHIP') return { ok: false };
                      if (msg.type === 'CHECK_JOB') return { ok: true, data: { hard_reject: false } };
                      if (msg.type === 'SYNC_JOBS') {
                        return { ok: true, data: { added: (msg.payload?.jobs || []).length, duplicates: 0, rejected: 0 } };
                      }
                      return { ok: true };
                    },
                  },
                };
                """
            )
            page.goto("https://www.linkedin.com/jobs/search/?keywords=analyst")
            page.evaluate(content_src)

            page1_count = page.evaluate("() => window.__TEST_API__.collectCards().length")
            assert page1_count == 4, f"Expected all 4 cards on page 1, got {page1_count}"

            msgs = page.evaluate(
                """async () => {
                  await window.__TEST_API__.runUnifiedPage({
                    mode: 'current_page',
                    queries: ['__current_page__'],
                    currentIndex: 0,
                    config: { maxJobs: 20, delayMs: 800, filterExperience: false, dryRun: false },
                    userProfile: {},
                    qaMemory: [],
                    stats: {},
                  });
                  return window.__SENT_MESSAGES__;
                }"""
            )

            logs = [m["data"]["text"] for m in msgs if m["type"] == "CONTENT_UNIFIED_LOG"]
            assert any("Found 4 job card(s) on page 1." in t for t in logs), logs
            assert any("Moving to page 2..." in t for t in logs), logs
            assert any("Found 3 job card(s) on page 2." in t for t in logs), logs
            assert any("Finished! Scanned: 7" in t for t in logs), logs

            synced_titles = [
                j["title"]
                for m in msgs
                if m["type"] == "SYNC_JOBS"
                for j in m["payload"]["jobs"]
            ]
            assert synced_titles == [
                "P1 Role 1", "P1 Role 2", "P1 Role 3", "P1 Role 4",
                "P2 Role 1", "P2 Role 2", "P2 Role 3",
            ]
        finally:
            browser.close()


def test_collect_cards_ignores_company_urn_collision_and_uses_structural_sibling_fallback():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    assert "  function isLinkedInJobsUrl()" in content_src
    content_src = content_src.replace(
        "  function isLinkedInJobsUrl()",
        "  window.__TEST_API__ = { collectCards, getCardId, parseDetail, getDetailRoot, summarizeListDomDiag };\n  function isLinkedInJobsUrl()",
    )

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.route(
                "https://www.linkedin.com/jobs/search/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <div id="left-pane" style="width:420px;height:650px;overflow-y:auto;">
                      <div id="sdui-list">
                        <!-- Card 1 has an <a> link AND a company data-entity-urn that must NOT collide across cards -->
                        <div class="_x1" data-entity-urn="urn:li:company:1073000" style="height:100px;">
                          <a href="https://www.linkedin.com/jobs/view/4490005001/">Analyst Forensics Mumbai</a>
                          <div>EY</div>
                          <div>Mumbai, India</div>
                        </div>
                        <!-- Cards 2..4 use obfuscated SDUI markup without job-card classes or <a> links -->
                        <div class="_x1" data-entity-urn="urn:li:company:1073000" role="button" style="height:100px;">
                          <div><strong>Analyst TAX CHS Mumbai</strong></div>
                          <div>EY</div>
                          <div>Mumbai, India</div>
                        </div>
                        <div class="_x1" data-entity-urn="urn:li:company:1073000" role="button" style="height:100px;">
                          <div><strong>Analyst TAX FS Mumbai</strong></div>
                          <div>EY</div>
                          <div>Mumbai, India</div>
                        </div>
                        <div class="_x1" data-entity-urn="urn:li:company:1073000" role="button" style="height:100px;">
                          <div><strong>Associate Analyst TMT Mumbai</strong></div>
                          <div>EY</div>
                          <div>Mumbai, India</div>
                        </div>
                      </div>
                      <button type="button" aria-label="View next page">Next</button>
                    </div>
                    <main id="detail-main" style="margin-left:440px;">
                      <div>
                        <div class="top-header">
                          <h1>Analyst Forensics Mumbai</h1>
                          <a href="https://www.linkedin.com/company/ernstandyoung/">EY</a>
                          <a href="https://ey.example.com/apply/1">Apply</a>
                        </div>
                        <div class="wrapper-gap-1"><div><div><div><div><div><div><div><div>
                          <div id="job-details">Full EY Forensics SQL Python Power BI analytics role description.</div>
                        </div></div></div></div></div></div></div></div>
                      </div>
                    </main>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.chrome = {
                  storage: { local: { async get() { return {}; }, async set() {} } },
                  runtime: { onMessage: { addListener() {} }, async sendMessage() { return { ok: false }; } },
                };
                """
            )
            page.goto("https://www.linkedin.com/jobs/search/?f_C=1073")
            page.evaluate(content_src)

            res = page.evaluate(
                """async () => {
                  const cards = window.__TEST_API__.collectCards();
                  const card0Id = window.__TEST_API__.getCardId(cards[0]);
                  const diag = window.__TEST_API__.summarizeListDomDiag(cards);
                  return {
                    count: cards.length,
                    card0Id,
                    texts: cards.map(c => c.innerText.split('\\n')[0].trim()),
                    diag,
                  };
                }"""
            )
            assert res["count"] == 4, res
            assert res["card0Id"] == "4490005001", res
            assert res["texts"] == [
                "Analyst Forensics Mumbai",
                "Analyst TAX CHS Mumbai",
                "Analyst TAX FS Mumbai",
                "Associate Analyst TMT Mumbai",
            ]

            # Also verify single-job-view company extraction when #job-details is deeply nested away from main company link
            page.route(
                "https://www.linkedin.com/jobs/view/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <main>
                      <section class="header-wrap">
                        <h1>Analyst TAX CHS Mumbai</h1>
                        <a href="https://www.linkedin.com/company/ernstandyoung/">EY</a>
                        <a href="https://ey.example.com/apply/2">Apply</a>
                      </section>
                      <div><div><div><div><div><div><div><div>
                        <div id="job-details">Detailed EY Tax analytics role with SQL Python and Excel requirements.</div>
                      </div></div></div></div></div></div></div></div>
                    </main>
                    </body></html>""",
                ),
            )
            page.goto("https://www.linkedin.com/jobs/view/4490005002/")
            page.evaluate(content_src)
            parsed = page.evaluate(
                """async () => {
                  const root = window.__TEST_API__.getDetailRoot();
                  return await window.__TEST_API__.parseDetail(root, null, true, null, null);
                }"""
            )
            assert parsed["company"] == "EY", parsed
            assert "ernstandyoung" in parsed["company_url"], parsed
        finally:
            browser.close()


def test_load_cards_finds_all_sdui_siblings_beyond_two_explicit_cards_and_picks_real_scroller():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    assert "  function isLinkedInJobsUrl()" in content_src
    content_src = content_src.replace(
        "  function isLinkedInJobsUrl()",
        "  window.__TEST_API__ = { collectCards, loadCards, findScrollableListContainer };\n  function isLinkedInJobsUrl()",
    )

    with sync_playwright() as p:
        browser = _launch_edge(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 720})
            page.route(
                "https://www.linkedin.com/jobs/search/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body style="margin:0;height:100vh;overflow:hidden;">
                    <div id="two-pane" style="display:flex;height:100vh;">
                      <div id="real-scroller" style="width:420px;height:680px;overflow-y:auto;">
                        <div id="list-box"></div>
                      </div>
                      <div class="jobs-search__job-details--container" style="flex:1;">
                        <div class="job-details-jobs-unified-top-card"><h1>Data Analyst 1</h1></div>
                        <div id="job-details">SQL Python Power BI analytics role description long enough.</div>
                      </div>
                    </div>
                    <script>
                      const box = document.getElementById('list-box');
                      const scroller = document.getElementById('real-scroller');
                      const slots = [];
                      for (let i = 1; i <= 12; i++) {
                        const slot = document.createElement('div');
                        slot.style.height = '140px';
                        // Give card 1 a tiny 25px overflow child wrapper to verify findScrollableListContainer ignores tiny scrollers
                        if (i <= 2) {
                          slot.innerHTML = `<div style="height:130px;overflow-y:auto;"><div style="height:155px;"><a href="https://www.linkedin.com/jobs/view/${4490008000 + i}/">Data Analyst ${i}</a><div>Corp ${i}</div><div>Bengaluru, India</div></div></div>`;
                          slot.dataset.hydrated = '1';
                        }
                        box.appendChild(slot);
                        slots.push({ slot, i });
                      }
                      function hydrate() {
                        const top = scroller.scrollTop;
                        const bot = top + scroller.clientHeight + 120;
                        for (const { slot, i } of slots) {
                          if (!slot.dataset.hydrated && slot.offsetTop < bot) {
                            slot.dataset.hydrated = '1';
                            // Pure SDUI cards without <a> or data-job-id
                            slot.setAttribute('role', 'button');
                            slot.innerHTML = `<strong>Business Analyst ${i}</strong><div>Corp ${i}</div><div>Pune, India</div>`;
                          }
                        }
                      }
                      scroller.addEventListener('scroll', hydrate);
                      hydrate();
                    </script>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.chrome = {
                  storage: { local: { async get() { return {}; }, async set() {} } },
                  runtime: { onMessage: { addListener() {} }, async sendMessage() { return { ok: false }; } },
                };
                """
            )
            page.goto("https://www.linkedin.com/jobs/search/?keywords=analyst")
            page.evaluate(content_src)

            res = page.evaluate(
                """async () => {
                  const initialCards = window.__TEST_API__.collectCards();
                  const scroller = window.__TEST_API__.findScrollableListContainer(initialCards[0]);
                  const loaded = await window.__TEST_API__.loadCards(25, null, null);
                  return {
                    initialCount: initialCards.length,
                    scrollerId: scroller ? scroller.id : null,
                    loadedCount: loaded.length,
                    completionReason: loaded.completionReason,
                  };
                }"""
            )
            assert res["initialCount"] >= 5, res
            assert res["scrollerId"] == "real-scroller", res
            assert res["loadedCount"] == 12, res
        finally:
            browser.close()
