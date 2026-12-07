"""Browser DOM regression tests for ai-agent-extension (content.js + auto_dialogs.js)."""

from __future__ import annotations

import base64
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


def _load_content_script() -> str:
    src = (EXT_DIR / "content.js").read_text(encoding="utf-8")
    return src.replace(
        "  // Runtime message handler",
        "  window.__TEST_API__ = { extractPageState, performAction, collectCrossOriginIframes, setNativeValue };\n  // Runtime message handler",
    )


def test_content_dom_extraction_and_actions_across_ats_patterns():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    content_src = _load_content_script()
    auto_dialogs_src = (EXT_DIR / "auto_dialogs.js").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.route(
                "https://job-boards.greenhouse.io/acme/jobs/123",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body="""<!doctype html><html><body>
                    <nav id="top-nav"></nav>
                    <main>
                      <h1>Data Analyst</h1>
                      <iframe src="https://boards.greenhouse.io/embed/job_app?for=acme"></iframe>
                      <form id="app-form">
                        <div class="field">
                          <label for="first_name">First Name *</label>
                          <input id="first_name" type="text" required />
                        </div>
                        <fieldset>
                          <legend>Will you now or in the future require sponsorship? *</legend>
                          <label><input type="radio" name="sponsor" value="1" /> Yes</label>
                          <label><input type="radio" name="sponsor" value="0" /> No</label>
                        </fieldset>
                        <div class="field">
                          <label for="agree_cb" style="display:inline-flex;align-items:center;gap:6px;">
                            <input id="agree_cb" type="checkbox" style="opacity:0;width:1px;height:1px;" />
                            <span>I agree to the Privacy Policy *</span>
                          </label>
                        </div>
                        <div class="field">
                          <label for="country_sel">Country *</label>
                          <select id="country_sel">
                            <option value="">Select...</option>
                            <option value="IN">India</option>
                            <option value="US">United States</option>
                          </select>
                        </div>
                        <div class="field select__control">
                          <label for="loc_combo">City / Location *</label>
                          <input id="loc_combo" role="combobox" aria-autocomplete="list" />
                          <div id="loc_menu" role="listbox" style="display:none;">
                            <div role="option">Pune, Maharashtra, India</div>
                            <div role="option">Bengaluru, Karnataka, India</div>
                          </div>
                        </div>
                        <div class="field">
                          <label for="cover_file">Cover Letter</label>
                          <input id="cover_file" name="cover_letter" type="file" style="display:none;" />
                        </div>
                        <div class="field">
                          <label for="resume_file">Resume/CV *</label>
                          <input id="resume_file" name="resume" type="file" style="display:none;" />
                          <button type="button" id="attach_resume_btn">Attach Resume</button>
                        </div>
                        <button type="submit" id="submit_btn">Submit Application</button>
                      </form>
                    </main>
                    <script>
                      // Inject 110 navbar links before the form to verify form controls aren't truncated
                      const nav = document.getElementById('top-nav');
                      for (let i = 0; i < 110; i++) {
                        const a = document.createElement('a');
                        a.href = '#nav-' + i;
                        a.textContent = 'Nav Link ' + i;
                        nav.appendChild(a);
                      }
                      // Simulate React _valueTracker on #first_name
                      const fn = document.getElementById('first_name');
                      let tracked = '';
                      fn._valueTracker = { getValue: () => tracked, setValue: (v) => { tracked = v; } };
                      window.__FIRST_NAME_CHANGED__ = false;
                      fn.addEventListener('input', () => {
                        if (tracked !== fn.value) window.__FIRST_NAME_CHANGED__ = true;
                      });
                      // Simulate async React-Select combobox that closes on blur!
                      const combo = document.getElementById('loc_combo');
                      const menu = document.getElementById('loc_menu');
                      combo.addEventListener('input', () => {
                        setTimeout(() => { menu.style.display = 'block'; }, 180);
                      });
                      combo.addEventListener('blur', () => {
                        menu.style.display = 'none';
                      });
                      menu.querySelectorAll('[role="option"]').forEach((opt) => {
                        opt.addEventListener('click', () => {
                          combo.value = opt.textContent;
                          menu.style.display = 'none';
                        });
                      });
                    </script>
                    </body></html>""",
                ),
            )
            page.route(
                "https://boards.greenhouse.io/embed/job_app?for=acme",
                lambda route: route.fulfill(status=200, content_type="text/html", body="<html><body>Embed</body></html>"),
            )
            page.add_init_script(
                """
                window.__MSG_LISTENERS__ = [];
                window.chrome = {
                  runtime: {
                    id: 'test-ext-id',
                    lastError: null,
                    onMessage: { addListener(fn) { window.__MSG_LISTENERS__.push(fn); } },
                    sendMessage(_p, cb) { if (cb) cb({}); },
                  },
                };
                """
            )
            page.goto("https://job-boards.greenhouse.io/acme/jobs/123")
            page.evaluate(auto_dialogs_src)
            page.evaluate(content_src)

            state = page.evaluate("() => window.__TEST_API__.extractPageState()")
            elements = state["elements"]

            # 1. Cross-origin iframe detected (previously always returned [])
            assert any("boards.greenhouse.io/embed/job_app" in u for u in state["crossOriginIframes"])

            # 2. Form controls + Submit button preserved despite 110 nav links
            first_name_el = next((e for e in elements if (e.get("q") or "").startswith("First Name")), None)
            submit_el = next((e for e in elements if (e.get("text") or "") == "Submit Application"), None)
            assert first_name_el is not None
            assert submit_el is not None

            # 3. Radio buttons carry group question in `q` and option label in `text`
            sponsor_no = next(
                (e for e in elements if e["type"] == "radio" and "sponsorship" in (e.get("q") or "").lower() and e.get("text") == "No"),
                None,
            )
            assert sponsor_no is not None, f"Missing properly labeled sponsorship radio in {elements}"

            # 4. Hidden opacity:0 checkbox inside visible label is extracted
            agree_cb = next((e for e in elements if e["type"] == "checkbox" and "privacy policy" in (e.get("text") or "").lower()), None)
            assert agree_cb is not None

            # 5. Combobox properly typed as "combobox" (not hidden as "text")
            loc_combo = next((e for e in elements if "location" in (e.get("q") or "").lower()), None)
            assert loc_combo is not None and loc_combo["type"] == "combobox"

            # 6. Execute actions: React _valueTracker input, radio click, opacity:0 checkbox click, <select>, async combobox, and resume upload
            r1 = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'type', ref: el.ref, value: 'Manthanraj' })", first_name_el)
            assert r1["success"] is True
            assert page.evaluate("() => window.__FIRST_NAME_CHANGED__") is True

            r2 = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'click', ref: el.ref })", sponsor_no)
            assert r2["success"] is True
            assert page.evaluate("() => document.querySelector('input[name=\"sponsor\"][value=\"0\"]').checked") is True

            r3 = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'click', ref: el.ref })", agree_cb)
            assert r3["success"] is True
            assert page.evaluate("() => document.getElementById('agree_cb').checked") is True

            country_el = next((e for e in elements if "country" in (e.get("q") or "").lower()), None)
            r4 = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'type', ref: el.ref, value: 'India' })", country_el)
            assert r4["success"] is True
            assert page.evaluate("() => document.getElementById('country_sel').value") == "IN"

            r5 = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'select', ref: el.ref, value: 'Pune' })", loc_combo)
            assert r5["success"] is True
            assert page.evaluate("() => document.getElementById('loc_combo').value") == "Pune, Maharashtra, India"

            attach_btn = next((e for e in elements if e.get("text") == "Attach Resume"), None)
            pdf_b64 = base64.b64encode(b"%PDF-1.4\n%%EOF\n").decode("ascii")
            r6 = page.evaluate(
                "([el, b64]) => window.__TEST_API__.performAction({ type: 'upload_resume', ref: el.ref, question: 'Resume', resume: { filename: 'Manthanraj.pdf', mimeType: 'application/pdf', base64: b64 } })",
                [attach_btn, pdf_b64],
            )
            assert r6["success"] is True
            assert page.evaluate("() => document.getElementById('resume_file').files[0]?.name") == "Manthanraj.pdf"
            assert page.evaluate("() => document.getElementById('cover_file').files.length") == 0

            # 7. CANCEL_PAGE_ACTIONS followed by GET_PAGE_STATE(resetCancel: true) unblocks actions cleanly
            page.evaluate(
                """() => {
                  window.__MSG_LISTENERS__.forEach((fn) => fn({ type: 'CANCEL_PAGE_ACTIONS' }, {}, () => {}));
                }"""
            )
            blocked = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'type', ref: el.ref, value: 'X' })", first_name_el)
            assert blocked["success"] is False
            page.evaluate(
                """() => {
                  window.__MSG_LISTENERS__.forEach((fn) => fn({ type: 'GET_PAGE_STATE', resetCancel: true }, {}, () => {}));
                }"""
            )
            unblocked = page.evaluate("(el) => window.__TEST_API__.performAction({ type: 'type', ref: el.ref, value: 'Manthanraj' })", first_name_el)
            assert unblocked["success"] is True
        finally:
            browser.close()


