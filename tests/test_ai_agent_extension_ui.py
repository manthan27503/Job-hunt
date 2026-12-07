"""End-to-end Playwright UI & DOM tests for improved ai-agent-extension."""

from __future__ import annotations

from pathlib import Path

import pytest

EXT_DIR = Path(__file__).resolve().parent.parent / "ai-agent-extension"


def _launch_browser(playwright):
    for kwargs in ({"channel": "msedge"}, {}):
        try:
            return playwright.chromium.launch(**kwargs)
        except Exception:  # noqa: BLE001
            continue
    pytest.skip("No Chromium/Edge browser available for Playwright tests")


def test_content_extracts_long_labels_numeric_constraints_and_pincode():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = (EXT_DIR / "content.js").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.route(
                "https://boards.greenhouse.io/capco/jobs/8401799",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <main>
                      <h1>Business Analyst</h1>
                      <form>
                        <div class="field">
                          <label for="exp_dec">How many total years of professional experience do you have working with SQL and PostgreSQL? *</label>
                          <input id="exp_dec" type="number" step="0.5" min="0" required />
                          <span class="hint">Decimals like 0.5 allowed</span>
                        </div>
                        <div class="field">
                          <label for="exp_int">Total years of full-time work experience *</label>
                          <input id="exp_int" type="number" step="1" min="0" required />
                          <span class="hint">Whole number only</span>
                        </div>
                        <div class="field">
                          <label for="pin_code">Postal PIN Code *</label>
                          <input id="pin_code" type="text" maxlength="6" required />
                        </div>
                        <div class="field">
                          <label for="atm_pin">Security PIN *</label>
                          <input id="atm_pin" type="text" required />
                        </div>
                        <div class="field">
                          <label for="exp_sel">Experience Range *</label>
                          <select id="exp_sel">
                            <option value="">Select...</option>
                            <option value="0">0 - 1 years</option>
                            <option value="1">1 - 3 years</option>
                            <option value="10">10+ years</option>
                          </select>
                        </div>
                      </form>
                    </main>
                    </body></html>""",
                ),
            )
            page.add_init_script(
                """
                window.chrome = {
                  runtime: { id: 'test-ext', lastError: null, onMessage: { addListener() {} }, sendMessage(_m, cb) { if (cb) cb({}); } }
                };
                """
            )
            page.goto("https://boards.greenhouse.io/capco/jobs/8401799")
            page.evaluate(content_src)
            state = page.evaluate("() => window.__TEST_API__.extractPageState()")
            elements = state["elements"]

            dec_el = next((e for e in elements if "sql and postgresql" in (e.get("q") or "").lower()), None)
            assert dec_el is not None, f"Long label truncated in {elements}"
            assert dec_el["allowsDecimal"] is True
            assert dec_el["step"] == "0.5"
            assert "0.5 allowed" in (dec_el.get("hint") or "")

            int_el = next((e for e in elements if "full-time work experience" in (e.get("q") or "").lower()), None)
            assert int_el is not None
            assert int_el["allowsDecimal"] is False
            assert int_el["step"] == "1"

            pin_el = next((e for e in elements if "pin code" in (e.get("q") or "").lower()), None)
            assert pin_el is not None, "Postal PIN Code should not be blocked"

            sec_pin_el = next((e for e in elements if "security pin" in (e.get("q") or "").lower()), None)
            assert sec_pin_el is None, "Security PIN must still be blocked"
        finally:
            browser.close()


def test_sidepanel_experience_fields_clean_button_and_launch_payload():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    html_src = (EXT_DIR / "sidepanel.html").read_text(encoding="utf-8")
    js_src = (EXT_DIR / "sidepanel.js").read_text(encoding="utf-8")
    css_src = (EXT_DIR / "style.css").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            page = browser.new_page(viewport={"width": 440, "height": 840})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: route.fulfill(status=200, content_type="application/json", body='{"total":0,"resumes":[]}'),
            )
            page.route(
                "https://sidepanel.local/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=html_src.replace('<link rel="stylesheet" href="style.css">', f"<style>{css_src}</style>")
                    .replace('<script src="sidepanel.js"></script>', f"<script>{js_src}</script>"),
                ),
            )
            page.add_init_script(
                """
                window.__STORE__ = {
                  geminiApiKey: 'test-gemini-key',
                  qaMemory: [
                    { id: 'stale-1', question: 'Years of experience in SQL', answer: '4' },
                    { id: 'good-1', question: 'What is your total years of experience?', answer: '0.5', source: 'user' }
                  ]
                };
                window.__SENT__ = [];
                window.alert = () => {};
                window.chrome = {
                  storage: {
                    local: {
                      async get(keys) {
                        if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, window.__STORE__[k]]));
                        return { ...window.__STORE__ };
                      },
                      async set(vals) { Object.assign(window.__STORE__, vals); }
                    }
                  },
                  tabs: {
                    async query() { return [{ id: 456, url: 'https://jobs.lever.co/acme/1/apply', active: true }]; },
                    sendMessage(_id, _msg, cb) { if (cb) cb({}); }
                  },
                  runtime: {
                    lastError: null,
                    onMessage: { addListener() {} },
                    sendMessage(msg, cb) {
                      window.__SENT__.push(msg);
                      if (msg.type === 'GET_AGENT_STATUS') { if (cb) cb({ status: 'idle' }); return; }
                      if (cb) cb({ started: true });
                    }
                  }
                };
                """
            )
            page.goto("https://sidepanel.local/sidepanel.html")
            page.wait_for_selector("#chatInput")
            page.wait_for_function("() => document.getElementById('qaCountBadge')?.textContent?.includes('remembered')")
            assert not errors, f"Sidepanel JS errors: {errors}"

            # Check Profile Vault experience fields pre-loaded cleanly
            page.click('[data-tab="tab-vault"]')
            assert page.locator("#vaultExperienceYears").input_value() == "0.5"
            assert page.locator("#vaultExperienceMonths").input_value() == "6"
            assert "15 days" in page.locator("#vaultNoticePeriod").input_value()
            assert page.locator("#vaultExpectedCtc").input_value() == "13 LPA"

            # Check Clean button removes stale '4' auto-guess but preserves user '0.5'
            page.click('[data-tab="tab-qa"]')
            assert "2 questions remembered" in page.locator("#qaCountBadge").inner_text()
            page.click("#btnSanitizeQA")
            page.wait_for_function("() => document.getElementById('qaCountBadge')?.textContent?.includes('1 questions')")
            assert "0.5" in page.locator("#qaList").inner_text()

            # Launch Auto-Fill -> passes targetTabId & 0.5 yrs experience profile
            page.click('[data-tab="tab-apply"]')
            page.click("#btnAutoFill")
            page.wait_for_timeout(150)
            start_msg = page.evaluate("() => window.__SENT__.find((m) => m.type === 'START_AUTO_APPLY')")
            assert start_msg is not None
            assert start_msg["payload"]["targetTabId"] == 456
            assert start_msg["payload"]["userProfile"]["experienceYears"] == "0.5"
            assert start_msg["payload"]["userProfile"]["experienceMonths"] == "6"

            # Verify passive check fired on open and Save Applied button sends manualForce=true
            auto_check = page.evaluate(
                "() => window.__SENT__.find((m) => m.type === 'CHECK_AND_SAVE_MANUAL_SUBMISSION' && m.payload.manualForce === false)"
            )
            assert auto_check is not None
            assert auto_check["payload"]["tabId"] == 456
            page.click("#btnSaveApplied")
            page.wait_for_timeout(120)
            manual_save = page.evaluate(
                "() => window.__SENT__.find((m) => m.type === 'CHECK_AND_SAVE_MANUAL_SUBMISSION' && m.payload.manualForce === true)"
            )
            assert manual_save is not None
            assert manual_save["payload"]["tabId"] == 456
        finally:
            browser.close()


def test_sidepanel_chat_tab_dual_keys_and_approval_flow():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    html_src = (EXT_DIR / "sidepanel.html").read_text(encoding="utf-8")
    js_src = (EXT_DIR / "sidepanel.js").read_text(encoding="utf-8")
    css_src = (EXT_DIR / "style.css").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            page = browser.new_page(viewport={"width": 440, "height": 840})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: route.fulfill(status=200, content_type="application/json", body='{"total":0,"resumes":[]}'),
            )
            page.route(
                "https://sidepanel.local/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=html_src.replace('<link rel="stylesheet" href="style.css">', f"<style>{css_src}</style>")
                    .replace('<script src="sidepanel.js"></script>', f"<script>{js_src}</script>"),
                ),
            )
            page.add_init_script(
                """
                window.__STORE__ = {
                  geminiApiKey: 'AIza-test-key',
                  nvidiaApiKey: 'nvapi-test-key',
                  aiProviderMode: 'auto'
                };
                window.__SENT__ = [];
                window.__ON_MSG__ = [];
                window.alert = () => {};
                window.chrome = {
                  storage: {
                    local: {
                      async get(keys) {
                        if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, window.__STORE__[k]]));
                        return { ...window.__STORE__ };
                      },
                      async set(vals) { Object.assign(window.__STORE__, vals); }
                    }
                  },
                  tabs: {
                    async query() { return [{ id: 777, url: 'https://docs.google.com/forms/d/1/viewform', title: 'Event Registration Form', active: true }]; },
                    sendMessage(_id, _msg, cb) { if (cb) cb({}); }
                  },
                  runtime: {
                    lastError: null,
                    onMessage: { addListener(fn) { window.__ON_MSG__.push(fn); } },
                    sendMessage(msg, cb) {
                      window.__SENT__.push(msg);
                      if (msg.type === 'GET_AGENT_STATUS') { if (cb) cb({ status: 'idle', chatStatus: 'idle' }); return; }
                      if (msg.type === 'TEST_AI_KEYS') {
                        if (cb) cb({ gemini: { ok: true, model: 'gemini-2.5-flash-lite' }, nvidia: { ok: true, model: 'nvidia/nemotron-3.5-lightning-30b-a3b' } });
                        return;
                      }
                      if (cb) cb({ started: true });
                    }
                  }
                };
                """
            )
            page.goto("https://sidepanel.local/sidepanel.html")
            page.wait_for_selector("#chatInput")
            assert not errors, f"Sidepanel JS errors: {errors}"

            # Chat tab is active by default & displays active tab context
            assert page.locator("#tab-chat.active").is_visible()
            page.wait_for_function("() => document.getElementById('chatActiveTabBadge')?.textContent?.includes('docs.google.com')")

            # Switch provider mode in quick bar -> persists aiProviderMode
            page.select_option("#chatProviderSelect", "nvidia")
            page.wait_for_timeout(80)
            assert page.evaluate("() => window.__STORE__.aiProviderMode") == "nvidia"
            assert page.locator("#providerBadge").inner_text() == "NVIDIA"

            # Send a chat instruction -> emits START_CHAT_TURN with both keys & renders streamed step + approval card
            page.fill("#chatInput", "Fill this form using my details")
            page.click("#btnSendChat")
            page.wait_for_timeout(120)
            chat_msg = page.evaluate("() => window.__SENT__.find((m) => m.type === 'START_CHAT_TURN')")
            assert chat_msg is not None
            assert chat_msg["payload"]["tabId"] == 777
            assert chat_msg["payload"]["config"]["nvidiaApiKey"] == "nvapi-test-key"
            assert chat_msg["payload"]["config"]["geminiApiKey"] == "AIza-test-key"
            assert chat_msg["payload"]["config"]["providerMode"] == "nvidia"

            # Simulate streamed step + approval needed from background
            page.evaluate("""() => {
              const fn = window.__ON_MSG__[0];
              fn({ type: 'CHAT_STEP_EVENT', step: { icon: '✅', label: 'Filled "Full Name" with "Manthanraj Patil"', status: 'ok' } });
              fn({ type: 'CHAT_TURN_COMPLETE', sessionId: window.__SENT__.find((m) => m.type === 'START_CHAT_TURN').payload.sessionId, provider: 'nvidia', model: 'nvidia/nemotron-3.5-lightning-30b-a3b', message: 'Ready to **Submit**!', awaitingApproval: true, approvalSummary: 'Click "Submit"', steps: [{ icon: '✅', label: 'Filled "Full Name"', status: 'ok' }] });
            }""")
            page.wait_for_selector("#chatApprovalCard:not(.hidden)")
            assert "Click \"Submit\"" in page.locator("#chatApprovalSummary").inner_text()

            page.click("#btnApproveChatAction")
            page.wait_for_timeout(100)
            assert page.evaluate("() => window.__SENT__.some((m) => m.type === 'APPROVE_CHAT_ACTION')")

            # Verify Settings tab tests both keys & Profile Vault shows merged college/personalNotes
            page.click('[data-tab="tab-settings"]')
            page.click("#btnTestAiKeys")
            page.wait_for_function("() => document.getElementById('testKeysResult')?.textContent?.includes('NVIDIA: ✅')")
            page.click('[data-tab="tab-vault"]')
            assert "IIT (ISM) Dhanbad" in page.locator("#vaultCollege").input_value()
            assert "Pizza Sales Analysis" in page.locator("#vaultPersonalNotes").input_value()
        finally:
            browser.close()


def test_sidepanel_phase2_page_reader_effort_and_feedback_learning():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    html_src = (EXT_DIR / "sidepanel.html").read_text(encoding="utf-8")
    js_src = (EXT_DIR / "sidepanel.js").read_text(encoding="utf-8")
    css_src = (EXT_DIR / "style.css").read_text(encoding="utf-8")
    content_js = (EXT_DIR / "content.js").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            # Part A: Verify live Shadow DOM reading, visibleResults card extraction, extractReviewSummary & dropdown availableOptions
            dom_page = browser.new_page()
            dom_page.set_content(
                """
                <main>
                  <h1>Search Results</h1>
                  <div class="job-card" data-result="1">
                    <a href="/jobs/da-1">Junior Data Analyst (0-1 yrs)</a>
                    <p>SQL, Python, Power BI, Bengaluru</p>
                  </div>
                  <div class="job-card" data-result="2">
                    <a href="/jobs/sr-2">Senior Principal Manager (8+ yrs)</a>
                    <p>Leadership, Director</p>
                  </div>
                  <form>
                    <label for="f_name">Full Name</label>
                    <input id="f_name" type="text" required value="Manthanraj Patil" />
                    <label for="f_notice">Notice Period</label>
                    <input id="f_notice" type="text" required value="" />
                    <label for="f_degree">Degree</label>
                    <select id="f_degree">
                      <option value="">Select</option>
                      <option value="btech">B.Tech / B.E.</option>
                      <option value="mba">MBA</option>
                    </select>
                  </form>
                  <div id="shadowHost"></div>
                </main>
                <script>
                  const sr = document.getElementById('shadowHost').attachShadow({ mode: 'open' });
                  sr.innerHTML = '<section><p>Hidden Shadow Benefit: Hybrid WFH 2 days/week</p></section>';
                </script>
                """
            )
            dom_page.add_script_tag(
                content=(
                    "window.chrome = { runtime: { onMessage: { addListener() {} }, sendMessage(_m, cb) { if (cb) cb({}); } } };\n"
                    + content_js
                )
            )
            extracted = dom_page.evaluate("() => window.__TEST_API__.extractReadablePageContent({ maxChars: 12000 })")
            assert "Hidden Shadow Benefit" in extracted["mainText"]
            assert len(extracted.get("visibleResults") or []) >= 2
            assert any("Junior Data Analyst" in (r.get("title", "") + r.get("text", "")) for r in extracted["visibleResults"])

            review = dom_page.evaluate("() => window.__TEST_API__.extractReviewSummary()")
            assert any(f["question"] == "Full Name" and f["value"] == "Manthanraj Patil" for f in review["filledFields"])
            assert any(f["question"] == "Notice Period" for f in review["missingRequired"])

            bad_sel = dom_page.evaluate(
                "async () => await window.__TEST_API__.performAction({ type: 'select', selector: '#f_degree', value: 'PhD Astronomy' })"
            )
            assert bad_sel["success"] is False
            assert "B.Tech / B.E." in (bad_sel.get("availableOptions") or [])

            # Part B: Verify Sidepanel Phase 2 UI: retired model auto-upgrade -> gemini-3.8-flash, aiEffort=high, Read Page, Review, and Fix & Learn
            page = browser.new_page(viewport={"width": 440, "height": 860})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: route.fulfill(status=200, content_type="application/json", body='{"total":0,"resumes":[]}'),
            )
            page.route(
                "https://sidepanel.local/**",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=html_src.replace('<link rel="stylesheet" href="style.css">', f"<style>{css_src}</style>")
                    .replace('<script src="sidepanel.js"></script>', f"<script>{js_src}</script>"),
                ),
            )
            page.add_init_script(
                """
                window.__STORE__ = {
                  geminiApiKey: 'AIza-test-key',
                  nvidiaApiKey: 'nvapi-test-key',
                  aiProviderMode: 'auto',
                  aiModel: 'gemini-2.0-flash',
                  learnedLessons: []
                };
                window.__SENT__ = [];
                window.__ON_MSG__ = [];
                window.alert = () => { throw new Error('SidePanel should not call window.alert'); };
                window.prompt = () => { throw new Error('SidePanel should not call window.prompt'); };
                window.confirm = () => { throw new Error('SidePanel should not call window.confirm'); };
                window.chrome = {
                  storage: {
                    local: {
                      async get(keys) {
                        if (Array.isArray(keys)) return Object.fromEntries(keys.map((k) => [k, window.__STORE__[k]]));
                        return { ...window.__STORE__ };
                      },
                      async set(vals) { Object.assign(window.__STORE__, vals); }
                    }
                  },
                  tabs: {
                    async query() { return [{ id: 888, url: 'https://jobs.example.com/search', title: 'Job Search', active: true }]; },
                    sendMessage(_id, _msg, cb) { if (cb) cb({}); }
                  },
                  runtime: {
                    lastError: null,
                    onMessage: { addListener(fn) { window.__ON_MSG__.push(fn); } },
                    sendMessage(msg, cb) {
                      window.__SENT__.push(msg);
                      if (msg.type === 'GET_AGENT_STATUS') { if (cb) cb({ status: 'idle', chatStatus: 'idle' }); return; }
                      if (msg.type === 'READ_ACTIVE_TAB_DATA') {
                        if (cb) {
                          cb({
                            ok: true,
                            url: 'https://jobs.example.com/search',
                            title: 'Job Search',
                            pageContent: {
                              mainText: 'Junior Data Analyst (0-1 yrs) - SQL & Python',
                              visibleResults: [{ title: 'Junior Data Analyst', snippet: '0-1 yrs SQL Python', link: '/jobs/da-1' }]
                            },
                            review: { filledFields: [{ label: 'Name', value: 'Manthanraj Patil' }], missingRequired: [], alerts: [] }
                          });
                        }
                        return;
                      }
                      if (msg.type === 'SUBMIT_CHAT_FEEDBACK') {
                        const lesson = { id: 'les-1', domain: 'jobs.example.com', rule: msg.payload.note, source: 'user', timestamp: Date.now() };
                        window.__STORE__.learnedLessons = [lesson];
                        if (cb) cb({ ok: true, learnedLessons: [lesson] });
                        return;
                      }
                      if (cb) cb({ started: true });
                    }
                  }
                };
                """
            )
            page.goto("https://sidepanel.local/sidepanel.html")
            page.wait_for_selector("#chatInput")
            assert not errors, f"Sidepanel JS errors: {errors}"

            # Retired gemini-2.0-flash automatically upgraded to gemini-3.8-flash and effort defaulted to high
            page.wait_for_function("() => window.__STORE__.aiModel === 'gemini-3.8-flash'")
            page.click('[data-tab="tab-settings"]')
            assert page.locator("#aiModel").input_value() == "gemini-3.8-flash"
            assert page.locator("#aiEffort").input_value() == "high"

            # Manual Read Page button populates Inspector Drawer
            page.click('[data-tab="tab-chat"]')
            page.click("#btnReadPageNow")
            page.wait_for_selector("#pageInspectorDrawer:not(.hidden)")
            assert "1 cards" in page.locator("#pageInspectorSummary").inner_text()
            assert "Junior Data Analyst" in page.locator("#pageInspectorText").inner_text()

            # Send Review Output click -> passes high effort & gemini-3.8-flash
            page.click("#btnReviewPageNow")
            page.wait_for_timeout(100)
            chat_msg = page.evaluate("() => window.__SENT__.find((m) => m.type === 'START_CHAT_TURN')")
            assert chat_msg is not None
            assert chat_msg["payload"]["config"]["effort"] == "high"
            assert chat_msg["payload"]["config"]["model"] == "gemini-3.8-flash"

            # Simulate assistant reply -> open inline Feedback / Fix composer (no prompt/confirm!) -> Save Rule & Apply Fix -> Clear Chat
            page.evaluate("""() => {
              const fn = window.__ON_MSG__[0];
              fn({ type: 'CHAT_TURN_COMPLETE', sessionId: window.__SENT__.find((m) => m.type === 'START_CHAT_TURN').payload.sessionId, provider: 'gemini', model: 'gemini-3.8-flash', url: 'https://jobs.example.com/search', message: 'Picked Senior role.', steps: [] });
            }""")
            page.wait_for_selector(".btn-fb[data-fb='down']")
            page.click(".btn-fb[data-fb='down']")
            page.wait_for_selector(".chat-inline-feedback:not(.hidden)")
            page.fill(".chat-inline-feedback .fb-note-input", "Prefer Data Analyst 0-1 yrs roles")
            page.click(".chat-inline-feedback .btn-fb-save")
            page.wait_for_timeout(120)
            fb_msg = page.evaluate("() => window.__SENT__.find((m) => m.type === 'SUBMIT_CHAT_FEEDBACK')")
            assert fb_msg is not None
            assert "Prefer Data Analyst 0-1 yrs roles" in fb_msg["payload"]["note"]
            assert "Noted: Prefer Data Analyst" in page.locator(".fb-saved-note").inner_text()

            # User can still add follow-up feedback & click Apply Fix Now -> launches corrective START_CHAT_TURN
            page.click(".btn-fb[data-fb='down']")
            page.wait_for_selector(".chat-inline-feedback:not(.hidden)")
            page.fill(".chat-inline-feedback .fb-note-input", "Use Python & SQL filter too")
            page.click(".chat-inline-feedback .btn-fb-apply")
            page.wait_for_timeout(120)
            fix_turns = page.evaluate("() => window.__SENT__.filter((m) => m.type === 'START_CHAT_TURN')")
            assert any("Use Python & SQL filter too" in t["payload"]["prompt"] for t in fix_turns)

            # Clear Chat resets messages and restores starter screen
            page.click("#btnClearChat")
            page.wait_for_selector("#chatWelcome:not(.hidden)")
            assert page.evaluate("() => window.__STORE__.chatSessions[0].messages.length") == 0

            # Memory tab displays learned rules
            page.click('[data-tab="tab-qa"]')
            assert "1 rule learned" in page.locator("#lessonsCountBadge").inner_text()
            assert "Use Python & SQL filter too" in page.locator("#lessonsList").inner_text()
        finally:
            browser.close()
