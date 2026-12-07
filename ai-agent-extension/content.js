// content.js - DOM interaction, form filling, and 100% AUTOMATIC question & answer recording

(function () {
  // If previously injected, verify if its extension context is still valid.
  // If the extension was reloaded in chrome://extensions, the old context is dead, so reinitialize cleanly!
  if (window.__AUTOPILOT_AGENT_INJECTED && window.__AUTOPILOT_CONTEXT_ACTIVE && window.__AUTOPILOT_CONTEXT_ACTIVE()) {
    return;
  }
  window.__AUTOPILOT_AGENT_INJECTED = true;
  window.__AUTOPILOT_CONTEXT_ACTIVE = function () {
    try {
      return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
    } catch (e) {
      return false;
    }
  };

  let statusBanner = null;

  function showStatusBanner(text, type = "info") {
    if (typeof document === "undefined" || !document.body || typeof document.createElement !== "function") return;
    if (!statusBanner) {
      statusBanner = document.createElement("div");
      statusBanner.id = "autopilot-status-banner";
      statusBanner.style.cssText = `
        position: fixed;
        bottom: 20px;
        right: 20px;
        z-index: 2147483647;
        background: #0f172a;
        color: #f8fafc;
        padding: 9px 15px;
        border-radius: 8px;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        font-size: 12px;
        box-shadow: 0 10px 25px -5px rgba(0, 0, 0, 0.4);
        border: 1px solid #334155;
        display: flex;
        align-items: center;
        gap: 8px;
        pointer-events: none;
        transition: opacity 0.3s ease;
      `;
      document.body.appendChild(statusBanner);
    }
    statusBanner.style.opacity = "1";
    const icon = type === "success" ? "🧠" : type === "error" ? "❌" : "🤖";
    if (typeof statusBanner.replaceChildren === "function") {
      const iconSpan = document.createElement("span");
      iconSpan.textContent = icon;
      const textSpan = document.createElement("span");
      textSpan.textContent = String(text ?? "");
      statusBanner.replaceChildren(iconSpan, document.createTextNode(" "), textSpan);
    } else {
      statusBanner.textContent = `${icon} ${String(text ?? "")}`;
    }

    if (typeof setTimeout === "function") {
      setTimeout(() => {
        if (statusBanner) statusBanner.style.opacity = "0";
      }, 2500);
    }
  }

  function highlightElement(el) {
    if (!el || typeof document === "undefined" || !document.body || typeof document.createElement !== "function" || typeof el.getBoundingClientRect !== "function") return;
    const rect = el.getBoundingClientRect();
    const highlight = document.createElement("div");
    highlight.style.cssText = `
      position: fixed;
      top: ${rect.top}px;
      left: ${rect.left}px;
      width: ${rect.width}px;
      height: ${rect.height}px;
      border: 2px solid #3b82f6;
      background: rgba(59, 130, 246, 0.25);
      border-radius: 4px;
      z-index: 2147483646;
      pointer-events: none;
      transition: all 0.4s ease;
    `;
    document.body.appendChild(highlight);
    if (typeof setTimeout === "function") {
      setTimeout(() => {
        highlight.style.opacity = "0";
        setTimeout(() => highlight.remove(), 400);
      }, 1200);
    }
  }

  // Live element registry for Shadow DOM, same-origin iframes, and stale-element recovery
  const __refMap = new Map();
  const __refMeta = new Map();
  const contentState = {
    actionsCancelled: false,
    isAgentExecuting: false
  };

  function getElementDoc(el) {
    return (el && el.ownerDocument) || document;
  }

  function cleanText(str) {
    return String(str || "").replace(/\s+/g, " ").trim();
  }

  function getCleanNodeText(node) {
    if (!node) return "";
    try {
      if (typeof node.cloneNode === "function") {
        const clone = node.cloneNode(true);
        if (clone.querySelectorAll) {
          clone.querySelectorAll('input, select, textarea, option, [role="listbox"], [role="option"]').forEach((n) => n.remove());
        }
        return cleanText(clone.innerText || clone.textContent || "");
      }
    } catch (e) {}
    return cleanText(node.innerText || node.textContent || "");
  }

  function queryAllDeep(selector, root = document, visitedDocs = new Set()) {
    const results = [];
    if (!root) return results;
    if (typeof Node !== "undefined" && root.nodeType === Node.DOCUMENT_NODE) {
      if (visitedDocs.has(root)) return results;
      visitedDocs.add(root);
    }
    try {
      if (root.querySelectorAll) {
        root.querySelectorAll(selector).forEach((el) => results.push(el));
      }
    } catch (e) {}

    let allNodes = [];
    try {
      allNodes = root.querySelectorAll ? root.querySelectorAll("*") : [];
    } catch (e) {}

    for (const node of allNodes) {
      if (node.shadowRoot) {
        results.push(...queryAllDeep(selector, node.shadowRoot, visitedDocs));
      }
      if (node.tagName === "IFRAME") {
        try {
          const childDoc = node.contentDocument || (node.contentWindow && node.contentWindow.document);
          if (childDoc && !visitedDocs.has(childDoc)) {
            results.push(...queryAllDeep(selector, childDoc, visitedDocs));
          }
        } catch (e) {
          // Cross-origin iframe: handled via chrome.scripting or frame scan
        }
      }
    }
    return results;
  }

  function isBoxVisible(el, doc) {
    if (!el || !el.isConnected) return false;
    const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : { width: 10, height: 10 };
    if (rect.width === 0 && rect.height === 0) return false;
    const view = (doc && doc.defaultView) || (typeof window !== "undefined" ? window : globalThis);
    const getStyle = view && typeof view.getComputedStyle === "function"
      ? view.getComputedStyle.bind(view)
      : (typeof getComputedStyle === "function" ? getComputedStyle : null);
    const style = getStyle ? (getStyle(el) || {}) : {};
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
    return true;
  }

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    const doc = getElementDoc(el);
    const type = (el.type || "").toLowerCase();
    if (type === "checkbox" || type === "radio") {
      if (isBoxVisible(el, doc)) return true;
      // Support custom-styled opacity:0 / 1x1 native checkboxes & radios inside visible labels
      const parentLabel = el.closest ? el.closest("label") : null;
      if (parentLabel && isBoxVisible(parentLabel, doc)) return true;
      if (el.id && doc.querySelector) {
        try {
          const forLabel = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`);
          if (forLabel && isBoxVisible(forLabel, doc)) return true;
        } catch (e) {}
      }
      return false;
    }
    return isBoxVisible(el, doc);
  }

  function getOptionLabelText(el) {
    if (!el) return "";
    const doc = getElementDoc(el);
    const parentLabel = el.closest ? el.closest("label") : null;
    if (parentLabel) {
      const txt = getCleanNodeText(parentLabel);
      if (txt) return txt;
    }
    if (el.id && doc.querySelector) {
      try {
        const forLbl = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (forLbl) {
          const txt = getCleanNodeText(forLbl);
          if (txt) return txt;
        }
      } catch (e) {}
    }
    const aria = el.getAttribute && el.getAttribute("aria-label");
    if (aria) return cleanText(aria);
    return cleanText(el.value || "");
  }

  function isGroupedCheckable(el) {
    if (!el) return false;
    const type = (el.type || "").toLowerCase();
    if (type === "radio") return true;
    if (type === "checkbox") {
      if (el.closest && el.closest("fieldset, [role='radiogroup'], [role='group']")) {
        const doc = getElementDoc(el);
        if (el.name && doc.querySelectorAll) {
          try {
            return doc.querySelectorAll(`input[type="checkbox"][name="${CSS.escape(el.name)}"]`).length > 1;
          } catch (e) {}
        }
        const fs = el.closest("fieldset");
        if (fs && fs.querySelectorAll && fs.querySelectorAll('input[type="checkbox"]').length > 1) return true;
      }
    }
    return false;
  }

  // Extract associated label or question heading (supports Shadow DOM, Google Forms, & same-origin iframes)
  function getLabelText(el) {
    if (!el) return "";
    const doc = getElementDoc(el);
    const grouped = isGroupedCheckable(el);

    if (grouped) {
      const fieldset = el.closest ? el.closest("fieldset") : null;
      if (fieldset && fieldset.querySelector) {
        const legend = fieldset.querySelector("legend");
        const txt = getCleanNodeText(legend);
        if (txt) return txt;
      }
      const rg = el.closest ? el.closest('[role="radiogroup"], [role="group"], [role="listitem"]') : null;
      if (rg) {
        const lb = rg.getAttribute && rg.getAttribute("aria-labelledby");
        if (lb && doc.getElementById) {
          const txt = lb.split(/\s+/).map((id) => getCleanNodeText(doc.getElementById(id))).filter(Boolean).join(" ");
          if (txt) return txt;
        }
        const aria = rg.getAttribute && rg.getAttribute("aria-label");
        if (aria) return cleanText(aria);
        if (rg.querySelector) {
          const heading = rg.querySelector('legend, [role="heading"], h3, h4, h5, [class*="question"], [class*="label"], [class*="title"]');
          if (heading && (!heading.querySelector || !heading.querySelector('input[type="radio"], input[type="checkbox"]'))) {
            const txt = getCleanNodeText(heading);
            if (txt) return txt;
          }
        }
      }
    }

    if (!grouped && el.id && doc.querySelector) {
      try {
        const label = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        const txt = getCleanNodeText(label);
        if (txt) return txt;
      } catch (e) {}
    }

    const labelledBy = el.getAttribute && el.getAttribute("aria-labelledby");
    if (labelledBy && doc.getElementById) {
      const text = labelledBy
        .split(/\s+/)
        .map((id) => getCleanNodeText(doc.getElementById(id)))
        .filter(Boolean)
        .join(" ");
      if (text) return text;
    }

    if (!grouped && el.closest) {
      const parentLabel = el.closest("label");
      const txt = getCleanNodeText(parentLabel);
      if (txt) return txt;
    }

    // Fieldset / Legend
    const fieldset = el.closest ? el.closest("fieldset") : null;
    if (fieldset && fieldset.querySelector) {
      const legend = fieldset.querySelector("legend");
      const txt = getCleanNodeText(legend);
      if (txt) return txt;
    }

    // Workday / Lever / Greenhouse / Ashby / LinkedIn / Google Forms question containers
    const container = el.closest
      ? el.closest('[role="listitem"], [role="group"], .form-group, .field, .application-question, .fb-dash-form-element, .jobs-easy-apply-form-element, [data-automation-id*="formField"], div[class*="question"], div[class*="form-item"], div[class*="field-wrapper"]')
      : null;
    if (container && container.querySelector) {
      const labelEl = container.querySelector('label, legend, [role="heading"], h3, h4, h5, [class*="label"], [class*="title"], [data-automation-id*="label"]');
      if (labelEl && labelEl !== el && (!el.contains || !el.contains(labelEl))) {
        const txt = getCleanNodeText(labelEl);
        if (txt) return txt;
      }
    }

    // Oracle Cloud HCM (Oracle JET components)
    const ojContainer = el.closest
      ? el.closest('oj-input-text, oj-select-one, oj-select-single, oj-radioset, oj-checkboxset, [class*="oj-form-control"], [class*="oj-flex"]')
      : null;
    if (ojContainer && ojContainer.querySelector) {
      const ojLabel = ojContainer.querySelector('label, [class*="oj-label"], [id*="label"]');
      if (ojLabel && ojLabel !== el) {
        const txt = getCleanNodeText(ojLabel);
        if (txt) return txt;
      }
    }

    const ariaLabel = el.getAttribute && el.getAttribute("aria-label");
    if (ariaLabel) return cleanText(ariaLabel);
    if (el.previousElementSibling && el.previousElementSibling.tagName === "LABEL") {
      const txt = getCleanNodeText(el.previousElementSibling);
      if (txt) return txt;
    }
    if (el.placeholder) return cleanText(el.placeholder);
    return "";
  }

  function getFieldHint(el, primaryLabel = "") {
    if (!el) return "";
    const doc = getElementDoc(el);
    const parts = [];
    const describedBy = el.getAttribute && el.getAttribute("aria-describedby");
    if (describedBy && doc.getElementById) {
      for (const id of describedBy.split(/\s+/)) {
        const t = getCleanNodeText(doc.getElementById(id));
        if (t) parts.push(t);
      }
    }
    const container = el.closest
      ? el.closest('.field, .form-group, .application-question, [role="listitem"], [role="group"], [data-automation-id*="formField"], div[class*="field"], div[class*="form-item"]')
      : null;
    if (container && container.querySelectorAll) {
      container.querySelectorAll('.hint, .helper, .help-text, .description, .field-note, .error, .error-message, [role="alert"], [data-automation-id*="error"], small').forEach((n) => {
        const t = getCleanNodeText(n);
        if (t && t !== primaryLabel) parts.push(t);
      });
    }
    const unique = Array.from(new Set(parts.filter(Boolean)));
    const combined = unique.join(" | ").slice(0, 160);
    return combined && combined !== primaryLabel ? combined : "";
  }

  function getUniqueSelector(el) {
    const doc = getElementDoc(el);
    if (el.id && !el.id.match(/\d{4,}/)) return `#${CSS.escape(el.id)}`;
    if (el.name) return `${el.tagName.toLowerCase()}[name="${CSS.escape(el.name)}"]`;
    if (el.getAttribute("data-testid")) return `[data-testid="${CSS.escape(el.getAttribute("data-testid"))}"]`;
    if (el.getAttribute("data-automation-id")) return `[data-automation-id="${CSS.escape(el.getAttribute("data-automation-id"))}"]`;

    const path = [];
    let current = el;
    while (current && current.nodeType === Node.ELEMENT_NODE && current !== doc.body) {
      let selector = current.tagName.toLowerCase();
      if (current.id && !current.id.match(/\d{4,}/)) {
        selector += `#${CSS.escape(current.id)}`;
        path.unshift(selector);
        break;
      }
      let sibling = current;
      let nth = 1;
      while ((sibling = sibling.previousElementSibling)) {
        if (sibling.tagName.toLowerCase() === selector) nth++;
      }
      if (nth !== 1) selector += `:nth-of-type(${nth})`;
      path.unshift(selector);
      current = current.parentElement;
    }
    return path.join(" > ");
  }

  // -------------------------------------------------------------
  // 📖 SMART JOB POSTING EXTRACTOR (Reads JD, Title, Company, Location)
  // -------------------------------------------------------------
  function extractJobDetailsFromPage() {
    const GENERIC_TITLE_RX = /^(apply(\s+for\s+this\s+(job|position|role))?|application(\s+form)?|job\s+application|personal\s+information|submit\s+application|thank\s+you|confirmation|careers?)$/i;
    const GENERIC_CO_RX = /^(hiring\s+team|company|company\s+name|organization|current\s+(company|organization)|equal\s+employment\s+opportunity|employer)$/i;
    const ATS_SITE_RX = /greenhouse|lever|ashby|workday|smartrecruiters|keka|oracle|workable|bamboohr|recruitee|breezy|freshteam|zoho|dover|teamtailor|jobvite|jazzhr|icims|taleo|darwinbox|pinpoint|rippling|gem/i;

    // 1. Detect Job Title (prioritize right detail pane on LinkedIn search)
    let title = "";
    const detailRoot = document.querySelector(
      '.jobs-search__job-details, .scaffold-layout__detail, .job-details-jobs-unified-top-card, .jobs-unified-top-card, [data-view-name*="job-detail"]'
    );
    const titleSelectors = [
      '.job-details-jobs-unified-top-card__job-title',
      '.jobs-unified-top-card__job-title',
      '[data-automation-id*="jobPostingHeader"]',
      '[class*="job-title"]',
      '[class*="jobTitle"]',
      '[class*="posting-headline"] h1',
      '[class*="posting-headline"] h2',
      'h1',
      'h2'
    ];
    for (const sel of titleSelectors) {
      const cand = (detailRoot && detailRoot.querySelector(sel)) || document.querySelector(sel);
      const rawT = cand && isVisible(cand) && cand.innerText ? cand.innerText.trim().split("\n")[0].trim() : "";
      if (rawT && rawT.length > 2 && !GENERIC_TITLE_RX.test(rawT)) {
        title = rawT;
        break;
      }
    }
    const docTitle = (document.title || "").trim();
    const appTitleMatch = docTitle.match(/^(?:job\s+)?application\s+(?:for\s+)?(.+?)\s+at\s+([^|\-–•]+)$/i);
    if (appTitleMatch) {
      if (!title || GENERIC_TITLE_RX.test(title)) title = appTitleMatch[1].trim();
    }
    if (!title) {
      const splitTitle = docTitle.split(/[-|–•]/)[0].trim();
      if (splitTitle && !GENERIC_TITLE_RX.test(splitTitle)) title = splitTitle;
    }

    // 2. Detect Company Name
    let company = "";
    const companyEl = (detailRoot && detailRoot.querySelector('.job-details-jobs-unified-top-card__company-name, .jobs-unified-top-card__company-name, a[href*="/company/"]')) ||
      document.querySelector('[class*="company-name"], [class*="companyName"], [data-automation-id*="company"], .employer, [class*="hiring-organization"]');
    if (companyEl && companyEl.innerText) {
      const candCo = companyEl.innerText.trim().split("\n")[0].trim();
      if (candCo && !GENERIC_CO_RX.test(candCo)) company = candCo;
    }
    if (!company && appTitleMatch && appTitleMatch[2]) {
      const candCo = appTitleMatch[2].trim();
      if (candCo && !GENERIC_CO_RX.test(candCo) && !ATS_SITE_RX.test(candCo)) company = candCo;
    }
    if (!company) {
      const metaOg = document.querySelector('meta[property="og:site_name"]');
      if (metaOg && metaOg.content && !ATS_SITE_RX.test(metaOg.content)) {
        company = metaOg.content.trim();
      }
    }
    if (!company) {
      const h = window.location.hostname.toLowerCase();
      const p = window.location.pathname;
      const dcrCi = new URLSearchParams(window.location.search).get("dcr_ci") || "";
      const oneClickCo = p.match(/\/oneclick-ui\/company\/([^/]+)\//i);
      const atsSlug = oneClickCo ||
        p.match(/^\/([^/]+)\/jobs\//) ||
        p.match(/^\/([^/]+)\/j\/[0-9a-zA-Z-]+/) ||
        p.match(/^\/([^/]+)\/[0-9a-f-]{8,}/i);
      if (dcrCi && !/hiring|company/i.test(dcrCi)) {
        company = dcrCi.trim();
      } else if (/greenhouse\.io|lever\.co|ashbyhq\.com|smartrecruiters\.com|workable\.com/.test(h) && atsSlug) {
        company = decodeURIComponent(atsSlug[1]).replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
      } else if (/\.keka\.com$/.test(h) || /\.myworkdayjobs\.com$/.test(h)) {
        company = h.split(".")[0].replace(/[-_]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
      }
    }

    // 3. Detect Location
    let location = "";
    const locEl = (detailRoot && detailRoot.querySelector('.job-details-jobs-unified-top-card__bullet, .jobs-unified-top-card__primary-description-container, .tvm__text')) ||
      document.querySelector('[data-automation-id="locations"], [class*="location"], [class*="workplace"]');
    if (locEl && locEl.innerText) {
      location = locEl.innerText.trim().split(/[·•\n]/)[0].trim();
    }

    // 4. Detect Job Description / Requirements
    let description = "";
    const jdContainer = document.querySelector(
      '#job-details, .jobs-description__content, .jobs-box__html-content, #job-description, .job-description, [class*="job-description"], [class*="description__text"], [data-automation-id*="jobPostingDescription"], [class*="posting-requirements"], [class*="job-details"], [class*="job__description"], article, main'
    );

    if (jdContainer && jdContainer.innerText && jdContainer.innerText.trim().length > 80) {
      description = jdContainer.innerText.trim();
    } else {
      const clone = document.body.cloneNode(true);
      clone.querySelectorAll('nav, footer, script, style, noscript, [role="navigation"]').forEach(el => el.remove());
      description = (clone.innerText || "").trim();
    }

    description = description.replace(/\n\s*\n/g, '\n').slice(0, 6000);

    // 5. Confirmation status
    const bodyLow = (document.body?.innerText || "").toLowerCase();
    const isApplied = /\b(application submitted|thank you for applying|application was sent|we have received your application|application complete)\b/i.test(bodyLow);

    return {
      title: title || "Analyst / Growth Role",
      company: company || "Hiring Team",
      location: location || "",
      description,
      url: window.location.href,
      isApplied
    };
  }

  // -------------------------------------------------------------
  // 🛡️ STRICT PRIVACY GUARDRAILS: NEVER SAVE ID, OTP, PASSWORDS, CARDS
  // -------------------------------------------------------------
  const SENSITIVE_PATTERNS = [
    /\botp\b/i,
    /one[-_\s]?time/i,
    /verification[-_\s]?code/i,
    /passcode/i,
    /\bpin\b(?!\s*code)/i,
    /\btoken\b/i,
    /\b2fa\b/i,
    /\bmfa\b/i,
    /aadhaar/i,
    /aadhar/i,
    /pan[-_\s]?card/i,
    /\bpan\b/i,
    /\bssn\b/i,
    /social[-_\s]?security/i,
    /passport/i,
    /driver.*license/i,
    /licen[sc]e[-_\s]?number/i,
    /national[-_\s]?id/i,
    /govt[-_\s]?id/i,
    /government[-_\s]?id/i,
    /tax[-_\s]?id/i,
    /voter[-_\s]?id/i,
    /\bcvv\b/i,
    /\bcvc\b/i,
    /credit[-_\s]?card/i,
    /card[-_\s]?number/i,
    /bank[-_\s]?account/i,
    /\bifsc\b/i,
    /password/i
  ];

  function isSensitiveField(el, questionText) {
    const combined = `${questionText || ''} ${el.name || ''} ${el.id || ''} ${el.placeholder || ''} ${el.autocomplete || ''} ${el.getAttribute?.('aria-label') || ''}`.toLowerCase();
    return SENSITIVE_PATTERNS.some((pattern) => pattern.test(combined));
  }

  // -------------------------------------------------------------
  // 🧠 100% AUTOMATIC QUESTION & ANSWER RECORDING ENGINE
  //    Records ONLY genuine user-committed changes (never agent fills!)
  // -------------------------------------------------------------
  let autoSaveTimer = null;
  const pendingAutoSaves = new Map();

  function isPlaceholderOptionText(txt) {
    const low = cleanText(txt).toLowerCase();
    return !low || /^(select(\s+an?\s+option|\.\.\.)?|please\s+select|choose(\s+an?\s+option|\.\.\.)?|--+|-+)$/i.test(low);
  }

  function extractFieldQuestionAndAnswer(el) {
    if (!el || !el.tagName) return null;
    const tag = el.tagName.toLowerCase();
    const type = (el.type || "").toLowerCase();
    if (type === "password" || type === "hidden" || type === "submit" || type === "button" || type === "file") return null;
    if (el.autocomplete && (el.autocomplete.includes("password") || el.autocomplete.includes("cc-"))) return null;

    const rawQuestion = getLabelText(el);
    if (!rawQuestion || rawQuestion.length < 3) return null;
    if (isSensitiveField(el, rawQuestion)) return null;

    const question = rawQuestion.replace(/[*:]/g, "").replace(/\s+/g, " ").trim().slice(0, 220);
    let answer = "";

    if (type === "radio") {
      if (!el.checked) return null;
      answer = getOptionLabelText(el);
    } else if (type === "checkbox") {
      if (isGroupedCheckable(el)) {
        if (!el.checked) return null;
        answer = getOptionLabelText(el);
      } else {
        answer = el.checked ? "Yes" : "No";
      }
    } else if (tag === "select") {
      const sel = el.options && el.options[el.selectedIndex];
      const selText = sel ? cleanText(sel.text ?? sel.textContent ?? "") : "";
      if (sel && sel.value !== "" && !isPlaceholderOptionText(selText)) {
        answer = selText;
      }
    } else {
      answer = String(el.value ?? "").trim();
    }

    if (answer === undefined || answer === null || String(answer).trim() === "") return null;
    return { question, answer: String(answer).trim() };
  }

  function captureFieldAnswer(el, { immediate = false } = {}) {
    if (contentState.isAgentExecuting) return;
    const pair = extractFieldQuestionAndAnswer(el);
    if (!pair) return;
    const prevAgentVal = el.dataset?.autopilotAgentVal;
    if (el.dataset) el.dataset.autopilotUserEdited = "1";

    pendingAutoSaves.set(pair.question, {
      answer: pair.answer,
      agentValue: prevAgentVal !== undefined && prevAgentVal !== pair.answer ? prevAgentVal : undefined,
      hostname: (typeof window !== "undefined" && window.location?.hostname) ? window.location.hostname : ""
    });
    if (immediate) {
      flushAutoSaves();
      return;
    }
    if (typeof clearTimeout === "function") clearTimeout(autoSaveTimer);
    if (typeof setTimeout === "function") {
      autoSaveTimer = setTimeout(flushAutoSaves, 700);
    } else {
      flushAutoSaves();
    }
  }

  // 🛡️ Bulletproof Context Invalidation & Orphan Cleanup
  let isOrphaned = false;

  function cleanupOrphan() {
    if (isOrphaned) return;
    isOrphaned = true;
    if (autoSaveTimer && typeof clearTimeout === "function") {
      clearTimeout(autoSaveTimer);
      autoSaveTimer = null;
    }
    pendingAutoSaves.clear();
    try {
      document.removeEventListener("change", handleChange, true);
      document.removeEventListener("blur", handleBlur, true);
      document.removeEventListener("click", handleClick, true);
    } catch (e) {}
  }

  // Helper to test if extension context is still alive after an extension reload
  function isContextValid() {
    if (isOrphaned) return false;
    try {
      if (typeof chrome === "undefined" || !chrome || !chrome.runtime) {
        cleanupOrphan();
        return false;
      }
      const id = chrome.runtime.id;
      if (!id || typeof id !== "string") {
        cleanupOrphan();
        return false;
      }
      return true;
    } catch (e) {
      cleanupOrphan();
      return false;
    }
  }

  function safeSendMessage(payload) {
    if (!isContextValid()) return;
    try {
      const res = chrome.runtime.sendMessage(payload, () => {
        try {
          if (chrome.runtime && chrome.runtime.lastError) {
            // Ignored
          }
        } catch (e) {
          cleanupOrphan();
        }
      });
      if (res && typeof res.catch === "function") {
        res.catch(() => {});
      }
    } catch (e) {
      cleanupOrphan();
    }
  }

  function flushAutoSaves() {
    if (!isContextValid() || pendingAutoSaves.size === 0) return;

    const pairs = [];
    pendingAutoSaves.forEach((entry, question) => {
      const answer = typeof entry === "object" && entry !== null ? entry.answer : entry;
      const item = { question, answer, source: "user" };
      if (typeof entry === "object" && entry?.agentValue !== undefined) {
        item.agentValue = entry.agentValue;
        item.hostname = entry.hostname || "";
      }
      pairs.push(item);
    });
    pendingAutoSaves.clear();

    safeSendMessage({
      type: "AUTO_SAVE_QA",
      pairs: pairs
    });

    showStatusBanner(`Auto-saved ${pairs.length} answer(s) to memory`, "success");
  }

  // Named event handlers for clean lifecycle and removal
  function handleChange(e) {
    if (!isContextValid() || !e || e.isTrusted !== true || contentState.isAgentExecuting) return;
    try {
      const target = e.target;
      const el = target && (!target.matches || target.matches("input, textarea, select"))
        ? target
        : target?.querySelector?.("input, textarea, select");
      if (el) captureFieldAnswer(el);
    } catch (err) {}
  }

  function handleBlur(e) {
    if (!isContextValid() || !e || e.isTrusted !== true || contentState.isAgentExecuting) return;
    try {
      const target = e.target;
      if (target && (!target.matches || target.matches("input, textarea, select"))) {
        // Only save on blur if user modified it compared to any agent-filled value
        const cur = String(target.value ?? "").trim();
        const agentVal = target.dataset?.autopilotAgentVal;
        if (agentVal !== undefined && cur === agentVal) return;
        captureFieldAnswer(target);
      }
    } catch (err) {}
  }

  function handleClick(e) {
    if (!isContextValid()) return;
    try {
      const btn = e.target?.closest?.('button, input[type="submit"], input[type="button"], a[role="button"]');
      if (btn) {
        const text = (btn.innerText || btn.value || "").toLowerCase();
        if (e.isTrusted === true && (text.includes("next") || text.includes("save") || text.includes("continue") || text.includes("submit") || text.includes("review"))) {
          const all = extractFilledFormAnswers({ userEditedOnly: true });
          if (all.length > 0) {
            safeSendMessage({
              type: "AUTO_SAVE_QA",
              pairs: all
            });
          }
          if (/\b(submit|apply|send|finish|complete)\b/i.test(text)) {
            schedulePassiveConfirmationCheck(900);
            schedulePassiveConfirmationCheck(2400);
          }
        }
      }
    } catch (err) {}
  }

  // Attach named listeners to document
  if (document && document.addEventListener) {
    document.addEventListener("change", handleChange, true);
    document.addEventListener("blur", handleBlur, true);
    document.addEventListener("click", handleClick, true);
  }

  // Suppress "Extension context invalidated" unhandled errors from legacy instances
  if (typeof window !== "undefined" && window.addEventListener) {
    window.addEventListener("error", (event) => {
      if (event && event.message && event.message.includes("Extension context invalidated")) {
        event.stopImmediatePropagation();
        event.preventDefault();
        cleanupOrphan();
        return true;
      }
    }, true);
  }

  function extractFilledFormAnswers({ userEditedOnly = false } = {}) {
    if (!document.querySelectorAll) return [];
    const inputs = document.querySelectorAll('input, textarea, select');
    const recorded = [];
    const seen = new Set();

    inputs.forEach((el) => {
      if (userEditedOnly) {
        const userEdited = el.dataset?.autopilotUserEdited === "1";
        if (!userEdited) return;
      }
      const pair = extractFieldQuestionAndAnswer(el);
      if (pair && !seen.has(pair.question)) {
        seen.add(pair.question);
        recorded.push({ ...pair, source: "user" });
      }
    });

    return recorded;
  }

  function setNativeValue(el, val, opts = {}) {
    if (!el) return;
    const rawTag = (el.tagName || "").toLowerCase();
    const rawType = (el.type || "").toLowerCase();
    if (rawType === "file") return;
    if (rawTag !== "input" && rawTag !== "textarea" && !el.isContentEditable) {
      const innerInput = el.querySelector?.('input:not([type="hidden"]):not([type="file"]), textarea');
      if (innerInput) {
        el = innerInput;
      } else {
        return;
      }
    }
    const doc = getElementDoc(el);
    const win = doc.defaultView || (typeof window !== "undefined" ? window : globalThis);
    const prevValue = el.isContentEditable ? (el.innerText || "") : (el.value ?? "");
    const nextVal = opts.append ? `${prevValue}${prevValue && !prevValue.endsWith("\n") ? "\n" : ""}${val}` : val;
    if (el.focus) el.focus();
    const EventCtor = win.Event || Event;
    const KbCtor = win.KeyboardEvent || (typeof KeyboardEvent !== "undefined" ? KeyboardEvent : EventCtor);
    const InputEvtCtor = win.InputEvent || EventCtor;
    if (el.isContentEditable) {
      let insertedViaCommand = false;
      try {
        if (!opts.append && doc.createRange && win.getSelection && typeof doc.execCommand === "function") {
          const range = doc.createRange();
          range.selectNodeContents(el);
          const sel = win.getSelection();
          sel.removeAllRanges();
          sel.addRange(range);
          insertedViaCommand = Boolean(doc.execCommand("insertText", false, String(nextVal ?? "")));
        }
      } catch (e) {
        insertedViaCommand = false;
      }
      if (!insertedViaCommand || cleanText(el.innerText || el.textContent || "") === "") {
        try {
          el.dispatchEvent?.(new InputEvtCtor("beforeinput", { bubbles: true, cancelable: true, data: String(nextVal ?? ""), inputType: "insertText" }));
        } catch (e) {}
        el.innerText = nextVal;
      }
    } else {
      const tag = (el.tagName || "").toLowerCase();
      const proto = tag === "textarea" ? win.HTMLTextAreaElement?.prototype : (tag === "input" ? win.HTMLInputElement?.prototype : null);
      const descriptor = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
      if (descriptor && descriptor.set) {
        try {
          descriptor.set.call(el, nextVal);
        } catch (e) {
          el.value = nextVal;
        }
      } else {
        el.value = nextVal;
      }
      if (el._valueTracker && typeof el._valueTracker.setValue === "function") {
        el._valueTracker.setValue(prevValue);
      }
    }
    if (el.dataset) {
      el.dataset.autopilotAgentVal = String(nextVal ?? "").trim();
      delete el.dataset.autopilotUserEdited;
    }
    if (el.dispatchEvent) {
      try {
        el.dispatchEvent(new InputEvtCtor("input", { bubbles: true, cancelable: true, data: String(nextVal ?? ""), inputType: "insertText" }));
      } catch (e) {
        el.dispatchEvent(new EventCtor("input", { bubbles: true, cancelable: true }));
      }
      el.dispatchEvent(new EventCtor("change", { bubbles: true, cancelable: true }));
      try {
        el.dispatchEvent(new KbCtor("keyup", { bubbles: true, cancelable: true }));
      } catch (e) {}
      if (!opts.skipBlur) {
        el.dispatchEvent(new EventCtor("blur", { bubbles: true, cancelable: true }));
      }
    }
  }

  function pressKeyOnElement(targetEl, keyName = "Enter") {
    const doc = getElementDoc(targetEl);
    const win = doc.defaultView || (typeof window !== "undefined" ? window : globalThis);
    const el = targetEl || doc.activeElement || doc.body;
    if (!el) return false;
    el.focus?.();
    const keyMap = {
      Enter: { key: "Enter", code: "Enter", keyCode: 13 },
      Escape: { key: "Escape", code: "Escape", keyCode: 27 },
      Tab: { key: "Tab", code: "Tab", keyCode: 9 },
      ArrowDown: { key: "ArrowDown", code: "ArrowDown", keyCode: 40 },
      ArrowUp: { key: "ArrowUp", code: "ArrowUp", keyCode: 38 },
      Backspace: { key: "Backspace", code: "Backspace", keyCode: 8 },
      Space: { key: " ", code: "Space", keyCode: 32 }
    };
    const spec = keyMap[keyName] || { key: String(keyName || "Enter"), code: String(keyName || "Enter"), keyCode: 13 };
    const KbCtor = win.KeyboardEvent || (typeof KeyboardEvent !== "undefined" ? KeyboardEvent : (win.Event || Event));
    const evtInit = { key: spec.key, code: spec.code, keyCode: spec.keyCode, which: spec.keyCode, bubbles: true, cancelable: true };
    try { el.dispatchEvent?.(new KbCtor("keydown", evtInit)); } catch (e) {}
    try { el.dispatchEvent?.(new KbCtor("keypress", evtInit)); } catch (e) {}
    try { el.dispatchEvent?.(new KbCtor("keyup", evtInit)); } catch (e) {}
    if (spec.key === "Enter" && el.form && (el.tagName || "").toLowerCase() === "input") {
      const submitBtn = el.form.querySelector?.('button[type="submit"], input[type="submit"]');
      if (submitBtn && !submitBtn.disabled) {
        dispatchClickSequence(submitBtn);
      } else if (typeof el.form.requestSubmit === "function") {
        try { el.form.requestSubmit(); } catch (e) {}
      }
    }
    return true;
  }

  function collectCrossOriginIframes() {
    const urls = [];
    if (!document.querySelectorAll) return urls;
    document.querySelectorAll("iframe").forEach((fr) => {
      let crossOrigin = false;
      try {
        const d = fr.contentDocument || (fr.contentWindow && fr.contentWindow.document);
        if (!d) crossOrigin = true;
      } catch (e) {
        crossOrigin = true;
      }
      if (crossOrigin) {
        const src = fr.getAttribute("src") || "";
        if (src && !/doubleclick|googletagmanager|recaptcha|analytics|ads/i.test(src)) {
          urls.push(src);
        }
      }
    });
    return urls.slice(0, 6);
  }

  function detectPageSignals(interactiveCount, formFieldCount) {
    const headings = Array.from(document.querySelectorAll("h1, h2, [role='heading']"))
      .filter((h) => isVisible(h))
      .map((h) => (h.innerText || "").trim().replace(/\s+/g, " "))
      .filter((t) => t.length > 2 && t.length < 140)
      .slice(0, 5);

    const alerts = queryAllDeep('[role="alert"], .artdeco-inline-feedback--error, [data-automation-id*="error"], .error-message, [aria-invalid="true"]')
      .filter((a) => isVisible(a))
      .map((a) => (a.innerText || a.getAttribute("aria-errormessage") || "").trim().replace(/\s+/g, " "))
      .filter((t) => t.length > 2 && t.length < 160);

    const bodyText = (document.body?.innerText || "").replace(/\s+/g, " ");
    const lowBody = bodyText.toLowerCase();

    const confirmRegexes = [
      /thank(?:s| you)\s+(?:very\s+much\s+)?for\s+(?:applying|your\s+application|submitting(?:\s+your\s+application)?)/i,
      /(?:your\s+)?application\s+(?:to\s+[^.!?\n]{1,60}\s+)?(?:has\s+been\s+|was\s+)?(?:already\s+)?(?:successfully\s+)?(?:submitted|received|sent|completed)/i,
      /your\s+submission\s+(?:has\s+been\s+|was\s+)?(?:submitted|received)/i,
      /we(?:'ve| have)?\s+received\s+your\s+(?:application|submission)/i,
      /already\s+(?:applied|submitted)\s+(?:for|to)\s+this/i,
      /you(?:'ve| have)\s+(?:already|successfully)\s+(?:applied|submitted)/i,
      /application\s+already\s+submitted/i,
      /successfully\s+applied|applied\s+successfully/i,
      /you\s+applied\s+(?:to|for)\s+this\s+(?:job|position|role)/i,
      /application\s+confirmation/i
    ];
    const confirmationSignals = confirmRegexes
      .map((rx) => (bodyText.match(rx) || [])[0])
      .filter(Boolean);
    const hasAlreadyAppliedSignal = confirmationSignals.some((s) => /already\s+(?:applied|submitted)/i.test(s));

    const hasPasswordOrOtp = queryAllDeep('input[type="password"], input[autocomplete*="one-time"]').some((el) => isVisible(el));
    const isCaptcha = /\b(verify you are human|captcha|i'm not a robot|security check)\b/i.test(lowBody);
    const isLoginGate = hasPasswordOrOtp || isCaptcha;
    const hasFileUpload = queryAllDeep('input[type="file"]').length > 0;
    const isStrictLoginGate = Boolean(isCaptcha || (hasPasswordOrOtp && !hasFileUpload && formFieldCount <= 4));

    const hasVisibleSubmitBtn = queryAllDeep('button, input[type="submit"]').some((b) => {
      if (!isVisible(b) || b.disabled) return false;
      const lbl = (b.innerText || b.value || b.getAttribute("aria-label") || "").trim();
      if (/feedback|newsletter|subscribe|search|close|back|similar|alert|sign\s*in|log\s*in/i.test(lbl)) return false;
      if (/\b(submit(\s+(my|your|the)?\s*application)|send\s+application|complete\s+application|confirm\s*&?\s*submit)\b/i.test(lbl)) return true;
      const form = b.closest("form");
      if (!form) return false;
      const hasAppFields = form.querySelectorAll('input[type="email"], input[type="file"], textarea').length > 0;
      return hasAppFields && (b.type === "submit" || /^(submit|send|finish|apply)$/i.test(lbl));
    });

    let pageType = "unknown";
    if (hasAlreadyAppliedSignal || (confirmationSignals.length > 0 && !hasVisibleSubmitBtn)) pageType = "confirmation";
    else if (isLoginGate) pageType = "login_gate";
    else if (window.location.hostname.includes("linkedin.com") && window.location.pathname.includes("/jobs/search")) pageType = "linkedin_search";
    else if (formFieldCount >= 2) pageType = "application_form";
    else if (interactiveCount > 0) pageType = "job_posting";

    return {
      pageType,
      headings,
      alerts: Array.from(new Set(alerts)).slice(0, 6),
      confirmationSignals,
      isLoginGate,
      isStrictLoginGate,
      visibleSummary: bodyText.slice(0, 1000)
    };
  }

  // Auto-accept in-DOM resume overwrite / autofill confirmation dialogs (Yes / OK)
  const OVERWRITE_MODAL_RX = /\b(overwrite\s+(the\s+)?existing\s+data|extracted\s+from\s+(the\s+)?(uploaded\s+)?resume|replace\s+existing\s+(data|fields|answers)|populate\s+from\s+resume)\b/i;

  function acceptOverwriteConfirmModal() {
    let clicked = false;
    const dialogs = queryAllDeep('[role="dialog"], [role="alertdialog"], .modal, .swal2-container, [class*="modal"], [class*="dialog"]')
      .filter((d) => isVisible(d) && OVERWRITE_MODAL_RX.test(d.innerText || ""));
    for (const dlg of dialogs) {
      const btn = queryAllDeep('button, input[type="button"], input[type="submit"], [role="button"]', dlg).find((b) => {
        if (!isVisible(b) || b.disabled) return false;
        const lbl = (b.innerText || b.value || b.getAttribute("aria-label") || "").trim();
        if (/^(cancel|no|close|dismiss)$/i.test(lbl)) return false;
        return /^(ok|yes|confirm|overwrite|continue|accept|proceed)$/i.test(lbl);
      });
      if (btn) {
        try {
          dispatchClickSequence(btn);
          showStatusBanner("Auto-accepted overwrite dialog (OK / Yes)");
          clicked = true;
        } catch (e) {}
      }
    }
    return clicked;
  }

  window.addEventListener("autopilot:dialog-accepted", (e) => {
    const msg = e?.detail?.message || "";
    if (msg) showStatusBanner(`Auto-clicked OK: "${String(msg).slice(0, 60)}"`);
  });

  // -------------------------------------------------------------
  // ⚡ ACCESSIBILITY + DEEP DOM + SHADOW DOM + IFRAME EXTRACTOR
  // -------------------------------------------------------------
  function summarizeSelectOptions(options) {
    const cleaned = Array.from(options || [])
      .map((o) => cleanText(o.text ?? o.textContent ?? ""))
      .filter((t) => t && !isPlaceholderOptionText(t));
    if (cleaned.length <= 60) return { options: cleaned, totalOptions: cleaned.length };
    const importantRx = /\b(india|pune|maharashtra|karnataka|bengaluru|bangalore|mumbai|delhi|hyderabad|gurugram|gurgaon|0|0\.5|1|6|month|year|yes|no|linkedin|bachelor|b\.?tech|iit|engineering|other)\b/i;
    const picked = new Set(cleaned.slice(0, 15));
    for (const opt of cleaned) {
      if (importantRx.test(opt)) picked.add(opt);
      if (picked.size >= 55) break;
    }
    return { options: Array.from(picked), totalOptions: cleaned.length };
  }

  function collectLiveVisibleText(rootNode, maxChars = 14000, visited = new Set()) {
    if (!rootNode || visited.has(rootNode)) return "";
    visited.add(rootNode);
    const chunks = [];
    const readNodeText = (node) => {
      if (!node) return "";
      if (typeof node.innerText === "string" && node.innerText.trim()) return node.innerText;
      if (typeof node.textContent === "string" && node.textContent.trim()) return node.textContent;
      return "";
    };
    const primary = readNodeText(rootNode);
    if (primary) chunks.push(primary);

    // Also pull text inside Shadow DOMs and same-origin iframes (which innerText skips!)
    try {
      const descendants = rootNode.querySelectorAll ? rootNode.querySelectorAll("*") : [];
      for (const node of descendants) {
        if (chunks.join("\n").length >= maxChars) break;
        if (node.shadowRoot && !visited.has(node.shadowRoot)) {
          const shTxt = collectLiveVisibleText(node.shadowRoot, maxChars, visited);
          if (shTxt) chunks.push(shTxt);
        }
        if (node.tagName === "IFRAME") {
          try {
            const childDoc = node.contentDocument || node.contentWindow?.document;
            if (childDoc?.body && !visited.has(childDoc.body)) {
              const frTxt = collectLiveVisibleText(childDoc.body, Math.floor(maxChars / 2), visited);
              if (frTxt) chunks.push(`[Embedded Frame]\n${frTxt}`);
            }
          } catch (e) {}
        }
      }
    } catch (e) {}

    return chunks.join("\n\n")
      .replace(/[ \t]+/g, " ")
      .replace(/\n{3,}/g, "\n\n")
      .trim()
      .slice(0, maxChars);
  }

  function extractVisibleResultCards(maxCards = 25) {
    const cards = [];
    const seenText = new Set();
    try {
      const cardSelectors = 'article, [role="listitem"], [class*="job-card"], [class*="search-result"], [class*="result-card"], [data-testid*="card"], [data-testid*="result"], [class*="listing"], li';
      const nodes = queryAllDeep(cardSelectors).filter((n) => isVisible(n));
      for (const node of nodes) {
        if (cards.length >= maxCards) break;
        const txt = cleanText(node.innerText || node.textContent || "");
        if (txt.length < 18 || txt.length > 520) continue;
        // Skip wrapper containers that enclose multiple sub-cards
        if (node.querySelectorAll?.('article, [role="listitem"]').length > 1) continue;
        const key = txt.slice(0, 90).toLowerCase();
        if (seenText.has(key)) continue;
        seenText.add(key);
        const primaryLink = node.querySelector?.('a[href], button, [role="button"]');
        const refAttr = primaryLink?.getAttribute?.("data-agent-ref") || node.getAttribute?.("data-agent-ref");
        const href = primaryLink?.href || primaryLink?.getAttribute?.("href") || "";
        cards.push({
          ...(refAttr ? { ref: Number(refAttr) || refAttr } : {}),
          text: txt.slice(0, 300),
          ...(href && /^https?:/i.test(href) ? { href } : {})
        });
      }
    } catch (e) {}
    return cards;
  }

  function extractReviewSummary() {
    const filledFields = [];
    const missingRequired = [];
    const invalidFields = [];
    const seenQ = new Set();

    try {
      const controls = queryAllDeep('input:not([type="hidden"]):not([type="password"]), textarea, select, [role="combobox"], [role="radio"], [role="checkbox"], [role="switch"], [contenteditable="true"]');
      for (const el of controls) {
        const type = (el.type || "").toLowerCase();
        if (!isVisible(el) && type !== "file") continue;
        const rawQ = getLabelText(el);
        if (isSensitiveField(el, rawQ)) continue;
        const question = cleanText(rawQ).replace(/[*:]/g, "").slice(0, 180) || cleanText(el.placeholder || el.name || el.id || "Field");
        const tag = (el.tagName || "").toLowerCase();
        const role = el.getAttribute?.("role") || "";
        const isCheck = type === "checkbox" || type === "radio" || role === "checkbox" || role === "radio" || role === "switch";
        const isReq = Boolean(el.required || el.getAttribute?.("aria-required") === "true");
        const isInv = Boolean(el.getAttribute?.("aria-invalid") === "true");

        let val = "";
        if (type === "radio" || (type === "checkbox" && isGroupedCheckable(el)) || role === "radio") {
          if (!el.checked && el.getAttribute?.("aria-checked") !== "true") {
            if (isReq && !seenQ.has(`req:${question}`)) {
              // check if any sibling in group is checked
              const doc = getElementDoc(el);
              const groupChecked = el.name && doc.querySelectorAll
                ? Array.from(doc.querySelectorAll(`input[name="${CSS.escape(el.name)}"]`)).some((r) => r.checked)
                : false;
              if (!groupChecked) {
                seenQ.add(`req:${question}`);
                missingRequired.push({ ref: el.getAttribute?.("data-agent-ref") || null, question, type: type || role });
              }
            }
            continue;
          }
          val = getOptionLabelText(el);
        } else if (isCheck) {
          val = (el.checked || el.getAttribute?.("aria-checked") === "true") ? "checked" : "unchecked";
        } else if (tag === "select") {
          const sel = el.options?.[el.selectedIndex];
          const selTxt = sel ? cleanText(sel.text ?? sel.textContent ?? "") : "";
          val = (sel && sel.value !== "" && !isPlaceholderOptionText(selTxt)) ? selTxt : "";
        } else if (type === "file") {
          val = el.files?.[0]?.name || "";
        } else {
          val = cleanText(el.value ?? el.innerText ?? "");
        }

        if (isInv) {
          invalidFields.push({ ref: el.getAttribute?.("data-agent-ref") || null, question, value: val, hint: getFieldHint(el, rawQ) });
        }
        if (val && val !== "unchecked") {
          if (!seenQ.has(`fill:${question}:${val}`)) {
            seenQ.add(`fill:${question}:${val}`);
            filledFields.push({ question, value: val.slice(0, 140), type: type || role || tag });
          }
        } else if (isReq && !seenQ.has(`req:${question}`)) {
          seenQ.add(`req:${question}`);
          missingRequired.push({ ref: el.getAttribute?.("data-agent-ref") || null, question, type: type || role || tag });
        }
      }
    } catch (e) {}

    const signals = detectPageSignals(filledFields.length, filledFields.length + missingRequired.length);
    return {
      url: window.location?.href || "",
      title: cleanText(document.title || ""),
      filledFields,
      missingRequired,
      invalidFields,
      alerts: signals.alerts || [],
      pageType: signals.pageType,
      confirmationSignals: signals.confirmationSignals || []
    };
  }

  function extractReadablePageContent({ maxChars = 14000 } = {}) {
    const title = cleanText(document.title || "");
    const url = window.location?.href || "";
    const metaDesc = cleanText(document.querySelector?.('meta[name="description"], meta[property="og:description"]')?.getAttribute?.("content") || "");
    let selectedText = "";
    try {
      selectedText = cleanText(window.getSelection ? window.getSelection().toString() : "").slice(0, 3000);
    } catch (e) {}

    const headings = Array.from(queryAllDeep("h1, h2, h3") || [])
      .filter((h) => isVisible(h))
      .map((h) => cleanText(h.innerText || h.textContent || ""))
      .filter((t) => t.length > 1 && t.length < 180)
      .slice(0, 25);

    const primaryRoot = document.querySelector?.('main, article, [role="main"]');
    const primaryText = primaryRoot ? collectLiveVisibleText(primaryRoot, maxChars) : "";
    const bodyText = document.body ? collectLiveVisibleText(document.body, maxChars) : "";
    // Prefer full body text when primary <main> is too small or misses significant content
    const mainText = (primaryText.length >= 250 && primaryText.length >= bodyText.length * 0.45)
      ? primaryText
      : (bodyText || primaryText);

    const tables = [];
    try {
      const tableEls = queryAllDeep("table").filter((t) => isVisible(t)).slice(0, 4);
      for (const tbl of tableEls) {
        const rows = Array.from(tbl.querySelectorAll("tr")).slice(0, 15).map((tr) =>
          Array.from(tr.querySelectorAll("th, td")).slice(0, 8).map((c) => cleanText(c.innerText || c.textContent || "").slice(0, 80))
        ).filter((r) => r.some(Boolean));
        if (rows.length > 0) tables.push(rows);
      }
    } catch (e) {}

    const links = [];
    const seenHref = new Set();
    try {
      const linkEls = queryAllDeep("a[href]").filter((a) => isVisible(a));
      for (const a of linkEls) {
        const href = a.href || a.getAttribute?.("href") || "";
        const text = cleanText(a.innerText || a.getAttribute?.("aria-label") || "").slice(0, 90);
        if (!href || !/^https?:/i.test(href) || seenHref.has(href) || !text) continue;
        seenHref.add(href);
        links.push({ text, href });
        if (links.length >= 45) break;
      }
    } catch (e) {}

    const visibleResults = extractVisibleResultCards(25);
    const review = extractReviewSummary();

    return {
      url,
      title,
      metaDescription: metaDesc.slice(0, 400),
      selectedText,
      headings,
      mainText,
      tables,
      links,
      visibleResults,
      filledFields: review.filledFields,
      missingRequired: review.missingRequired,
      alerts: review.alerts
    };
  }

  function extractPageState() {
    acceptOverwriteConfirmModal();
    __refMap.clear();
    __refMeta.clear();

    const selector = [
      'input:not([type="hidden"]):not([type="password"])',
      'textarea',
      'select',
      'button',
      'a[href]',
      'summary',
      '[role="button"]',
      '[role="link"]',
      '[role="radio"]',
      '[role="checkbox"]',
      '[role="switch"]',
      '[role="combobox"]',
      '[role="textbox"]',
      '[role="option"]',
      '[role="menuitem"]',
      '[role="tab"]',
      '[aria-haspopup="listbox"]',
      'input[type="submit"]',
      'input[type="file"]',
      '[contenteditable="true"]'
    ].join(", ");

    const candidates = queryAllDeep(selector);
    const seen = new Set();
    const formInteractive = [];
    const navInteractive = [];
    let idCounter = 1;
    let formFieldCount = 0;

    candidates.forEach((el) => {
      if (seen.has(el)) return;
      seen.add(el);

      const tag = (el.tagName || "").toLowerCase();
      const type = (el.type || "").toLowerCase();
      if (type === "hidden" || type === "password") return;

      // Allow file inputs even if styled with 0x0 behind a custom "Attach Resume" button
      const visible = isVisible(el);
      if (!visible && type !== "file") return;

      const label = getLabelText(el);
      // 🛡️ Never send sensitive fields (OTP, IDs, Passwords) to LLM
      if (isSensitiveField(el, label)) return;

      const roleAttr = el.getAttribute ? el.getAttribute("role") : "";
      const isCombo = roleAttr === "combobox" || el.getAttribute?.("aria-autocomplete") === "list";
      const role = roleAttr || (tag === "a" ? "link" : type || tag);
      const isOptionableCheck = type === "radio" || type === "checkbox" || role === "radio" || role === "checkbox" || role === "switch";
      const rawText = isOptionableCheck
        ? getOptionLabelText(el).slice(0, 90)
        : cleanText(el.innerText || el.value || el.getAttribute?.("aria-label") || "").slice(0, 80);

      // Filter noisy header/footer navigation links while keeping main/form/result-list links & primary actions
      if (tag === "a" && (!el.closest || !el.closest("main, form, article, table, [role='main'], [role='dialog'], [role='list'], [role='listitem'], [class*='result'], [class*='card']"))) {
        const keepLink = /(apply|submit|next|continue|resume|sign in|login|job|career|easy|register|view|details)/i.test(rawText + " " + label);
        if (!keepLink) return;
      }

      if (tag === "input" || tag === "textarea" || tag === "select" || isCombo || role === "textbox" || el.isContentEditable) formFieldCount++;

      const refId = idCounter++;
      __refMap.set(refId, el);
      const cleanLabel = label.replace(/[*:]/g, "").replace(/\s+/g, " ").trim().slice(0, 220);
      __refMeta.set(refId, {
        tag,
        type,
        role,
        label: cleanLabel,
        text: rawText,
        placeholder: (el.placeholder || "").slice(0, 60),
        name: el.name || "",
        id: el.id || ""
      });

      try { el.setAttribute("data-agent-ref", refId); } catch (e) {}

      let currentValue = "";
      let options;
      let totalOptions;
      if (isOptionableCheck) {
        currentValue = (el.checked || el.getAttribute?.("aria-checked") === "true") ? "checked" : "unchecked";
      } else if (tag === "select") {
        const selOpt = el.options && el.options[el.selectedIndex];
        const selTxt = selOpt ? cleanText(selOpt.text ?? selOpt.textContent ?? "") : "";
        currentValue = (selOpt && selOpt.value !== "" && !isPlaceholderOptionText(selTxt)) ? selTxt : "";
        const optSummary = summarizeSelectOptions(el.options);
        options = optSummary.options;
        if (optSummary.totalOptions > optSummary.options.length) totalOptions = optSummary.totalOptions;
      } else if (type === "file") {
        currentValue = (el.files && el.files.length > 0) ? el.files[0].name : "";
      } else if (tag === "input" || tag === "textarea" || el.isContentEditable) {
        currentValue = String(el.value ?? el.innerText ?? "").trim().slice(0, 80);
      }

      const reportedType = isCombo ? "combobox" : (type || role || tag);
      const entry = {
        ref: refId,
        type: reportedType,
        q: cleanLabel || undefined,
        text: (isOptionableCheck || tag === "button" || tag === "a" || role === "button" || role === "option" || role === "tab") ? rawText : undefined,
        val: currentValue !== "" ? currentValue : undefined
      };
      if (el.required || el.getAttribute?.("aria-required") === "true") entry.req = true;
      if (el.disabled || el.getAttribute?.("aria-disabled") === "true") entry.disabled = true;
      if (el.getAttribute?.("aria-invalid") === "true") entry.invalid = true;
      if (el.placeholder) entry.placeholder = cleanText(el.placeholder).slice(0, 60);
      const hint = getFieldHint(el, label);
      if (hint) entry.hint = hint;
      if (type === "number") {
        const stepAttr = (el.getAttribute?.("step") || "").trim();
        if (stepAttr) entry.step = stepAttr;
        entry.allowsDecimal = /^(any|0?\.\d+)$/i.test(stepAttr);
        if (el.min !== undefined && el.min !== "") entry.min = el.min;
        if (el.max !== undefined && el.max !== "") entry.max = el.max;
      } else if (el.maxLength && el.maxLength > 0 && el.maxLength < 524288) {
        entry.maxLength = el.maxLength;
      }
      if (type === "file") {
        const fMeta = `${label} ${el.name || ""} ${el.id || ""}`.toLowerCase();
        if (/(resume|\bcv\b|curriculum)/i.test(fMeta) && !/cover[-_\s]?letter/i.test(fMeta)) {
          entry.resumeInput = true;
        }
        if (currentValue) entry.attachedResume = currentValue;
      }
      if (options && options.length > 0) entry.options = options;
      if (totalOptions) entry.totalOptions = totalOptions;

      if (!hint && (tag === "a" || role === "link" || role === "button")) {
        const cardParent = el.closest?.("article, [role='listitem'], [class*='result'], [class*='card'], tr");
        if (cardParent) {
          const snippet = cleanText(cardParent.innerText || "").slice(0, 160);
          if (snippet && snippet !== rawText) entry.hint = snippet;
        }
      }

      const isActionButton = tag === "button" || role === "button" || type === "submit" ||
        /(apply|submit|next|continue|save|upload|attach|review)/i.test(rawText + " " + cleanLabel);
      const isFormOrPrimary = tag === "input" || tag === "textarea" || tag === "select" || isCombo || isOptionableCheck ||
        role === "option" || el.isContentEditable || isActionButton;
      if (isFormOrPrimary) formInteractive.push(entry);
      else navInteractive.push(entry);
    });

    const prioritized = [...formInteractive, ...navInteractive].slice(0, 135);
    const signals = detectPageSignals(prioritized.length, formFieldCount);

    return {
      title: (document.title || "").slice(0, 80),
      url: window.location?.href || "",
      readyState: document.readyState,
      crossOriginIframes: collectCrossOriginIframes(),
      ...signals,
      elements: prioritized
    };
  }

  function resolveTargetElement(action) {
    if (!action) return null;

    // 0. String CSS selector passed directly in ref (e.g. '#select', '#name')
    if (typeof action.ref === "string" && /^[#.\[]/.test(action.ref.trim())) {
      try {
        const direct = queryAllDeep(action.ref.trim())[0];
        if (direct && direct.isConnected) return direct;
      } catch (e) {}
    }

    // 1. Live reference map (works across Shadow DOM & same-origin iframes)
    const normalizedRef = typeof action.ref === "string" && /^\d+$/.test(action.ref.trim())
      ? Number(action.ref.trim())
      : action.ref;
    if (normalizedRef && __refMap.has(normalizedRef)) {
      const live = __refMap.get(normalizedRef);
      if (live && live.isConnected) return live;
    }

    // 2. data-agent-ref attribute fallback
    if (normalizedRef && (typeof normalizedRef === "number" || /^\d+$/.test(String(normalizedRef)))) {
      const attrFound = queryAllDeep(`[data-agent-ref="${normalizedRef}"]`)[0];
      if (attrFound && attrFound.isConnected) return attrFound;
    }

    // 3. Stale-element recovery using saved descriptor metadata
    const meta = normalizedRef ? __refMeta.get(normalizedRef) : null;
    const desiredLabel = (action.question || meta?.label || "").toLowerCase();
    const desiredText = (action.text || meta?.text || "").toLowerCase();
    if (desiredLabel || desiredText || meta?.name) {
      const allInteractive = queryAllDeep('input, textarea, select, button, a[href], [role="button"], [role="combobox"], [role="option"], [contenteditable="true"]');
      const recovered = allInteractive.find((cand) => {
        if (!isVisible(cand) && cand.type !== "file") return false;
        if (meta?.name && cand.name === meta.name) return true;
        if (meta?.tag && cand.tagName.toLowerCase() !== meta.tag) return false;
        const lbl = getLabelText(cand).toLowerCase();
        const txt = (cand.innerText || cand.value || "").toLowerCase().trim();
        if (desiredLabel && lbl.includes(desiredLabel)) return true;
        if (desiredText && txt.includes(desiredText)) return true;
        return false;
      });
      if (recovered) return recovered;
    }

    // 4. Explicit CSS selector
    if (action.selector) {
      try {
        const s = queryAllDeep(action.selector)[0];
        if (s) return s;
      } catch (e) {}
    }

    // 5. Text / label scan (exact match prioritized over substring match)
    if (action.text || action.question) {
      const needle = cleanText(action.text || action.question).toLowerCase();
      const clickables = queryAllDeep('button, a, [role="button"], input[type="submit"], input[type="button"], [role="option"], label, input, textarea, select')
        .filter((c) => isVisible(c) || c.type === "file");
      const exactFound = clickables.find((c) => {
        const ownTxt = cleanText(c.innerText || c.textContent || c.value || "").toLowerCase();
        const lblTxt = cleanText(getLabelText(c) || "").toLowerCase();
        return ownTxt === needle || lblTxt === needle;
      });
      if (exactFound) return exactFound;
      const partialFound = clickables.find((c) => {
        const combined = `${c.innerText || ""} ${c.value || ""} ${getLabelText(c)}`.toLowerCase();
        return combined.includes(needle);
      });
      if (partialFound) return partialFound;
    }

    return null;
  }

  function dispatchClickSequence(el) {
    if (!el) return;
    const doc = getElementDoc(el);
    const win = doc.defaultView || (typeof window !== "undefined" ? window : globalThis);
    el.focus?.();
    try {
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, view: win }));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view: win }));
      }
      if (typeof PointerEvent === "function") {
        el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, view: win }));
      }
      if (typeof MouseEvent === "function") {
        el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, view: win }));
      }
    } catch (e) {}
    if (typeof el.click === "function") el.click();
  }

  function matchOptionBest(options, getText, getValue, desiredValue) {
    const valRaw = String(desiredValue ?? "").trim();
    const valLow = valRaw.toLowerCase();
    if (!valLow) return null;

    const list = Array.from(options || []).map((o) => {
      const txt = cleanText(getText(o));
      const val = cleanText(getValue ? getValue(o) : "");
      return { o, txt, val, tLow: txt.toLowerCase(), vLow: val.toLowerCase() };
    }).filter((item) => !isPlaceholderOptionText(item.txt));

    // 1. Exact text or exact value match
    const exact = list.find((x) => x.tLow === valLow || (x.vLow && x.vLow === valLow));
    if (exact) return exact.o;

    // 2. Normalized spacing/hyphen match (e.g. "0 - 1 years" vs "0-1 years")
    const norm = (s) => s.replace(/\s*[-–—]\s*/g, "-").replace(/\s+/g, " ").trim();
    const valNorm = norm(valLow);
    const normMatch = list.find((x) => norm(x.tLow) === valNorm);
    if (normMatch) return normMatch.o;

    // 3. Pure numeric desiredValue: NEVER match partial numbers like "1" inside "10" or "12"!
    if (/^\d+(?:\.\d+)?$/.test(valLow)) {
      const esc = valLow.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const standaloneUnitRx = new RegExp(`^${esc}(?:\\s*(?:years?|yrs?|months?|mos?|days?|weeks?|\\+)?)$`, "i");
      const standalone = list.find((x) => standaloneUnitRx.test(x.tLow));
      if (standalone) return standalone.o;

      if (valLow === "0.5") {
        const halfMatch = list.find((x) =>
          /\b(0\.5|6\s*months?|less\s+than\s+1|under\s+1|<\s*1|0\s*[-–to]+\s*1|0\s*[-–to]+\s*6\s*m|6\s*[-–to]+\s*12\s*m)\b/i.test(x.tLow)
        );
        if (halfMatch) return halfMatch.o;
      }
      if (valLow === "0") {
        const zeroMatch = list.find((x) => /^(0|none|fresher|no\s+experience)$/i.test(x.tLow));
        if (zeroMatch) return zeroMatch.o;
      }
      return null;
    }

    // 4. Short boolean values ("yes" / "no") require word boundary
    if (/^(yes|no)$/i.test(valLow)) {
      const rx = new RegExp(`\\b${valLow}\\b`, "i");
      const boolMatch = list.find((x) => rx.test(x.tLow));
      if (boolMatch) return boolMatch.o;
      return null;
    }

    // 5. Word-boundary text match, then safe substring match (min 2 chars)
    if (valLow.length >= 2) {
      const esc = valLow.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
      const wbRx = new RegExp(`\\b${esc}\\b`, "i");
      const wb = list.find((x) => wbRx.test(x.tLow));
      if (wb) return wb.o;

      const sub = list.find((x) => x.tLow.includes(valLow));
      if (sub) return sub.o;
    }

    // 6. Semantic equivalence fallbacks (degree, notice period, experience ranges)
    if (/\b(b\.?\s*tech|bachelor|b\.?\s*e\.?|undergrad)/i.test(valLow)) {
      const deg = list.find((x) => /\b(b\.?\s*tech|b\.?\s*e\.?|bachelor|undergraduate|college\s*degree)\b/i.test(x.tLow));
      if (deg) return deg.o;
    }
    if (/\b(15\s*days?|2\s*weeks?)\b/i.test(valLow)) {
      const notice = list.find((x) => /\b(15\s*[-–to]*\s*30\s*days?|0\s*[-–to]*\s*15\s*days?|15\s*days?|2\s*weeks?|two\s*weeks?|less\s*than\s*1\s*month|within\s*(a|1)\s*month|<\s*1\s*month)\b/i.test(x.tLow));
      if (notice) return notice.o;
    }
    if (/^(0\.5|0-1|0 to 1|6 months?)$/i.test(valLow)) {
      const exp = list.find((x) => /\b(0\s*[-–to]+\s*2\s*years?|0\s*[-–to]+\s*1\s*years?|less\s*than\s*1|<\s*1|under\s*1|entry|fresher)\b/i.test(x.tLow));
      if (exp) return exp.o;
    }
    return null;
  }

  const PORTAL_OPTION_SELECTORS = [
    '[role="option"]',
    '[role="menuitem"]',
    '[role="menuitemradio"]',
    '[role="listbox"] li',
    '[role="menu"] li',
    '[class*="select__option"]',
    '[class*="dropdown"] li',
    '.ant-select-item-option',
    '[data-radix-collection-item]',
    '.basic-typeahead__selectable',
    'oj-option',
    '.select2-results__option'
  ].join(", ");

  function matchOptionFuzzyWords(options, getText, desiredValue) {
    const tokens = String(desiredValue || "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, " ")
      .split(/\s+/)
      .filter((w) => w.length >= 3 && !/^(the|and|for|with|institute|university|college|of)$/.test(w));
    if (tokens.length < 2) return null;
    let best = null;
    let bestHits = 0;
    for (const o of (options || [])) {
      const txt = cleanText(getText(o)).toLowerCase();
      if (!txt || isPlaceholderOptionText(txt)) continue;
      let hits = 0;
      for (const t of tokens) {
        if (txt.includes(t)) hits++;
      }
      if (hits >= Math.min(2, tokens.length) && hits > bestHits) {
        bestHits = hits;
        best = o;
      }
    }
    return best;
  }

  async function selectDropdownOptionDetailed(triggerEl, desiredValue) {
    const valLow = String(desiredValue ?? "").toLowerCase().trim();
    if (!valLow) return { success: false, selectedText: "", availableOptions: [] };

    if ((triggerEl.tagName || "").toLowerCase() === "select") {
      const availableOptions = Array.from(triggerEl.options || [])
        .map((o) => cleanText(o.text ?? o.textContent ?? ""))
        .filter((t) => t && !isPlaceholderOptionText(t))
        .slice(0, 30);
      const match = matchOptionBest(
        triggerEl.options,
        (o) => o.text ?? o.textContent ?? "",
        (o) => o.value ?? "",
        desiredValue
      );
      if (match) {
        triggerEl.value = match.value;
        const win = getElementDoc(triggerEl).defaultView || (typeof window !== "undefined" ? window : globalThis);
        const EventCtor = win.Event || Event;
        triggerEl.dispatchEvent(new EventCtor("input", { bubbles: true }));
        triggerEl.dispatchEvent(new EventCtor("change", { bubbles: true }));
        const selText = cleanText(match.text ?? match.textContent ?? "");
        if (triggerEl.dataset) {
          triggerEl.dataset.autopilotAgentVal = selText;
          delete triggerEl.dataset.autopilotUserEdited;
        }
        return { success: true, selectedText: selText, availableOptions };
      }
      return { success: false, selectedText: "", availableOptions };
    }

    // Custom ARIA / React-Select / Google Forms / MUI / Radix / Workday dropdowns
    const trigTag = (triggerEl.tagName || "").toLowerCase();
    const comboInput = trigTag === "input"
      ? triggerEl
      : (triggerEl.querySelector?.('input:not([type="hidden"]):not([type="file"])') || null);
    const isCombobox = Boolean(comboInput) || triggerEl.getAttribute?.("role") === "combobox";

    dispatchClickSequence(triggerEl);
    await new Promise((r) => setTimeout(r, 420));
    if (contentState.actionsCancelled) return { success: false, selectedText: "", availableOptions: [] };

    let options = queryAllDeep(PORTAL_OPTION_SELECTORS).filter((o) => isVisible(o));
    let match = matchOptionBest(options, (o) => o.innerText || o.textContent || "", null, desiredValue) ||
      matchOptionFuzzyWords(options, (o) => o.innerText || o.textContent || "", desiredValue);

    // For searchable/virtualized comboboxes (e.g. Greenhouse Country, School, Discipline),
    // type into the combobox if not yet matched (even if initial options list is non-empty!)
    if (!match && isCombobox && comboInput) {
      const cleanFull = String(desiredValue || "").trim();
      const shortWords = cleanFull
        .replace(/[(),]/g, " ")
        .split(/\s+/)
        .filter((w) => w.length >= 3 && !/^(the|and|for|of|institute|technology|indian|ism)$/i.test(w));
      const searchQueries = [cleanFull];
      if (shortWords.length > 0 && shortWords[shortWords.length - 1].toLowerCase() !== cleanFull.toLowerCase()) {
        searchQueries.push(shortWords[shortWords.length - 1]);
      }
      if (shortWords.length > 1 && shortWords[0].toLowerCase() !== cleanFull.toLowerCase()) {
        searchQueries.push(shortWords[0]);
      }

      for (const q of searchQueries.slice(0, 2)) {
        setNativeValue(comboInput, q, { skipBlur: true });
        await new Promise((r) => setTimeout(r, 520));
        if (contentState.actionsCancelled) return { success: false, selectedText: "", availableOptions: [] };
        options = queryAllDeep(PORTAL_OPTION_SELECTORS).filter((o) => isVisible(o));
        match = matchOptionBest(options, (o) => o.innerText || o.textContent || "", null, desiredValue) ||
          matchOptionFuzzyWords(options, (o) => o.innerText || o.textContent || "", desiredValue);
        if (match) break;
      }
    }

    const availableOptions = options
      .map((o) => cleanText(o.innerText || o.textContent || ""))
      .filter((t) => t && !isPlaceholderOptionText(t))
      .slice(0, 30);

    if (match) {
      match.scrollIntoView?.({ block: "nearest" });
      dispatchClickSequence(match);
      await new Promise((r) => setTimeout(r, 150));
      const selText = cleanText(match.innerText || match.textContent || desiredValue);
      if (triggerEl.dataset) {
        triggerEl.dataset.autopilotAgentVal = selText;
        delete triggerEl.dataset.autopilotUserEdited;
      }
      return { success: true, selectedText: selText, availableOptions };
    }

    // Keyboard ArrowDown + Enter fallback if searchable combobox has active highlighted suggestion
    if (options.length > 0 && isCombobox) {
      const keyTarget = comboInput || triggerEl;
      pressKeyOnElement(keyTarget, "ArrowDown");
      await new Promise((r) => setTimeout(r, 120));
      const activeOpt = options.find((o) => o.getAttribute?.("aria-selected") === "true" || /focused|active|highlighted/i.test(o.className || ""));
      const activeTxt = activeOpt ? cleanText(activeOpt.innerText || activeOpt.textContent || "") : "";
      if (activeTxt && activeTxt.toLowerCase().includes(valLow.slice(0, Math.min(4, valLow.length)))) {
        pressKeyOnElement(keyTarget, "Enter");
        await new Promise((r) => setTimeout(r, 150));
        if (triggerEl.dataset) {
          triggerEl.dataset.autopilotAgentVal = activeTxt;
          delete triggerEl.dataset.autopilotUserEdited;
        }
        return { success: true, selectedText: activeTxt, availableOptions };
      }
    }

    return { success: false, selectedText: "", availableOptions };
  }

  async function selectDropdownOption(triggerEl, desiredValue) {
    const res = await selectDropdownOptionDetailed(triggerEl, desiredValue);
    return Boolean(res.success);
  }

  function readElementVerificationState(el, expectedValue = "") {
    if (!el) return { verified: false, actualValue: "", validationError: "" };
    const tag = (el.tagName || "").toLowerCase();
    const type = (el.type || "").toLowerCase();
    const role = el.getAttribute?.("role") || "";
    let actualValue = "";
    if (type === "checkbox" || type === "radio" || role === "checkbox" || role === "radio" || role === "switch") {
      actualValue = Boolean(el.checked || el.getAttribute?.("aria-checked") === "true") ? "checked" : "unchecked";
    } else if (tag === "select") {
      const selOpt = el.options?.[el.selectedIndex];
      actualValue = selOpt ? cleanText(selOpt.text ?? selOpt.textContent ?? "") : "";
    } else if (el.isContentEditable) {
      actualValue = cleanText(el.innerText || el.textContent || "");
    } else {
      actualValue = cleanText(el.value ?? el.innerText ?? "");
    }

    const hint = getFieldHint(el, getLabelText(el));
    const isInvalid = el.getAttribute?.("aria-invalid") === "true";
    const validationError = isInvalid ? (hint || "Field marked invalid") : "";

    if (!expectedValue) {
      return { verified: true, actualValue, validationError };
    }
    const expLow = cleanText(expectedValue).toLowerCase();
    const actLow = actualValue.toLowerCase();
    const verified = actLow === expLow || actLow.includes(expLow) || (expLow.length >= 4 && expLow.includes(actLow) && actLow.length >= 2);
    return { verified: Boolean(verified && !validationError), actualValue, validationError };
  }

  function isCoverLetterFileInput(el) {
    if (!el) return false;
    const meta = `${el.name || ""} ${el.id || ""} ${getLabelText(el)}`.toLowerCase();
    return /cover[-_\s]?letter/i.test(meta) && !/resume|\bcv\b/i.test(meta);
  }

  function isNonResumeFileInput(el) {
    if (!el) return true;
    if (isCoverLetterFileInput(el)) return true;
    const accept = String(el.getAttribute?.("accept") || "").toLowerCase();
    const meta = `${el.name || ""} ${el.id || ""} ${getLabelText(el)}`.toLowerCase();
    if (accept && /\bimage\//.test(accept) && !/pdf|doc|msword|officedocument/.test(accept)) return true;
    if (/\b(photo|avatar|headshot|profile\s*pic|picture|transcript|portfolio|writing\s*sample)\b/i.test(meta) && !/resume|\bcv\b|curriculum/i.test(meta)) {
      return true;
    }
    return false;
  }

  function findBestResumeFileInput(anchorEl) {
    if (anchorEl && (anchorEl.type || "").toLowerCase() === "file") {
      return isNonResumeFileInput(anchorEl) ? null : anchorEl;
    }
    const container = anchorEl?.closest?.("div, section, form");
    if (container && typeof container.querySelectorAll === "function") {
      const containerFiles = Array.from(container.querySelectorAll('input[type="file"]')).filter((f) => !isNonResumeFileInput(f));
      const explicitContainer = containerFiles.find((f) => /(resume|\bcv\b|curriculum)/i.test(`${f.name || ""} ${f.id || ""} ${getLabelText(f)}`));
      if (explicitContainer) return explicitContainer;
      if (containerFiles.length === 1) return containerFiles[0];
    } else if (container && typeof container.querySelector === "function") {
      const containerFile = container.querySelector('input[type="file"]');
      if (containerFile && !isNonResumeFileInput(containerFile)) return containerFile;
    }
    const allFiles = queryAllDeep('input[type="file"]').filter((f) => !isNonResumeFileInput(f));
    const explicitResume = allFiles.find((f) => /(resume|\bcv\b|curriculum)/i.test(`${f.name || ""} ${f.id || ""} ${getLabelText(f)}`));
    return explicitResume || allFiles[0] || null;
  }

  async function uploadResumeToFileInput(fileInput, resumePayload) {
    if (!fileInput || !resumePayload?.base64) return { success: false, error: "Missing file input or resume data" };
    if (isCoverLetterFileInput(fileInput)) return { success: false, error: "Refused to upload resume into cover letter input" };
    try {
      const binary = atob(resumePayload.base64);
      if (!binary || binary.length === 0) return { success: false, error: "Empty PDF bytes" };
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const doc = getElementDoc(fileInput);
      const win = doc.defaultView || (typeof window !== "undefined" ? window : globalThis);
      const FileCtor = win.File || File;
      const DataTransferCtor = win.DataTransfer || DataTransfer;
      const EventCtor = win.Event || Event;
      const file = new FileCtor([bytes], resumePayload.filename || "Manthanraj_Patil_Resume.pdf", {
        type: resumePayload.mimeType || "application/pdf"
      });
      const dt = new DataTransferCtor();
      dt.items.add(file);
      fileInput.files = dt.files;
      fileInput.dispatchEvent(new EventCtor("input", { bubbles: true }));
      fileInput.dispatchEvent(new EventCtor("change", { bubbles: true }));
      await new Promise((r) => setTimeout(r, 250));
      acceptOverwriteConfirmModal();
      return { success: Boolean(fileInput.files && fileInput.files.length > 0), filename: file.name };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  // Execute Agent actions reliably with verification & recovery
  async function performAction(action) {
    if (contentState.actionsCancelled) {
      return { success: false, error: "Action cancelled by user" };
    }
    contentState.isAgentExecuting = true;
    try {
      showStatusBanner(`${(action.type || "ACTION").toUpperCase()}: "${action.question || action.text || action.value || ""}"`);

      if (action.type === "scroll") {
        const scroller = action.ref ? resolveTargetElement(action) : null;
        if (action.direction === "top" || action.direction === "bottom") {
          const targetTop = action.direction === "top" ? 0 : (document.documentElement?.scrollHeight || document.body?.scrollHeight || 999999);
          if (scroller && scroller.scrollTo) scroller.scrollTo({ top: action.direction === "top" ? 0 : scroller.scrollHeight, behavior: "smooth" });
          if (typeof window !== "undefined" && window.scrollTo) window.scrollTo({ top: targetTop, behavior: "smooth" });
        } else {
          const amount = action.direction === "up" ? -550 : 550;
          if (scroller && scroller.scrollBy) scroller.scrollBy({ top: amount, behavior: "smooth" });
          if (typeof window !== "undefined" && window.scrollBy) window.scrollBy({ top: amount, behavior: "smooth" });
        }
        await new Promise((r) => setTimeout(r, 500));
        return { success: !contentState.actionsCancelled };
      }

      if (action.type === "wait") {
        await new Promise((r) => setTimeout(r, action.duration || 1200));
        return { success: !contentState.actionsCancelled };
      }

      if (action.type === "dismiss_modals") {
        const closed = typeof dismissForeignModals === "function" ? dismissForeignModals() : false;
        return { success: closed };
      }

      let el = resolveTargetElement(action);
      if (action.type === "press_key") {
        const keyTarget = el || (typeof document !== "undefined" ? document.activeElement : null);
        const ok = pressKeyOnElement(keyTarget, action.key || action.value || "Enter");
        await new Promise((r) => setTimeout(r, 200));
        return { success: ok };
      }

      if (!el && action.type === "upload_resume") {
        el = findBestResumeFileInput(null);
      }

      if (!el) {
        return { success: false, error: `Could not locate element: ${action.question || action.text || action.selector || action.ref}` };
      }

      if (action.type === "upload_resume") {
        const fileEl = findBestResumeFileInput(el);
        if (!fileEl) return { success: false, error: "No resume <input type='file'> found" };
        if (typeof highlightElement === "function" && fileEl.parentElement) {
          try { highlightElement(fileEl.parentElement || fileEl); } catch (e) {}
        }
        return await uploadResumeToFileInput(fileEl, action.resume);
      }

      el.scrollIntoView?.({ behavior: "smooth", block: "center" });
      await new Promise((r) => setTimeout(r, 150));
      if (contentState.actionsCancelled) return { success: false, error: "Action cancelled by user" };
      try { highlightElement(el); } catch (e) {}

      const beforeUrl = typeof window !== "undefined" && window.location ? window.location.href : "";

      if (action.type === "hover") {
        const doc = getElementDoc(el);
        const win = doc.defaultView || (typeof window !== "undefined" ? window : globalThis);
        try {
          if (typeof PointerEvent === "function") el.dispatchEvent(new PointerEvent("pointerover", { bubbles: true, cancelable: true, view: win }));
          if (typeof MouseEvent === "function") {
            el.dispatchEvent(new MouseEvent("mouseover", { bubbles: true, cancelable: true, view: win }));
            el.dispatchEvent(new MouseEvent("mouseenter", { bubbles: false, cancelable: true, view: win }));
          }
        } catch (e) {}
        await new Promise((r) => setTimeout(r, 250));
        return { success: true };
      }

      if (action.type === "check") {
        const desired = action.checked !== undefined ? Boolean(action.checked) : true;
        const currentlyChecked = Boolean(el.checked || el.getAttribute?.("aria-checked") === "true");
        if (currentlyChecked !== desired) {
          if (!isBoxVisible(el, getElementDoc(el))) {
            const lbl = el.closest?.("label") || (el.id ? getElementDoc(el).querySelector?.(`label[for="${CSS.escape(el.id)}"]`) : null);
            dispatchClickSequence(lbl || el);
          } else {
            dispatchClickSequence(el);
          }
          await new Promise((r) => setTimeout(r, 200));
        }
        return { success: true, checked: Boolean(el.checked || el.getAttribute?.("aria-checked") === "true") };
      }

      if (action.type === "click") {
        const type = (el.type || "").toLowerCase();
        const wasChecked = Boolean(el.checked || el.getAttribute?.("aria-checked") === "true");

        if ((type === "checkbox" || type === "radio") && !isBoxVisible(el, getElementDoc(el))) {
          const lbl = el.closest?.("label") || (el.id ? getElementDoc(el).querySelector?.(`label[for="${CSS.escape(el.id)}"]`) : null);
          if (lbl) {
            dispatchClickSequence(lbl);
            await new Promise((r) => setTimeout(r, 200));
            return { success: true, beforeUrl, afterUrl: typeof window !== "undefined" && window.location ? window.location.href : "" };
          }
        }

        dispatchClickSequence(el);
        await new Promise((r) => setTimeout(r, 250));

        if (type === "checkbox" || type === "radio") {
          const nowChecked = Boolean(el.checked || el.getAttribute?.("aria-checked") === "true");
          if (nowChecked === wasChecked) {
            const lbl = el.closest?.("label") || (el.id ? getElementDoc(el).querySelector?.(`label[for="${CSS.escape(el.id)}"]`) : null);
            if (lbl) dispatchClickSequence(lbl);
          }
        }

        const afterUrl = typeof window !== "undefined" && window.location ? window.location.href : "";
        return {
          success: true,
          beforeUrl,
          afterUrl,
          navigated: afterUrl !== beforeUrl
        };
      }

      if (action.type === "submit") {
        const submitEl = (el.tagName || "").toLowerCase() === "form"
          ? el.querySelector?.('button[type="submit"], input[type="submit"]')
          : el;
        if (!submitEl) {
          return { success: false, error: "Could not locate submit button" };
        }
        if (submitEl.disabled || submitEl.getAttribute?.("aria-disabled") === "true") {
          return { success: false, error: "Submit button is disabled (missing or invalid required fields)" };
        }
        dispatchClickSequence(submitEl);
        await new Promise((r) => setTimeout(r, 300));
        const afterUrl = typeof window !== "undefined" && window.location ? window.location.href : "";
        return {
          success: true,
          beforeUrl,
          afterUrl,
          navigated: afterUrl !== beforeUrl
        };
      }

      if (action.type === "type") {
        const val = String(action.value ?? "");
        const elTag = (el.tagName || "").toLowerCase();
        const elType = (el.type || "").toLowerCase();
        if (elType === "file") {
          return { success: false, error: "Cannot type into a file input (use upload_resume or 'Enter manually')" };
        }
        if (elTag === "select") {
          const selRes = await selectDropdownOptionDetailed(el, val);
          return selRes.success
            ? { success: true, verified: true, actualValue: selRes.selectedText }
            : { success: false, error: `Could not select "${val}"`, availableOptions: selRes.availableOptions };
        }
        const isCombo = el.getAttribute?.("role") === "combobox" || el.getAttribute?.("aria-autocomplete") === "list";
        if (elTag !== "input" && elTag !== "textarea" && !el.isContentEditable) {
          const innerInput = el.querySelector?.('input:not([type="hidden"]):not([type="file"]), textarea');
          if (!innerInput) {
            if (isCombo || el.getAttribute?.("aria-haspopup") === "listbox" || elTag === "button") {
              const selRes = await selectDropdownOptionDetailed(el, val);
              return selRes.success
                ? { success: true, verified: true, actualValue: selRes.selectedText }
                : { success: false, error: `Could not select "${val}"`, availableOptions: selRes.availableOptions };
            }
            return { success: false, error: `Element <${elTag}> is not a text input` };
          }
          el = innerInput;
        }
        setNativeValue(el, val, {
          skipBlur: (isCombo && action.selectOption !== false) || Boolean(action.pressEnter),
          append: Boolean(action.append)
        });

        let selectedOptionText = "";
        if (isCombo && action.selectOption !== false) {
          await new Promise((r) => setTimeout(r, 480));
          if (contentState.actionsCancelled) return { success: false, error: "Action cancelled by user" };
          const opts = queryAllDeep(PORTAL_OPTION_SELECTORS).filter((o) => isVisible(o));
          const match = matchOptionBest(opts, (o) => o.innerText || o.textContent || "", null, val);
          if (match) {
            selectedOptionText = cleanText(match.innerText || match.textContent || "");
            dispatchClickSequence(match);
            await new Promise((r) => setTimeout(r, 120));
          }
        }

        if (action.pressEnter) {
          await new Promise((r) => setTimeout(r, 150));
          pressKeyOnElement(el, "Enter");
        }

        await new Promise((r) => setTimeout(r, 100));
        let check = readElementVerificationState(el, action.append ? "" : (selectedOptionText || val));
        // Retry once if framework swallowed the typed value (only when not pressing Enter to submit/clear)
        if (!check.verified && !action.pressEnter && !isCombo && !action.append && val) {
          setNativeValue(el, val, { skipBlur: true });
          await new Promise((r) => setTimeout(r, 100));
          check = readElementVerificationState(el, val);
        }
        return {
          success: true,
          verified: check.verified,
          actualValue: check.actualValue,
          expectedValue: selectedOptionText || val,
          ...(check.validationError ? { validationError: check.validationError } : {})
        };
      }

      if (action.type === "select") {
        const selRes = await selectDropdownOptionDetailed(el, action.value || "");
        if (!selRes.success) {
          return {
            success: false,
            error: `Could not select "${action.value}"`,
            availableOptions: selRes.availableOptions
          };
        }
        await new Promise((r) => setTimeout(r, 120));
        const check = readElementVerificationState(el, selRes.selectedText || action.value || "");
        return {
          success: true,
          verified: check.verified || Boolean(selRes.selectedText),
          actualValue: selRes.selectedText || check.actualValue,
          expectedValue: action.value || "",
          ...(check.validationError ? { validationError: check.validationError } : {})
        };
      }

      return { success: false, error: `Unknown action: ${action.type}` };
    } finally {
      contentState.isAgentExecuting = false;
    }
  }

  const __TEST_API__ = { extractPageState, extractReadablePageContent, extractReviewSummary, performAction, collectCrossOriginIframes, setNativeValue, pressKeyOnElement, matchOptionBest, readElementVerificationState };
  if (typeof window !== "undefined") {
    window.__TEST_API__ = __TEST_API__;
    window.__AUTOPILOT_CONTENT__ = {
      state: contentState,
      extractPageState,
      extractReadablePageContent,
      extractReviewSummary,
      performAction,
      collectCrossOriginIframes,
      setNativeValue,
      pressKeyOnElement,
      matchOptionBest,
      readElementVerificationState
    };
  }

  // Runtime message handler
  chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.topFrameOnly && typeof window !== "undefined" && window.top && window !== window.top) {
      return false;
    }

    if (request.type === "CANCEL_PAGE_ACTIONS") {
      contentState.actionsCancelled = true;
      sendResponse({ cancelled: true });
      return false;
    }

    if (request.type === "CHECK_CONFIRMATION_NOW") {
      try {
        const sig = detectPageSignals(0, 0);
        const isAtsHost = ATS_CONFIRM_HOST_RX.test(window.location?.hostname || "");
        const details = extractJobDetailsFromPage();
        sendResponse({
          isConfirmation: sig.pageType === "confirmation" && sig.confirmationSignals.length > 0,
          signals: sig.confirmationSignals || [],
          isAtsHost,
          hasJobOrFormContext: hasManualJobOrFormContext(sig),
          url: window.location?.href || "",
          details
        });
      } catch (err) {
        sendResponse({ isConfirmation: false, signals: [], error: err.message });
      }
      return false;
    }

    if (request.type === "GET_PAGE_STATE") {
      if (request.resetCancel) contentState.actionsCancelled = false;
      try {
        sendResponse(extractPageState());
      } catch (err) {
        sendResponse({ url: window.location?.href || "", title: document.title || "", elements: [], alerts: [err.message], confirmationSignals: [] });
      }
      return false;
    }

    if (request.type === "GET_PAGE_CONTENT") {
      if (request.resetCancel) contentState.actionsCancelled = false;
      try {
        sendResponse(extractReadablePageContent({ maxChars: request.maxChars || 14000 }));
      } catch (err) {
        sendResponse({ url: window.location?.href || "", title: document.title || "", mainText: "", selectedText: "", headings: [], tables: [], links: [], visibleResults: [], error: err.message });
      }
      return false;
    }

    if (request.type === "REVIEW_PAGE_STATE") {
      try {
        sendResponse(extractReviewSummary());
      } catch (err) {
        sendResponse({ url: window.location?.href || "", title: document.title || "", filledFields: [], missingRequired: [], invalidFields: [], alerts: [err.message] });
      }
      return false;
    }

    if (request.type === "EXTRACT_PAGE_ANSWERS") {
      try {
        sendResponse({ answers: extractFilledFormAnswers() });
      } catch (err) {
        sendResponse({ answers: [] });
      }
      return false;
    }

    if (request.type === "GET_JOB_DETAILS") {
      try {
        sendResponse(extractJobDetailsFromPage());
      } catch (err) {
        sendResponse({ title: document.title || "", company: "", description: "" });
      }
      return false;
    }

    if (request.type === "PERFORM_ACTION") {
      performAction(request.action)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ success: false, error: err.message }));
      return true;
    }

    if (request.type === "PERFORM_ACTIONS_BATCH") {
      (async () => {
        const results = [];
        for (const act of (request.actions || [])) {
          if (contentState.actionsCancelled) {
            results.push({ success: false, error: "Action cancelled by user" });
            break;
          }
          const r = await performAction(act);
          results.push(r);
          await new Promise((res) => setTimeout(res, 180));
        }
        sendResponse({ results });
      })().catch((err) => sendResponse({ results: [], error: err.message }));
      return true;
    }

    if (request.type === "PASTE_COVER_LETTER") {
      const candidates = Array.from(document.querySelectorAll('textarea, [contenteditable="true"]'));
      let target = candidates.find((el) => {
        const text = (getLabelText(el) + " " + (el.placeholder || "") + " " + (el.name || "") + " " + (el.id || "")).toLowerCase();
        return text.includes("cover") || text.includes("letter") || text.includes("statement") || text.includes("note") || text.includes("message");
      });

      if (!target && candidates.length === 1) {
        target = candidates[0]; // Only one textarea on page
      }

      if (target) {
        target.scrollIntoView({ behavior: "smooth", block: "center" });
        highlightElement(target);
        target.focus();

        if (target.isContentEditable) {
          target.innerText = request.text;
        } else {
          const proto = window.HTMLTextAreaElement.prototype;
          const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
          if (descriptor && descriptor.set) {
            descriptor.set.call(target, request.text);
          } else {
            target.value = request.text;
          }
        }

        target.dispatchEvent(new Event("input", { bubbles: true }));
        target.dispatchEvent(new Event("change", { bubbles: true }));
        sendResponse({ success: true });
      } else {
        sendResponse({ success: false, error: "No cover letter field found" });
      }
      return true;
    }
  });

  // -------------------------------------------------------------
  // 📝 PASSIVE CONFIRMATION WATCHER (catches manual Submit on ATS + company career pages + iframes)
  // -------------------------------------------------------------
  const ATS_CONFIRM_HOST_RX = /(greenhouse\.io|lever\.co|ashbyhq\.com|myworkdayjobs\.com|smartrecruiters\.com|workable\.com|breezy\.hr|oraclecloud\.com|keka\.com|zohorecruit\.|icims\.com|taleo\.net|successfactors\.|jobvite\.com|darwinbox\.|freshteam\.com|bamboohr\.com|recruitee\.com|pinpointhq\.com|rippling\.com|dayforcehcm\.com|gem\.com|wellfound\.com|instahyre\.com|linkedin\.com|naukri\.com|indeed\.com|foundit\.|hirist\.|cutshort\.io|internshala\.com|dover\.com|teamtailor\.com|applytojob\.com)/i;
  let lastReportedConfirmKey = "";
  let confirmCheckTimer = null;
  let hasUserFormActivity = false;
  let lastTrackedContextKey = "";
  let confirmObserverStarted = false;

  function hasManualJobOrFormContext(sig = null) {
    if (hasUserFormActivity) return true;
    const urlStr = `${window.location?.href || ""} ${document.title || ""}`.toLowerCase();
    if (/\b(job|jobs|career|careers|apply|application|position|role|hiring|candidate|recruit|vacancy|opening)\b/i.test(urlStr)) {
      return true;
    }
    const text = (sig?.visibleSummary || document.body?.innerText || "").slice(0, 1200).toLowerCase();
    return /\b(application|applied|apply|job|role|position|candidate|recruiter)\b/i.test(text);
  }

  function reportManualJobContext() {
    if (!isContextValid()) return;
    try {
      const sig = detectPageSignals(0, 0);
      if (sig.pageType === "confirmation") return;
      const hasFormInputs = document.querySelectorAll && document.querySelectorAll('input[type="email"], input[type="file"], textarea, form').length > 0;
      const isAtsHost = ATS_CONFIRM_HOST_RX.test(window.location?.hostname || "");
      if (!isAtsHost && !hasFormInputs && !hasUserFormActivity) return;
      const details = extractJobDetailsFromPage();
      const key = `${window.location?.href || ""}|${details.company}|${details.title}`;
      if (key === lastTrackedContextKey) return;
      lastTrackedContextKey = key;
      safeSendMessage({
        type: "TRACK_MANUAL_JOB_CONTEXT",
        payload: {
          url: window.location?.href || "",
          isTopFrame: !window.top || window === window.top,
          details
        }
      });
    } catch (e) {}
  }

  function startConfirmationObserver() {
    if (confirmObserverStarted || !document.body || typeof MutationObserver !== "function") return;
    confirmObserverStarted = true;
    try {
      const obs = new MutationObserver(() => schedulePassiveConfirmationCheck(900));
      obs.observe(document.body, { childList: true, subtree: true });
    } catch (e) {}
  }

  function checkAndReportPassiveConfirmation() {
    if (!isContextValid()) return;
    try {
      const urlKey = (window.location?.href || "").split("#")[0];
      const sig = detectPageSignals(0, 0);
      if (sig.pageType === "confirmation" && sig.confirmationSignals.length > 0) {
        const confKey = `${urlKey}|${sig.confirmationSignals[0]}`;
        if (confKey === lastReportedConfirmKey) return;
        const isAtsHost = ATS_CONFIRM_HOST_RX.test(window.location?.hostname || "");
        const details = extractJobDetailsFromPage();
        lastReportedConfirmKey = confKey;
        safeSendMessage({
          type: "PASSIVE_SUBMISSION_CONFIRMED",
          payload: {
            url: window.location?.href || "",
            isTopFrame: !window.top || window === window.top,
            isAtsHost,
            hasJobOrFormContext: hasManualJobOrFormContext(sig),
            signals: sig.confirmationSignals,
            details
          }
        });
      }
    } catch (e) {}
  }

  function schedulePassiveConfirmationCheck(delayMs = 800) {
    if (!isContextValid() || typeof setTimeout !== "function") return;
    if (typeof clearTimeout === "function") clearTimeout(confirmCheckTimer);
    confirmCheckTimer = setTimeout(checkAndReportPassiveConfirmation, delayMs);
  }

  schedulePassiveConfirmationCheck(900);
  if (typeof window !== "undefined" && window.location && ATS_CONFIRM_HOST_RX.test(window.location.hostname)) {
    startConfirmationObserver();
    if (typeof setTimeout === "function") setTimeout(reportManualJobContext, 1000);
  }
  if (document && document.addEventListener) {
    document.addEventListener("change", (e) => {
      if (e && e.isTrusted === true) {
        hasUserFormActivity = true;
        startConfirmationObserver();
        reportManualJobContext();
      }
    }, true);
    document.addEventListener("click", (e) => {
      const btn = e.target?.closest?.('button, input[type="submit"], [role="button"]');
      if (!btn) return;
      const lbl = (btn.innerText || btn.value || btn.getAttribute?.("aria-label") || "").trim();
      if (/submit|apply|send|finish|complete/i.test(lbl)) {
        hasUserFormActivity = true;
        startConfirmationObserver();
        reportManualJobContext();
        schedulePassiveConfirmationCheck(1200);
        if (typeof setTimeout === "function") {
          setTimeout(checkAndReportPassiveConfirmation, 3000);
          setTimeout(checkAndReportPassiveConfirmation, 6000);
        }
      }
    }, true);
  }
})();