def test_sidepanel_ui_qa_approval_and_target_tab_id():
    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    html_src = (EXT_DIR / "sidepanel.html").read_text(encoding="utf-8")
    js_src = (EXT_DIR / "sidepanel.js").read_text(encoding="utf-8")
    css_src = (EXT_DIR / "style.css").read_text(encoding="utf-8")

    with sync_playwright() as p:
        browser = _launch_browser(p)
        try:
            page = browser.new_page(viewport={"width": 440, "height": 820})
            errors = []
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.route(
                "http://127.0.0.1:8765/**",
                lambda route: route.fulfill(status=200, content_type="application/json", body='{"ready":true,"total":0,"resumes":[],"direct_no_login":0,"queued_feed":0}'),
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
                  nvidiaApiKey: 'nvapi-test-key',
                  qaMemory: [
                    { id: 'qa-1', question: 'Authorized in India?', answer: 'Yes' },
                    { id: 'qa-auto', question: 'Auto learned Q', answer: 'Auto A', approved: false }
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
                    async query() { return [{ id: 321, url: 'https://jobs.lever.co/acme/1/apply', active: true }]; },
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
            page.wait_for_selector("#btnAutoFill")
            page.wait_for_function("() => document.getElementById('qaCountBadge')?.textContent?.includes('remembered')")
            assert not errors, f"Sidepanel JS errors: {errors}"

            # qa-1 migrated to approved=true, qa-auto stays pending until Approve All clicked
            page.click('[data-tab="tab-qa"]')
            badge_before = page.locator("#qaCountBadge").inner_text()
            assert "2 remembered (1 active)" in badge_before
            assert page.locator("#btnApproveAllQA").is_visible() is True
            page.click("#btnApproveAllQA")
            assert "2 remembered (2 active)" in page.locator("#qaCountBadge").inner_text()

            # Launch Auto-Fill Tab -> must pass targetTabId=321
            page.click('[data-tab="tab-apply"]')
            page.click("#btnAutoFill")
            page.wait_for_timeout(150)
            start_msg = page.evaluate("() => window.__SENT__.find((m) => m.type === 'START_AUTO_APPLY')")
            assert start_msg is not None
            assert start_msg["payload"]["targetTabId"] == 321
            assert len(start_msg["payload"]["qaMemory"]) == 2
        finally:
            browser.close()

