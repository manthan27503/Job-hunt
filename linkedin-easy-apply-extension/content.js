// content.js - Dedicated LinkedIn Classic + SDUI + Shadow DOM Easy Apply & Harvester Engine

(function () {
  if (window.__LINKEDIN_AGENT_INJECTED && window.__LINKEDIN_CONTEXT_ACTIVE && window.__LINKEDIN_CONTEXT_ACTIVE()) {
    return;
  }
  window.__LINKEDIN_AGENT_INJECTED = true;
  window.__LINKEDIN_CONTEXT_ACTIVE = function () {
    try {
      return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id);
    } catch (e) {
      return false;
    }
  };

  let currentRunId = 0;
  let activeRunId = 0;
  const sleepWaiters = new Set();

  function isCancelled(runId) {
    return runId !== null && runId !== undefined && runId !== currentRunId;
  }

  function cancelActiveRuns() {
    currentRunId++;
    activeRunId = 0;
    for (const wake of Array.from(sleepWaiters)) {
      try { wake(); } catch (e) {}
    }
    sleepWaiters.clear();
  }

  function cancellableSleep(ms, runId = null) {
    if (isCancelled(runId)) return Promise.resolve(false);
    return new Promise((resolve) => {
      let done = false;
      const wake = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        sleepWaiters.delete(wake);
        resolve(!isCancelled(runId));
      };
      const timer = setTimeout(wake, Math.max(0, ms || 0));
      sleepWaiters.add(wake);
    });
  }

  function safeSendMessage(payload, cb) {
    if (!window.__LINKEDIN_CONTEXT_ACTIVE()) return;
    try {
      chrome.runtime.sendMessage(payload, (res) => {
        try {
          if (chrome.runtime && chrome.runtime.lastError) {
            if (cb) cb(null);
            return;
          }
          if (cb) cb(res || null);
        } catch (e) {}
      });
    } catch (e) {}
  }

  function sendMessageAsync(payload) {
    return new Promise((resolve) => {
      if (!window.__LINKEDIN_CONTEXT_ACTIVE()) return resolve(null);
      try {
        chrome.runtime.sendMessage(payload, (res) => {
          try {
            if (chrome.runtime && chrome.runtime.lastError) return resolve(null);
            resolve(res || null);
          } catch (e) {
            resolve(null);
          }
        });
      } catch (e) {
        resolve(null);
      }
    });
  }

  function getElementDoc(el) {
    return (el && el.ownerDocument) || document;
  }

  // Traverse Light DOM, Open Shadow DOM (#interop-outlet), and Same-Origin Iframes
  function queryAllDeep(selector, root = document, visitedDocs = new Set()) {
    const results = [];
    if (!root) return results;
    if (root.nodeType === Node.DOCUMENT_NODE) {
      if (visitedDocs.has(root)) return results;
      visitedDocs.add(root);
    }
    try {
      root.querySelectorAll(selector).forEach((el) => results.push(el));
    } catch (e) {}

    let nodes = [];
    try {
      nodes = root.querySelectorAll("*");
    } catch (e) {}

    for (const node of nodes) {
      if (node.shadowRoot) {
        results.push(...queryAllDeep(selector, node.shadowRoot, visitedDocs));
      }
      if (node.tagName === "IFRAME") {
        try {
          const childDoc = node.contentDocument || (node.contentWindow && node.contentWindow.document);
          if (childDoc && !visitedDocs.has(childDoc)) {
            results.push(...queryAllDeep(selector, childDoc, visitedDocs));
          }
        } catch (e) {}
      }
    }
    return results;
  }

  function isInShadowDom(el) {
    return Boolean(el && el.getRootNode && el.getRootNode() instanceof ShadowRoot);
  }

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return false;
    const view = getElementDoc(el).defaultView || window;
    const style = view.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") return false;
    return true;
  }

  function highlightElement(el) {
    if (!el || !el.getBoundingClientRect) return;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) return;
    const box = document.createElement("div");
    box.style.cssText = `
      position: fixed; top: ${rect.top}px; left: ${rect.left}px;
      width: ${rect.width}px; height: ${rect.height}px;
      border: 2px solid #0a66c2; background: rgba(56, 189, 248, 0.22);
      border-radius: 6px; z-index: 2147483646; pointer-events: none;
      transition: opacity 0.4s ease;
    `;
    document.body.appendChild(box);
    setTimeout(() => {
      box.style.opacity = "0";
      setTimeout(() => box.remove(), 400);
    }, 900);
  }

  function dispatchClickSequence(el) {
    if (!el) return;
    const view = getElementDoc(el).defaultView || window;
    try { el.focus({ preventScroll: true }); } catch (e) {}
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, view }));
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view }));
    el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, view }));
    el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, view }));
    el.click();
  }

  // Click only if the run hasn't been stopped. Prevents a pending click
  // (including Submit) from firing after the user hits Stop.
  function safeDispatchClick(el, runId) {
    if (isCancelled(runId)) return false;
    if (!el) return false;
    dispatchClickSequence(el);
    return !isCancelled(runId);
  }

  function setNativeValue(el, val) {
    if (!el) return;
    const doc = getElementDoc(el);
    const win = doc.defaultView || window;
    el.focus?.();
    if (el.isContentEditable) {
      el.innerText = val;
    } else {
      const proto = el.tagName.toLowerCase() === "textarea" ? win.HTMLTextAreaElement.prototype : win.HTMLInputElement.prototype;
      const descriptor = Object.getOwnPropertyDescriptor(proto, "value");
      if (descriptor && descriptor.set) {
        descriptor.set.call(el, val);
      } else {
        el.value = val;
      }
    }
    el.dispatchEvent(new Event("input", { bubbles: true, cancelable: true }));
    el.dispatchEvent(new Event("change", { bubbles: true, cancelable: true }));
    el.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true, cancelable: true, key: "a" }));
    el.dispatchEvent(new Event("blur", { bubbles: true, cancelable: true }));
  }

  function getLabelText(el) {
    if (!el) return "";
    const doc = getElementDoc(el);
    const root = el.getRootNode();
    if (el.id) {
      try {
        const q = `label[for="${CSS.escape(el.id)}"]`;
        const lbl = (root && root.querySelector ? root.querySelector(q) : null) || doc.querySelector(q);
        if (lbl && lbl.innerText) return lbl.innerText.trim();
      } catch (e) {}
    }
    const labelledBy = el.getAttribute("aria-labelledby");
    if (labelledBy) {
      const text = labelledBy.split(/\s+/).map((id) => doc.getElementById(id)?.innerText?.trim()).filter(Boolean).join(" ");
      if (text) return text;
    }
    const parentLabel = el.closest("label");
    if (parentLabel && parentLabel.innerText) return parentLabel.innerText.trim();
    const fieldset = el.closest("fieldset");
    if (fieldset) {
      const legend = fieldset.querySelector("legend");
      if (legend && legend.innerText) return legend.innerText.trim();
    }
    const container = el.closest('.fb-dash-form-element, .fb-form-element, .artdeco-form-item, [data-test-form-element]');
    if (container) {
      const lblEl = container.querySelector("label, .fb-dash-form-element__label, span[data-test-form-element-label], .artdeco-text-input--label");
      if (lblEl && lblEl !== el && lblEl.innerText) return lblEl.innerText.trim();
    }
    if (el.getAttribute("aria-label")) return el.getAttribute("aria-label").trim();
    if (el.placeholder) return el.placeholder.trim();
    return (el.name || el.id || "").trim();
  }

  function getFieldErrorText(el) {
    if (!el) return "";
    const doc = getElementDoc(el);
    const errId = el.getAttribute("aria-errormessage");
    if (errId) {
      const target = doc.getElementById(errId);
      if (target && (target.innerText || "").trim()) return target.innerText.trim();
    }
    const container = el.closest('.fb-dash-form-element, .fb-form-element, .artdeco-form-item, fieldset, [data-test-form-element]') || el.parentElement?.parentElement;
    if (!container) return "";
    const errEl = container.querySelector('.artdeco-inline-feedback--error, [role="alert"], [class*="error-message"]');
    return errEl ? (errEl.innerText || "").trim() : "";
  }

  // -------------------------------------------------------------------------
  // Layout & Search Card Detection (Classic + 2026 Obfuscated SDUI + Shadow DOM)
  // -------------------------------------------------------------------------
  function isLinkedInTwoPaneSearch() {
    if (window.location.pathname.includes("/jobs/view/")) return false;
    return window.innerWidth >= 700;
  }

  function isSafeJobAnchor(a) {
    if (!a || a.tagName !== "A") return false;
    const href = (a.getAttribute("href") || "").toLowerCase();
    if (!href) return false;
    if (/\/(company|in|school|feed|help|learning|premium)\/|^(mailto|tel):/i.test(href)) return false;
    return true;
  }

  function isNonJobElement(el) {
    if (!el) return true;
    if (el.closest('header, nav, [role="navigation"], [role="dialog"]')) return true;
    if (el.matches("a") && !isSafeJobAnchor(el)) return true;
    const txt = (el.innerText || "").toLowerCase();
    const cl = (typeof el.className === "string" ? el.className : "").toLowerCase();
    const badPatterns = [
      "why are these results",
      "results not helpful",
      "0 notifications",
      "send feedback",
      "give feedback",
      "report a bug",
      "request a feature",
      "share a thought",
      "try premium",
      "how promoted jobs are ranked",
      "promoted jobs are ranked",
      "learning courses",
      "hire on linkedin",
      "post a free job",
      "manage job alerts",
      "set alert",
      "all filters",
      "reset filters",
      "skip to main"
    ];
    for (const p of badPatterns) {
      if (txt.includes(p) || cl.includes(p)) return true;
    }
    if (/^\s*\d+\s+notifications?\s*$/im.test(txt)) return true;
    return false;
  }

  function dismissForeignModals() {
    let dismissed = false;
    for (const dialog of queryAllDeep('div[role="dialog"], section[role="dialog"], dialog, .artdeco-modal')) {
      if (!isVisible(dialog)) continue;
      if (dialog.classList.contains("jobs-easy-apply-modal") ||
          dialog.querySelector(".jobs-easy-apply-content, [data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-submit-button]")) {
        continue;
      }
      const txt = (dialog.innerText || "").toLowerCase();
      if (/(send feedback|report a bug|request a feature|give feedback|try premium|how promoted jobs are ranked|your application was sent|application submitted)/i.test(txt)) {
        const closeBtn = queryAllDeep('button[aria-label="Dismiss"], button[aria-label="Close"], button.artdeco-modal__dismiss, button[data-test-modal-close-btn], button.artdeco-button--circle, button', dialog)
          .find((b) => isVisible(b) && (b.matches('[aria-label="Dismiss"], [aria-label="Close"], .artdeco-modal__dismiss, [data-test-modal-close-btn]') || /^(done|dismiss|close)$/i.test((b.innerText || "").trim())));
        if (closeBtn) {
          closeBtn.click();
          dismissed = true;
        }
      }
    }
    return dismissed;
  }

  function findLeftListContainer() {
    const classic = document.querySelector(
      '.jobs-search-results-list, .scaffold-layout__list, ul.scaffold-layout__list-container, div.jobs-search-results__list, [data-results-list-top-scroll-sentinel]'
    );
    if (classic) {
      const scrollable = classic.closest('.jobs-search-results-list, .scaffold-layout__list');
      return scrollable || classic;
    }

    if (isLinkedInTwoPaneSearch()) {
      let best = null;
      let bestScore = 0;
      for (const el of document.querySelectorAll("div, ul, section, main")) {
        if (!isVisible(el) || el.closest("header, nav, [role='dialog']")) continue;
        const rect = el.getBoundingClientRect();
        if (rect.left > window.innerWidth * 0.36 || rect.width < 200 || rect.width > window.innerWidth * 0.62 || rect.height < 220) continue;
        const style = window.getComputedStyle(el);
        const isScrollable = /(auto|scroll|overlay)/i.test(style.overflowY || "") || el.scrollHeight > el.clientHeight + 60;
        const childCount = el.querySelectorAll("li, [role='button'], a").length;
        const score = (isScrollable ? 80 : 0) + Math.min(Math.floor(el.scrollHeight / 100), 60) + Math.min(childCount, 60);
        if (childCount >= 3 && score > bestScore) {
          bestScore = score;
          best = el;
        }
      }
      if (best) return best;
    }
    return null;
  }

  function getRightPaneRoot() {
    const selectors = [
      '.jobs-search__job-details',
      '.scaffold-layout__detail',
      '.job-details-jobs-unified-top-card',
      '.jobs-unified-top-card',
      '.jobs-details__main-content',
      '[data-view-name*="job-detail"]'
    ];
    for (const sel of selectors) {
      const el = queryAllDeep(sel)[0];
      if (el && isVisible(el)) return el;
    }
    if (isLinkedInTwoPaneSearch()) {
      for (const a of queryAllDeep('#job-details, h1, h2, h3, button, a')) {
        if (!isVisible(a) || a.closest("header, nav, [role='dialog']")) continue;
        const r = a.getBoundingClientRect();
        if (r.left < window.innerWidth * 0.36 || r.top < 65) continue;
        const t = (a.innerText || "").toLowerCase();
        if (a.id === "job-details" || /about the job|easy apply|apply|responsibilities|qualifications/.test(t)) {
          let cur = a.parentElement;
          while (cur && cur !== document.body) {
            const cr = cur.getBoundingClientRect();
            if (cr.left >= window.innerWidth * 0.30 && cr.width >= 300 && cr.width <= window.innerWidth * 0.72 && cr.height >= 240) {
              if (!cur.parentElement || cur.parentElement.getBoundingClientRect().width > window.innerWidth * 0.78) {
                return cur;
              }
            }
            cur = cur.parentElement;
          }
        }
      }
    }
    return null;
  }

  function isInRightDetailPane(el, twoPaneOverride = null) {
    if (!el) return false;
    if (el.closest('.jobs-search__job-details, .scaffold-layout__detail, .job-details-jobs-unified-top-card, .jobs-unified-top-card, .jobs-details__main-content, #job-details, [data-view-name*="job-detail"]')) {
      return true;
    }
    const twoPane = twoPaneOverride !== null ? twoPaneOverride : isLinkedInTwoPaneSearch();
    if (twoPane) {
      const rRoot = getRightPaneRoot();
      if (rRoot && (rRoot === el || rRoot.contains(el))) return true;
      const leftRoot = findLeftListContainer();
      if (leftRoot && leftRoot.contains(el)) return false;
      const rect = el.getBoundingClientRect();
      const boundary = leftRoot ? Math.max(240, leftRoot.getBoundingClientRect().right - 8) : window.innerWidth * 0.38;
      if (rect.width > 0 && rect.left >= boundary) return true;
    }
    return false;
  }

  function isSingleJobView() {
    if (window.location.pathname.includes("/jobs/view/")) return true;
    if (isLinkedInTwoPaneSearch()) return false;
    const hasDetails = Boolean(getRightPaneRoot() || queryAllDeep("#job-details, .jobs-description__content")[0]);
    const leftCards = findLinkedInJobCards();
    return hasDetails && leftCards.length === 0 && !findLeftListContainer();
  }

  function findSafeJobLinkInCard(card) {
    if (!card) return null;
    if (card.matches("a")) return isSafeJobAnchor(card) ? card : null;
    for (const a of card.querySelectorAll('a.job-card-list__title, a.job-card-container__link, a[href*="/jobs/view/"], a[href*="currentJobId="], .artdeco-entity-lockup__title a')) {
      if (isSafeJobAnchor(a)) return a;
    }
    for (const a of card.querySelectorAll("a")) {
      if (isSafeJobAnchor(a)) return a;
    }
    return null;
  }

  function getCardJobId(card) {
    if (!card) return "";
    const id = card.getAttribute("data-occludable-job-id") || card.getAttribute("data-job-id") || card.getAttribute("data-entity-urn");
    if (id) {
      const m = id.match(/(\d{6,})/);
      return m ? m[1] : id;
    }
    const link = findSafeJobLinkInCard(card);
    if (link) {
      const href = link.getAttribute("href") || "";
      const m = href.match(/\/jobs\/view\/(\d+)/) || href.match(/currentJobId=(\d+)/);
      if (m) return m[1];
    }
    const lines = (card.innerText || "").split(/\n+/).map((s) => s.trim()).filter(Boolean);
    return lines.length > 0 ? lines.slice(0, 3).join("|").slice(0, 110) : "";
  }

  function findLinkedInJobCards(returnBreakdown = false) {
    const listRoot = findLeftListContainer();
    const twoPane = isLinkedInTwoPaneSearch();

    const collectFromScope = (scope) => {
      const makeCollector = () => {
        const list = [];
        const seen = new Set();
        return {
          list,
          add(el) {
            if (!el || seen.has(el) || !isVisible(el) || isInRightDetailPane(el, twoPane) || isNonJobElement(el)) return;
            const txt = (el.innerText || "").trim();
            if (txt.length < 10) return;
            if (seen.has(el) || list.some((x) => x.contains(el) || el.contains(x))) return;
            seen.add(el);
            list.push(el);
          }
        };
      };

      const t1 = makeCollector();
      scope.querySelectorAll('[data-occludable-job-id], [data-job-id]').forEach((el) => t1.add(el));

      const t2 = makeCollector();
      scope.querySelectorAll(
        'li.jobs-search-results-list__list-item, li.scaffold-layout__list-item, div.job-card-container, a.job-card-list__title, a.job-card-container__link, a[href*="/jobs/view/"], a[href*="currentJobId="]'
      ).forEach((el) => {
        const href = el.getAttribute("href") || "";
        if (/\/(company|in|people|feed)\//i.test(href)) return;
        const container = el.closest('li.jobs-search-results-list__list-item, li.scaffold-layout__list-item, div.job-card-container, div.base-card, div[data-job-id], li[data-occludable-job-id], div.jobs-search-results__list-item') || el;
        t2.add(container);
      });

      const t3 = makeCollector();
      const parentBuckets = new Map();
      for (const el of scope.querySelectorAll('li, div[data-view-name], div[role="button"], div[tabindex], a, div')) {
        if (!isVisible(el) || isInRightDetailPane(el, twoPane) || isNonJobElement(el)) continue;
        if (el.closest('header, nav, [role="navigation"], [role="dialog"], form')) continue;
        const rect = el.getBoundingClientRect();
        if (rect.bottom < 58 || rect.width < 180 || rect.width > 740 || rect.height < 50 || rect.height > 400) continue;
        if (twoPane && rect.left > window.innerWidth * 0.48) continue;

        const txt = (el.innerText || "").trim();
        const lines = txt.split(/\n+/).map((l) => l.trim()).filter(Boolean);
        if (lines.length < 2 || txt.length > 980) continue;
        if (/^(next|previous|page \d|\d+|sort by|date posted|easy apply)$/i.test(lines[0])) continue;
        if (!el.parentElement) continue;
        if (!(el.matches('a, button, [role="button"], [tabindex="0"]') || el.querySelector('a, button, [role="button"], strong, h3, h4, span'))) continue;

        let bucket = parentBuckets.get(el.parentElement);
        if (!bucket) {
          bucket = [];
          parentBuckets.set(el.parentElement, bucket);
        }
        if (!bucket.some((x) => x.contains(el) || el.contains(x))) bucket.push(el);
      }

      // Collect ALL valid sibling clusters (>= 2 cards, avoiding giant wrappers), not just single bestGroup
      const sortedBuckets = Array.from(parentBuckets.values())
        .filter((items) => items.length >= 2)
        .sort((a, b) => b.length - a.length);
      for (const items of sortedBuckets) {
        items.forEach((c) => t3.add(c));
      }

      // Merge t1 + t2 + t3 without dropping mixed promoted/organic cards or duplicating containers
      const merged = [];
      const addUnique = (el) => {
        if (!el || merged.some((m) => m === el || m.contains(el) || el.contains(m))) return;
        merged.push(el);
      };
      // Always prefer explicit job-card tiers (t1, t2) over heuristic div buckets (t3)
      const orderedTiers = (t1.list.length + t2.list.length > 0)
        ? (t1.list.length >= t2.list.length ? [t1.list, t2.list] : [t2.list, t1.list])
        : [t3.list];
      for (const tier of orderedTiers) {
        tier.forEach(addUnique);
      }
      merged.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
      return { merged, counts: { t1: t1.list.length, t2: t2.list.length, t3: t3.list.length } };
    };

    const primary = collectFromScope(listRoot || document.body || document);
    if (listRoot && primary.merged.length < 6 && document.body) {
      const fullScan = collectFromScope(document.body);
      if (fullScan.merged.length > primary.merged.length) {
        return returnBreakdown ? fullScan : fullScan.merged;
      }
    }
    return returnBreakdown ? primary : primary.merged;
  }

  function getRightPaneSignature() {
    const scope = getRightPaneRoot();
    const titleEl = (scope || document).querySelector('.job-details-jobs-unified-top-card__job-title, .jobs-unified-top-card__job-title, h1, h2');
    const heading = (titleEl?.innerText || "").trim().slice(0, 60);
    return `${window.location.href}|${heading}`;
  }

  async function waitForRightPaneUpdate(prevSig, card, minDelayMs, runId = null) {
    const start = Date.now();
    const cardId = getCardJobId(card);
    const cardLines = (card?.innerText || "").split(/\n+/).map((s) => s.trim()).filter((l) => l.length >= 4 && !/^(verified|promoted|easy apply|apply|actively recruiting)$/i.test(l));
    const minWait = Math.min(Math.max(minDelayMs, 550), 2000);
    const maxWait = Math.max(minDelayMs + 1200, 3200);

    while (Date.now() - start < maxWait && !isCancelled(runId)) {
      const elapsed = Date.now() - start;
      const curSig = getRightPaneSignature();
      const urlHasCardId = Boolean(cardId && /^\d{6,}$/.test(cardId) && window.location.href.includes(cardId));
      const titleMatched = cardLines.some((l) => curSig.toLowerCase().includes(l.slice(0, 18).toLowerCase()));
      const loaded = Boolean(getRightPaneRoot() || queryAllDeep('#job-details, .jobs-description__content')[0]);
      if (elapsed >= minWait && loaded && (urlHasCardId || curSig !== prevSig || titleMatched)) {
        return true;
      }
      if (!(await cancellableSleep(200, runId))) return false;
    }
    return false;
  }

  function triggerJobCardClick(card) {
    if (!card || isNonJobElement(card) || isInRightDetailPane(card)) return false;

    let target = findSafeJobLinkInCard(card);
    if (!target) {
      if (card.matches('[role="button"], button')) {
        target = card;
      } else {
        for (const el of card.querySelectorAll('[role="button"], button, h3, h4, strong')) {
          const aria = (el.getAttribute("aria-label") || el.innerText || "").toLowerCase();
          if (/\b(dismiss|hide|save|unsave|menu|more actions|close|not interested)\b/.test(aria)) continue;
          target = el;
          break;
        }
      }
    }
    const container = card.querySelector('.job-card-container, .job-card-list__entity-lockup') || card;
    const clickTarget = target || container;
    if (!clickTarget) return false;

    card.scrollIntoView({ behavior: "instant", block: "center" });
    highlightElement(card);

    const preventHardNav = (e) => {
      if (!e.defaultPrevented) e.preventDefault();
    };
    window.addEventListener("click", preventHardNav, false);
    try {
      dispatchClickSequence(clickTarget);
      if (target && container && target !== container && !container.contains(target)) {
        dispatchClickSequence(container);
      }
    } finally {
      window.removeEventListener("click", preventHardNav, false);
    }
    return true;
  }

  // -------------------------------------------------------------------------
  // Experience Filter & Profile Special Mention Evaluator
  // -------------------------------------------------------------------------
  function evaluateJobExperience(title, criteria, description) {
    const cleanTitle = (title || "").toLowerCase();
    const cleanCriteria = (criteria || "").toLowerCase();
    const cleanDesc = (description || "").toLowerCase();

    const isExplicitEntry = /entry level|associate|internship|\bintern\b|\bfresher\b|\btrainee\b|\bentry\b|\bjunior\b/i.test(`${cleanCriteria} ${cleanTitle}`);

    if (/\b(sr\.?|senior|lead|principal|staff|director|vp|vice[- ]president|head of|architect)\b/i.test(cleanTitle) &&
        !/\b(associate|junior)\b/i.test(cleanTitle)) {
      return { eligible: false, reason: `Senior/Lead title: "${title}"` };
    }
    if (/\bmanager\b/i.test(cleanTitle) && !/\b(associate|trainee|intern|assistant)\b/i.test(cleanTitle)) {
      return { eligible: false, reason: `Management title: "${title}"` };
    }

    const explicitLowRange = /\b(fresher|freshers|0\s*(?:-|to|–)\s*\d+\+?\s*(?:years?|yrs?)|0\+\s*(?:years?|yrs?)|entry\s*level|1\s*(?:-|to|–)\s*[23]\s*(?:years?|yrs?))\b/i.test(cleanDesc);
    if (/\b(mid[- ]senior level|director|executive|associate director)\b/i.test(cleanCriteria) && !isExplicitEntry && !explicitLowRange) {
      return { eligible: false, reason: "Seniority level specified as Mid-Senior or Director" };
    }

    // Strip degree/company-history phrases AND 0-X / 1-X ranges before testing heavyExp so "0-3 years of experience" doesn't match "3 years of experience"
    const filteredDesc = cleanDesc
      .replace(/\b[01]\s*(?:-|to|–)\s*\d+\+?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp\.?|working|hands-on|relevant|industry|in\b)?/gi, " ")
      .replace(/\b\d+\s*(?:-|to|–)?\s*\d*\s*(?:year|yr|years|yrs)[-\s]+(?:bachelor|master|degree|diploma|b\.?tech|b\.?e\.?|mba|gap|bond|old|ago|history|legacy|journey|founded)\b/gi, " ")
      .replace(/\b(?:founded|established|operating|serving|in business|history|ago)\s+(?:for\s+|over\s+|more than\s+)?\d+\+?\s*(?:years?|yrs?)\b/gi, " ");

    const heavyExp = filteredDesc.match(/\b(?:minimum\s+(?:of\s+)?|at least\s+|min\.?\s*)?([2-9]|\d{2,})\s*(?:\+|plus)?\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp\.?|working|hands-on|relevant|industry|in\b)/i);
    if (heavyExp && !isExplicitEntry && !explicitLowRange) {
      return { eligible: false, reason: `Requires ${heavyExp[0].trim()}` };
    }
    const highRange = filteredDesc.match(/\b([2-9]|\d{2,})\s*(?:-|to|–)\s*\d+\s*(?:years?|yrs?)\s*(?:of\s+)?(?:experience|exp\.?|working|in\b)?/i);
    if (highRange && !isExplicitEntry && !explicitLowRange) {
      return { eligible: false, reason: `Requires experience range ${highRange[0].trim()}` };
    }
    return { eligible: true, reason: "Eligible (0-1 yrs / Entry Level)" };
  }

  function evaluateProfileMatch(title, criteria, description) {
    const text = `${title} ${criteria} ${description}`.toLowerCase();
    const skillKeywords = [
      { name: "SQL", regex: /\b(sql|mysql|postgresql|snowflake|bigquery)\b/i },
      { name: "Python", regex: /\b(python|pandas|numpy|scipy)\b/i },
      { name: "Power BI", regex: /\b(power[- ]?bi|dax|powerbi)\b/i },
      { name: "Excel", regex: /\b(advanced excel|excel|vlookup|pivot tables?)\b/i },
      { name: "Data Analytics", regex: /\b(data analy\w+|data analytics|business analy\w+|product analy\w+|analytics)\b/i },
      { name: "Machine Learning", regex: /\b(machine learning|ml|predictive modeling|supervised learning)\b/i },
      { name: "Growth / SEO", regex: /\b(seo|growth marketing|organic ranking|search engine optimization)\b/i },
      { name: "A/B Testing", regex: /\b(a\/b test\w+|experimentation|hypothesis testing)\b/i },
      { name: "Statistics", regex: /\b(statistics|statistical analysis|eda|exploratory data)\b/i }
    ];
    const matchedSkills = skillKeywords.filter((sk) => sk.regex.test(text)).map((sk) => sk.name);
    const roleMatched = /\b(analyst|analytics|business intelligence|bi developer|data specialist|growth|operations)\b/i.test(title || "");
    let score = 55 + (roleMatched ? 20 : 0) + Math.min(matchedSkills.length * 8, 25);
    return {
      isSpecialMention: matchedSkills.length >= 2 || (roleMatched && matchedSkills.length >= 1),
      matchScore: String(Math.min(score, 98)),
      matchedSkills
    };
  }

  // -------------------------------------------------------------------------
  // Right-Pane Job Details & Easy Apply Button / Modal Detection
  // -------------------------------------------------------------------------
  function extractRightPaneDetails(card) {
    const detailRoot = getRightPaneRoot();
    const twoPane = isLinkedInTwoPaneSearch();
    const cardLines = (card?.innerText || "").split(/\n+/).map((s) => s.trim()).filter(Boolean);
    const badWidgetRx = /(?:^\s*\d+\s+notifications?\s*$|\b(?:why are these results|results not helpful|not helpful|give feedback|send feedback|report a bug|request a feature|try premium|all filters|reset filters|promoted jobs are ranked)\b)/i;
    const badTitleRx = /(?:^\s*\d+\s+notifications?\s*$|\b(?:why are these results|results not helpful|not helpful|give feedback|send feedback|report a bug|request a feature|try premium|all filters|reset filters|promoted jobs are ranked|about the job|take the next step|people you can reach out to|meet the hiring team|set alert|similar jobs|is this job right for you|how your profile fits|job details|apply on company website|show more|about the company)\b)/i;

    const isInsideBadWidget = (el) => {
      let cur = el?.parentElement;
      for (let i = 0; i < 4 && cur && cur !== detailRoot && cur !== document.body; i++) {
        const wTxt = (cur.innerText || "").trim();
        if (wTxt.length > 350) break;
        if (badWidgetRx.test(wTxt)) return true;
        cur = cur.parentElement;
      }
      return false;
    };

    const pickRight = (selectors, fallback = "", excludeText = "") => {
      for (const s of selectors) {
        const list = detailRoot ? queryAllDeep(s, detailRoot) : queryAllDeep(s, document);
        for (const el of list) {
          if (!isVisible(el) || el.closest("header, nav, [role='navigation'], [role='dialog']")) continue;
          if (twoPane && !detailRoot && el.getBoundingClientRect().left < window.innerWidth * 0.36) continue;
          if (isInsideBadWidget(el)) continue;
          const firstLine = (el.innerText || "").trim().split("\n")[0].trim();
          if (firstLine && firstLine.length > 1 && firstLine !== excludeText && !badTitleRx.test(firstLine)) {
            return { text: firstLine, el };
          }
        }
      }
      return { text: fallback, el: null };
    };

    const cleanCardTitle = cardLines.find((l) => l.length > 2 && !badTitleRx.test(l) && !/^(verified|promoted|easy apply|apply|actively recruiting|an early applicant)$/i.test(l)) || "";
    const titleRes = pickRight([
      '.job-details-jobs-unified-top-card__job-title h1',
      '.job-details-jobs-unified-top-card__job-title a',
      '.job-details-jobs-unified-top-card__job-title',
      '.jobs-unified-top-card__job-title',
      'h1.t-24',
      '.jobs-details__main-content h1',
      'h1',
      'a[href*="/jobs/view/"]',
      'h2'
    ], cleanCardTitle || document.title.split(/[-|–]/)[0].trim());
    const title = (titleRes.text && !badTitleRx.test(titleRes.text))
      ? titleRes.text
      : (cleanCardTitle || "Job Opening");

    let companyRes = pickRight([
      '.job-details-jobs-unified-top-card__company-name',
      '.jobs-unified-top-card__company-name',
      '.job-details-jobs-unified-top-card__primary-description a',
      'a[href*="/company/"]',
      'a[href*="/school/"]',
      '.artdeco-entity-lockup__subtitle'
    ], "", title);

    if (!companyRes.text && titleRes.el && titleRes.el.parentElement) {
      for (const sib of Array.from(titleRes.el.parentElement.children)) {
        if (sib === titleRes.el || !isVisible(sib)) continue;
        if (sib.matches("button, #job-details, .jobs-description__content") || isInsideBadWidget(sib)) continue;
        const raw = (sib.innerText || "").trim().split("\n")[0].trim();
        if (!raw || raw.length <= 1 || raw.length > 80 || raw === title || badTitleRx.test(raw)) continue;
        if (/^(easy apply|apply|save|share|about the job|promoted|reposted|\d+\s+applicants?)$/i.test(raw)) continue;
        companyRes = { text: raw.split("·")[0].trim(), el: sib };
        break;
      }
    }

    const fallbackCompany = cardLines.find((l) => {
      if (!l || l === title || badTitleRx.test(l)) return false;
      if (/^(verified|promoted|easy apply|apply|actively recruiting|an early applicant|\d+\s+years?)/i.test(l)) return false;
      return true;
    }) || "Company";
    const company = companyRes.text || fallbackCompany.split("·")[0].trim();

    const isGarbageLoc = (txt) => {
      const t = (txt || "").replace(/[·•|\-\s]+/g, " ").trim();
      if (!t || t.length < 2 || !/[a-z]/i.test(t)) return true;
      if (company && t.toLowerCase() === company.toLowerCase()) return true;
      if (title && t.toLowerCase() === title.toLowerCase()) return true;
      if (/^(easy apply|apply|save|share|reposted|promoted|\d+\s+applicants?|actively reviewing|be an early applicant)/i.test(t)) return true;
      return false;
    };
    let location = "";
    for (const s of [
      '.job-details-jobs-unified-top-card__bullet',
      '.jobs-unified-top-card__bullet',
      '.job-details-jobs-unified-top-card__primary-description-container .tvm__text',
      '.job-details-jobs-unified-top-card__workplace-type',
      '.tvm__text'
    ]) {
      const list = detailRoot ? queryAllDeep(s, detailRoot) : queryAllDeep(s, document);
      for (const el of list) {
        if (!isVisible(el) || el.closest("header, nav, [role='navigation'], [role='dialog']")) continue;
        const txt = (el.innerText || "").trim().split("\n")[0].trim();
        if (!isGarbageLoc(txt)) {
          location = txt;
          break;
        }
      }
      if (location) break;
    }
    if (!location) {
      const cand = cardLines.find((l) => l.includes("·") && !isGarbageLoc(l.split("·")[0])) || cardLines.find((l) => !isGarbageLoc(l)) || "India";
      location = isGarbageLoc(cand) ? "India" : cand.split("·")[0].trim();
    }

    const descEl = (detailRoot && queryAllDeep('#job-details, .jobs-description__content, .jobs-box__html-content', detailRoot)[0]) ||
                   queryAllDeep('#job-details, .jobs-description__content, .jobs-box__html-content')[0];
    const description = descEl ? descEl.innerText.trim() : (detailRoot?.innerText || "");

    const criteriaEls = queryAllDeep('.job-details-jobs-unified-top-card__job-insight, .jobs-unified-top-card__job-insight, .job-details-jobs-unified-top-card__attribute', detailRoot || document);
    const criteria = criteriaEls.map((el) => el.innerText).join(" ");

    return { title, company, location, description, criteria };
  }

  function findEasyApplyButton() {
    const detailRoot = getRightPaneRoot();
    const twoPane = isLinkedInTwoPaneSearch();

    const matchEasyApply = (b) => {
      if (!isVisible(b)) return false;
      if (b.closest('header, nav, [role="navigation"], [role="dialog"], .search-reusables__filter-pill-group, .jobs-search-filters, [data-test-reusables-filters-bar]')) {
        return false;
      }
      if (b.disabled || b.getAttribute("aria-disabled") === "true") return false;
      const aria = (b.getAttribute("aria-label") || "").toLowerCase();
      const text = (b.innerText || "").toLowerCase().replace(/\s+/g, " ").trim();
      const href = (b.getAttribute("href") || "").toLowerCase();
      const combined = `${text} ${aria}`.trim();
      if (/filter|dismiss|reset|help|learn more/i.test(text) && !text.includes("easy apply")) return false;

      const isEasy = combined.includes("easy apply") ||
                     (href.includes("opensduiapplyflow") && /apply/i.test(combined)) ||
                     (b.getAttribute("data-view-name") === "job-apply-button" && /easy apply/i.test(combined));
      if (!isEasy) return false;

      const rect = b.getBoundingClientRect();
      if (rect.top < 54) return false;
      let cur = b.parentElement;
      for (let i = 0; i < 3 && cur && cur !== document.body; i++) {
        const cr = cur.getBoundingClientRect();
        if (cr.top < 115 && cr.height < 64 && cr.width > window.innerWidth * 0.7 && /\b(date posted|experience level|all filters|sort by)\b/i.test(cur.innerText || "")) {
          return false;
        }
        cur = cur.parentElement;
      }
      if (twoPane && !isInRightDetailPane(b, true)) return false;
      return true;
    };

    const selectors = 'button.jobs-apply-button, #jobs-apply-button-id, button[aria-label*="Easy Apply"], a[aria-label*="Easy Apply"], a[href*="openSDUIApplyFlow"], [data-view-name="job-apply-button"], button[data-live-test-job-apply-button], .jobs-apply-button--top-card button, .jobs-s-apply button, button, a';
    if (detailRoot) {
      for (const b of queryAllDeep(selectors, detailRoot)) {
        if (matchEasyApply(b)) return b;
      }
    }
    for (const b of queryAllDeep(selectors, document)) {
      if (matchEasyApply(b)) return b;
    }
    return null;
  }

  function findExternalApplyUrl() {
    const detailRoot = getRightPaneRoot();
    if (!detailRoot) return "";
    for (const el of queryAllDeep('a.jobs-apply-button, a[aria-label*="Apply"], button[data-control-name="jobdetails_topcard_inapply"], a[href]', detailRoot)) {
      if (!isVisible(el)) continue;
      const href = el.getAttribute("href") || "";
      const txt = (el.innerText || el.getAttribute("aria-label") || "").trim();
      const isNamedApply = el.matches('a.jobs-apply-button, a[aria-label*="Apply"], button[data-control-name="jobdetails_topcard_inapply"]') ||
                           /^apply(\s+on\s+company\s+site)?$/i.test(txt);
      if (isNamedApply && href.startsWith("http") && !href.includes("linkedin.com/jobs/view") && !href.includes("openSDUIApplyFlow")) {
        return href;
      }
    }
    return "";
  }

  function isAlreadyAppliedInRightPane() {
    const scope = getRightPaneRoot();
    if (!scope) return false;
    for (const el of queryAllDeep('.jobs-s-apply, .artdeco-inline-feedback, [data-test-applied-badge], span, div', scope)) {
      if (!isVisible(el)) continue;
      if (el.closest('#job-details, .jobs-description__content, .jobs-box__html-content')) continue;
      const txt = (el.innerText || "").trim();
      if (txt.length > 75) continue;
      if (/(?:^applied\b|\byou(?:'ve| have)? applied\b|\bapplication submitted\b)/i.test(txt) && !/easy apply|applicant/i.test(txt)) return true;
    }
    return false;
  }

  function findActiveEasyApplyContainer() {
    const direct = queryAllDeep('.jobs-easy-apply-modal, [data-test-modal-id="easy-apply-modal"]')[0];
    if (direct && isVisible(direct)) return { el: direct, type: isInShadowDom(direct) ? "shadow-modal" : "classic-modal" };

    for (const d of queryAllDeep('div[role="dialog"], section[role="dialog"], dialog, [role="dialog"]')) {
      if (!isVisible(d)) continue;
      const hasMarker = queryAllDeep('.jobs-easy-apply-content, [data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-submit-button], .jobs-easy-apply-form', d).length > 0;
      const txt = (d.innerText || "").toLowerCase();
      if (hasMarker || /(apply to |contact info|review your application|submit application|continue applying|additional questions)/i.test(txt)) {
        if (!/(send feedback|report a bug|try premium)/i.test(txt)) {
          return { el: d, type: isInShadowDom(d) ? "shadow-dialog" : "aria-dialog" };
        }
      }
    }

    // Inline / full-page /apply/ or openSDUIApplyFlow route
    if (/\/apply\/|openSDUIApplyFlow/i.test(window.location.href)) {
      for (const container of queryAllDeep('main form, .jobs-easy-apply-content, main')) {
        if (!isVisible(container)) continue;
        if (queryAllDeep('button', container).some((b) => isVisible(b) && /(submit application|review|next|continue)/i.test(b.innerText || b.getAttribute("aria-label") || ""))) {
          return { el: container, type: "inline-apply-route" };
        }
      }
    }
    return null;
  }

  function checkLinkedInSubmitConfirmation() {
    if (/\/post-apply\//i.test(window.location.href)) return true;
    const bodyText = (document.body?.innerText || "").toLowerCase();
    if (/\b(your application was sent|application submitted|application has been sent|we've sent your application|you've applied|application sent to)\b/i.test(bodyText)) {
      return true;
    }
    for (const d of queryAllDeep('[role="dialog"], dialog, .artdeco-modal, .artdeco-toast-item')) {
      if (!isVisible(d)) continue;
      if (/\b(application was sent|application submitted|application sent|you've applied|done)\b/i.test(d.innerText || "") && !/submit application/i.test(d.innerText || "")) {
        return true;
      }
    }
    return false;
  }

  // -------------------------------------------------------------------------
  // Easy Apply Step Filler (Rules + Typeahead + Numeric Repair + PDF + AI + Vision)
  // -------------------------------------------------------------------------
  async function attachResumePdfIfPresent(modal, log, jobCtx = {}) {
    // 1. Check whether <input type="file"> exists & fetch job-matched PDF from jobhunt.run catalog
    const fileInputs = queryAllDeep('input[type="file"]', modal);
    const alreadySelectedCard = queryAllDeep('.jobs-document-upload-redesign-card__container--selected, .jobs-resume-picker__resume--selected', modal).length > 0;
    let fetchedResume = null;
    if (fileInputs.length > 0) {
      const res = await sendMessageAsync({
        type: "GET_RESUME_PDF",
        payload: {
          url: window.location.href,
          company: jobCtx.company || "",
          role: jobCtx.jobTitle || "",
          skills: (jobCtx.description || "").slice(0, 450)
        }
      });
      if (res && res.resume && res.resume.base64) fetchedResume = res.resume;
    }

    let uploadedCustom = false;
    for (const fi of fileInputs) {
      if (fi.dataset.agentUploaded === "1") continue;
      if ((fi.files && fi.files.length > 0) && alreadySelectedCard) continue;
      if (!fetchedResume) continue;
      const shouldReplacePreselected = !alreadySelectedCard || fetchedResume.kind === "tailored";
      if (!shouldReplacePreselected && fi.files && fi.files.length > 0) continue;
      try {
        const bin = atob(fetchedResume.base64);
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const file = new File([bytes], fetchedResume.filename || "Manthanraj_resume-latest.pdf", { type: "application/pdf" });
        const dt = new DataTransfer();
        dt.items.add(file);
        fi.files = dt.files;
        fi.dataset.agentUploaded = "1";
        fi.dispatchEvent(new Event("input", { bubbles: true }));
        fi.dispatchEvent(new Event("change", { bubbles: true }));
        uploadedCustom = true;
        if (log) log(`[Resume] Uploaded PDF (${file.name}${fetchedResume.match_reason ? ` — ${fetchedResume.match_reason}` : ""}).`, "success");
      } catch (e) {}
    }

    if (uploadedCustom) return;

    // 2. Fallback: Pre-uploaded LinkedIn resume radio/card selection
    const resumeRadios = queryAllDeep('input[type="radio"][name*="resume"], .jobs-resume-picker__resume-item input[type="radio"], input[type="radio"][id*="resume"]', modal);
    if (resumeRadios.length > 0 && !resumeRadios.some((r) => r.checked)) {
      const target = resumeRadios[0].closest("label") || resumeRadios[0];
      dispatchClickSequence(target);
      if (log) log("[Resume] Selected existing resume radio.", "info");
    }

    const resumeSelectBtns = queryAllDeep('.jobs-resume-picker__resume-btn, button[aria-label*="Select this resume" i], button[aria-label*="Choose" i]', modal);
    if (!alreadySelectedCard && resumeSelectBtns.length > 0 && isVisible(resumeSelectBtns[0])) {
      dispatchClickSequence(resumeSelectBtns[0]);
      if (log) log("[Resume] Clicked existing resume card.", "info");
    }
  }

  let warnedMissingAiKey = false;

  async function fillTypeaheadField(input, valueToType, log, runId = null) {
    setNativeValue(input, valueToType.split(",")[0].trim());
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));

    const waitUntil = Date.now() + 1400;
    while (Date.now() < waitUntil && !isCancelled(runId)) {
      if (!(await cancellableSleep(220, runId))) return false;
      const opts = queryAllDeep('[role="option"], .basic-typeahead__selectable, [role="listbox"] li, [class*="typeahead"] li').filter((o) => isVisible(o));
      if (opts.length > 0) {
        const valLow = valueToType.split(",")[0].trim().toLowerCase();
        const match = opts.find((o) => (o.innerText || "").toLowerCase().includes(valLow));
        // Do NOT silently pick the first visible option when the typed value
        // has no matching suggestion — leave the field as-is and report it.
        if (match && !isCancelled(runId)) {
          dispatchClickSequence(match);
          if (log) log(`[Typeahead] Selected "${(match.innerText || "").trim().slice(0, 40)}"`, "info");
          return true;
        }
        return false;
      }
    }
    if (isCancelled(runId)) return false;
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "Enter" }));
    return false;
  }

  function clickCheckableInput(input) {
    const doc = getElementDoc(input);
    const root = input.getRootNode();
    let lbl = input.closest("label");
    if (!lbl && input.id) {
      const q = `label[for="${CSS.escape(input.id)}"]`;
      lbl = (root && root.querySelector ? root.querySelector(q) : null) || doc.querySelector(q);
    }
    const target = isVisible(input) ? input : (lbl || input);
    dispatchClickSequence(target);
    if (!input.checked && lbl && target !== lbl) {
      dispatchClickSequence(lbl);
    }
    if (!input.checked) {
      try {
        input.checked = true;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
      } catch (e) {}
    }
    return input.checked;
  }

  async function fillAndSolveLinkedInStep(modal, jobTitle, company, userProfile, qaMemory, log, forceScreenshot = false, description = "", runId = null) {
    if (isCancelled(runId)) return { errMsgs: [], aiClickText: "" };
    await attachResumePdfIfPresent(modal, log, { jobTitle, company, description });
    if (isCancelled(runId)) return { errMsgs: [], aiClickText: "" };

    const unresolvedFields = [];
    let filledCount = 0;

    // 1. Text / Numeric Inputs / Typeaheads
    const inputs = queryAllDeep('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="file"]), textarea', modal);
    for (const input of inputs) {
      if (isCancelled(runId)) return { errMsgs: [], aiClickText: "" };
      if (!isVisible(input)) continue;
      const label = getLabelText(input);
      const q = label.toLowerCase();
      const currentVal = (input.value || "").trim();
      const errTxt = getFieldErrorText(input).toLowerCase();
      const isErrored = input.getAttribute("aria-invalid") === "true" || Boolean(errTxt);
      if (currentVal && !isErrored) continue;

      const wantsPureNumber = input.type === "number" || /whole number|decimal number|numeric|enter a number/i.test(`${q} ${errTxt}`);
      const ctcVal = (userProfile.ctc || "12").replace(/[^\d.]/g, "") || "12";
      const noticeVal = (userProfile.notice || "15").replace(/[^\d]/g, "") || "15";

      let chosen = null;
      const isCombo = input.getAttribute("role") === "combobox" || input.getAttribute("aria-autocomplete") === "list";

      if (q.includes("city") || q.includes("location")) {
        const loc = userProfile.location || "Pune, Maharashtra, India";
        if (isCombo || /typeahead|location/i.test(input.id || input.className || "")) {
          await fillTypeaheadField(input, loc, log, runId);
          filledCount++;
          continue;
        }
        chosen = loc;
      } else if (q.includes("phone") || q.includes("mobile")) {
        chosen = wantsPureNumber ? (userProfile.phone || "7038991421").replace(/[^\d]/g, "").slice(-10) : (userProfile.phone || "+917038991421");
      } else if (q.includes("email")) {
        chosen = userProfile.email || "patilmanthanraje@gmail.com";
      } else if (q.includes("first name")) {
        chosen = userProfile.firstName || "Manthanraj";
      } else if (q.includes("last name")) {
        chosen = userProfile.lastName || "Patil";
      } else if (q.includes("full name") || q === "name") {
        chosen = userProfile.fullName || "Manthanraj Patil";
      } else if (q.includes("linkedin")) {
        chosen = userProfile.linkedIn || "https://linkedin.com/in/manthanraj-patil-a887a5255";
      } else if (q.includes("github") || q.includes("website") || q.includes("portfolio")) {
        chosen = userProfile.portfolio || "https://github.com/manthan27503";
      } else if (q.includes("headline")) {
        chosen = "Data & Growth Analyst | IIT (ISM) Dhanbad | SQL, Python, Power BI, A/B Testing";
      } else if (q.includes("current company") || q.includes("employer") || q.includes("organization")) {
        chosen = "Predis.ai";
      } else if (q.includes("current title") || q.includes("current role") || q.includes("designation")) {
        chosen = "Growth Marketing & Analytics Associate";
      } else if (/(university|college|institute|school)/i.test(q)) {
        chosen = "IIT (ISM) Dhanbad";
      } else if (/(degree|qualification)/i.test(q)) {
        chosen = "B.Tech";
      } else if (/(major|branch|field of study|discipline|stream)/i.test(q)) {
        chosen = "Environmental Engineering";
      } else if (q === "state" || q.includes("state/province")) {
        chosen = "Maharashtra";
      } else if (q === "country" || q.includes("country/region")) {
        chosen = "India";
      } else if (/(postal|zip|pin\s*code|pincode)/i.test(q)) {
        chosen = "411001";
      } else if (q.includes("cgpa") || q.includes("gpa")) {
        chosen = "7.23";
      } else if (q.includes("percentage") || q.includes("marks")) {
        chosen = "72";
      } else if (q.includes("graduation") || q.includes("passing year")) {
        chosen = "2026";
      } else if (q.includes("notice")) {
        chosen = wantsPureNumber ? noticeVal : (currentVal ? noticeVal : `${noticeVal}`);
      } else if (q.includes("current ctc") || q.includes("current salary")) {
        chosen = "0";
      } else if (q.includes("expected ctc") || q.includes("expected salary") || q.includes("compensation") || q.includes("ctc")) {
        chosen = /lpa|lakh/i.test(q) ? ctcVal : (/annual|year|inr/i.test(q) ? "1200000" : ctcVal);
      } else if (q.includes("how did you hear") || q.includes("source")) {
        chosen = "LinkedIn";
      } else if (input.tagName.toLowerCase() === "textarea" && /(cover letter|message to|note to|hiring|about yourself|why.*company|why.*role|why.*join|additional\s+(info|comments|notes)|summary|describe)/i.test(q)) {
        chosen = `B.Tech graduate from IIT (ISM) Dhanbad and Growth & Data Analyst at Predis.ai with hands-on experience in SQL, Python, Power BI, and A/B experimentation. Excited to contribute as ${jobTitle} at ${company}.`;
      } else if (/\b(google\s*docs?|google\s*sheets?|ms\s*excel|microsoft\s*excel|excel)\b/i.test(q)) {
        const containerTxt = (input.closest('.fb-dash-form-element, .fb-form-element, .artdeco-form-item')?.innerText || "").toLowerCase();
        const stepAttr = (input.getAttribute("step") || "").trim();
        const wholeOnly = /\b(whole\s*number|integer|no\s*decimal)\b/i.test(`${q} ${errTxt} ${containerTxt}`) ||
                          (input.type === "number" && !/^(0\.1|0\.5|0\.01|any)$/i.test(stepAttr)) ||
                          (isErrored && currentVal === "0.5");
        chosen = wholeOnly ? "1" : "0.5";
      } else if (q.includes("experience") || q.includes("how many years") || input.type === "number") {
        chosen = "1";
      } else if (!isErrored && qaMemory && qaMemory.length > 0) {
        const cleanQ = q.replace(/[*:]/g, "").trim();
        const m = qaMemory.find((x) => x.question && (cleanQ.includes(x.question.toLowerCase()) || x.question.toLowerCase().includes(cleanQ)));
        if (m && m.answer) chosen = wantsPureNumber ? (m.answer.match(/[\d.]+/)?.[0] || "1") : m.answer;
      }

      if (chosen !== null && !isErrored) {
        setNativeValue(input, chosen);
        filledCount++;
      } else if (isErrored && chosen !== null && chosen !== currentVal) {
        setNativeValue(input, chosen);
        filledCount++;
      } else if (currentVal && !isErrored) {
        // Field already has a value and no error — don't flag as unresolved
        filledCount++;
      } else {
        unresolvedFields.push({
          idx: unresolvedFields.length,
          el: input,
          label,
          type: wantsPureNumber ? "number" : (input.type || "text"),
          currentValue: currentVal,
          error: errTxt,
          required: input.required || input.getAttribute("aria-required") === "true" || isErrored
        });
      }
    }

    // 2. Native <select> Dropdowns
    for (const sel of queryAllDeep("select", modal)) {
      if (!isVisible(sel)) continue;
      const optNow = sel.options[sel.selectedIndex];
      const errTxt = getFieldErrorText(sel);
      const needsPick = !sel.value || sel.selectedIndex === 0 || (optNow && /select an option|please select/i.test(optNow.text)) || Boolean(errTxt);
      if (!needsPick) continue;

      const label = getLabelText(sel);
      const q = label.toLowerCase();
      const opts = Array.from(sel.options).map((o) => o.text.trim());
      const pickOpt = (pred) => {
        const opt = Array.from(sel.options).find(pred);
        if (opt && !/select an option/i.test(opt.text)) {
          sel.value = opt.value;
          sel.dispatchEvent(new Event("input", { bubbles: true }));
          sel.dispatchEvent(new Event("change", { bubbles: true }));
          filledCount++;
          return true;
        }
        return false;
      };

      if (q.includes("email") && pickOpt((o) => o.text.includes("@"))) continue;
      if ((q.includes("country") || q.includes("phone")) && pickOpt((o) => /india|\+91/i.test(o.text))) continue;
      if (/(authoriz|eligible|relocat|commute|consent|agree|bachelor|degree|hybrid|onsite)/i.test(q) && pickOpt((o) => /yes/i.test(o.text))) continue;
      if (/(sponsor|visa)/i.test(q) && pickOpt((o) => /no/i.test(o.text))) continue;
      if (q.includes("notice") && (pickOpt((o) => /\b(15|two\s*weeks|2\s*weeks|30|45)\b/i.test(o.text)) || pickOpt((o) => /15|30|45/i.test(o.text)))) continue;
      if (/\b(google\s*docs?|google\s*sheets?|ms\s*excel|microsoft\s*excel|excel)\b/i.test(q)) {
        if (pickOpt((o) => /\b0\.5\b|less\s*than\s*1|<\s*1|0\s*-\s*1/i.test(o.text)) || pickOpt((o) => /\b1\b|1\s*year/i.test(o.text))) continue;
      }
      if (/(english|proficiency|language)/i.test(q) && pickOpt((o) => /native|bilingual|full professional|professional/i.test(o.text))) continue;

      unresolvedFields.push({ idx: unresolvedFields.length, el: sel, label, type: "select", options: opts, error: errTxt });
    }

    // 2B. Custom ARIA / Button Listbox Dropdowns
    for (const dd of queryAllDeep('button[aria-haspopup="listbox"], [role="combobox"]:not(input):not(select), div[aria-haspopup="listbox"]', modal)) {
      if (!isVisible(dd) || dd.disabled) continue;
      const curTxt = (dd.innerText || "").trim();
      const errTxt = getFieldErrorText(dd);
      if (curTxt && !/^(select an option|select|choose|--)/i.test(curTxt) && !errTxt) continue;

      const label = getLabelText(dd);
      const q = label.toLowerCase();
      dispatchClickSequence(dd);
      await new Promise((r) => setTimeout(r, 320));
      const opts = queryAllDeep('[role="option"], [role="listbox"] li, .artdeco-dropdown__item').filter((o) => isVisible(o));
      if (opts.length > 0) {
        let pick = null;
        if (q.includes("country") || q.includes("phone")) pick = opts.find((o) => /india|\+91/i.test(o.innerText || ""));
        else if (/(authoriz|eligible|relocat|commute|consent|agree|bachelor|degree|hybrid|onsite)/i.test(q)) pick = opts.find((o) => /\byes\b/i.test(o.innerText || ""));
        else if (/(sponsor|visa)/i.test(q)) pick = opts.find((o) => /\bno\b/i.test(o.innerText || ""));
        else if (q.includes("notice")) pick = opts.find((o) => /\b(15|two\s*weeks|2\s*weeks|30|45)\b/i.test(o.innerText || "")) || opts.find((o) => /15|30|45/i.test(o.innerText || ""));
        else if (/\b(google\s*docs?|google\s*sheets?|ms\s*excel|microsoft\s*excel|excel)\b/i.test(q)) {
          pick = opts.find((o) => /\b0\.5\b|less\s*than\s*1|<\s*1|0\s*-\s*1/i.test(o.innerText || "")) || opts.find((o) => /\b1\b|1\s*year/i.test(o.innerText || ""));
        }
        else if (/(english|proficiency|language)/i.test(q)) pick = opts.find((o) => /native|bilingual|full professional|professional/i.test(o.innerText || ""));
        if (!pick && qaMemory && qaMemory.length > 0) {
          const m = qaMemory.find((x) => x.question && q.includes(x.question.toLowerCase()));
          if (m?.answer) pick = opts.find((o) => (o.innerText || "").toLowerCase().includes(m.answer.toLowerCase()));
        }
        if (!pick) pick = opts.find((o) => !/^(select|choose)/i.test((o.innerText || "").trim()));
        if (pick) {
          dispatchClickSequence(pick);
          filledCount++;
          await new Promise((r) => setTimeout(r, 150));
        } else {
          // No semantic match — do NOT silently default to the first visible
          // option. Leave the field unchanged and report it as unresolved so
          // the run pauses for the user to supply the correct answer.
          unresolvedFields.push({ idx: unresolvedFields.length, el: dd, label, type: "dropdown", currentValue: curTxt, error: errTxt, required: true });
        }
      } else {
        unresolvedFields.push({ idx: unresolvedFields.length, el: dd, label, type: "dropdown", currentValue: curTxt, error: errTxt, required: true });
      }
    }

    // 3. Radio Groups (handles opacity:0 custom Artdeco radios safely)
    const radioGroups = new Map();
    for (const r of queryAllDeep('input[type="radio"]', modal)) {
      const key = r.name || (r.closest("fieldset") ? `fs-${Array.from(queryAllDeep("fieldset", modal)).indexOf(r.closest("fieldset"))}` : "");
      if (!key) continue;
      if (!radioGroups.has(key)) radioGroups.set(key, []);
      radioGroups.get(key).push(r);
    }
    for (const group of radioGroups.values()) {
      if (group.length < 2 || group.some((r) => r.checked)) continue;
      const box = group[0].closest('fieldset, .fb-form-element, .fb-dash-form-element') || group[0].parentElement;
      const legend = (box?.innerText || "").toLowerCase();
      const optionTexts = group.map((r) => (r.closest("label")?.innerText || r.value || "").trim());
      const pickRadio = (needle) => {
        const match = group.find((r) => (r.closest("label")?.innerText || r.value || "").toLowerCase().includes(needle));
        if (match) {
          clickCheckableInput(match);
          filledCount++;
          return true;
        }
        return false;
      };
      if (/(authoriz|legally|eligible|permit|right to work|relocat|commute|hybrid|office|travel|consent|agree|degree|bachelor|graduate)/i.test(legend)) {
        if (!pickRadio("yes")) clickCheckableInput(group[0]);
      } else if (/(sponsor|visa)/i.test(legend)) {
        if (!pickRadio("no")) clickCheckableInput(group[0]);
      } else {
        unresolvedFields.push({ idx: unresolvedFields.length, group, label: legend.split("\n")[0].slice(0, 120), type: "radio", options: optionTexts });
      }
    }

    // 3B. Custom ARIA [role="radiogroup"] Pill Radios
    for (const rg of queryAllDeep('[role="radiogroup"]', modal)) {
      if (!isVisible(rg)) continue;
      const ariaRadios = queryAllDeep('[role="radio"]', rg).filter((r) => isVisible(r));
      if (ariaRadios.length < 2 || ariaRadios.some((r) => r.getAttribute("aria-checked") === "true")) continue;
      const legend = (rg.innerText || getLabelText(rg) || "").toLowerCase();
      const needle = /(sponsor|visa)/i.test(legend) ? "no" : "yes";
      const match = ariaRadios.find((r) => (r.innerText || r.getAttribute("aria-label") || "").toLowerCase().includes(needle)) || ariaRadios[0];
      if (match) {
        dispatchClickSequence(match);
        filledCount++;
      }
    }

    // 4. Required / Consent / Errored Checkboxes (opacity:0 safe)
    for (const cb of queryAllDeep('input[type="checkbox"]', modal)) {
      if (cb.checked) continue;
      const lbl = getLabelText(cb).toLowerCase();
      const cbErr = getFieldErrorText(cb);
      const fsRequired = cb.closest('fieldset')?.getAttribute("aria-required") === "true";
      if (cb.required || cb.getAttribute("aria-required") === "true" || fsRequired || Boolean(cbErr) || /(agree|consent|terms|acknowledge|certify|confirm)/i.test(lbl)) {
        if (clickCheckableInput(cb)) filledCount++;
      }
    }

    // 5. NVIDIA AI (+ Vision Screenshot if retrying a stuck step)
    const errMsgs = queryAllDeep('.artdeco-inline-feedback--error, [role="alert"], [aria-invalid="true"]', modal)
      .map((e) => (e.innerText || "").trim())
      .filter(Boolean);

    let aiClickText = "";
    if (unresolvedFields.length > 0 || errMsgs.length > 0 || forceScreenshot) {
      const compactFields = unresolvedFields.map((f) => ({
        idx: f.idx, label: f.label, type: f.type, options: f.options, currentValue: f.currentValue, error: f.error, required: Boolean(f.required)
      }));

      const aiRes = await sendMessageAsync({
        type: "SOLVE_LINKEDIN_FIELDS",
        payload: { jobTitle, company, fields: compactFields, errors: errMsgs, userProfile, qaMemory, includeScreenshot: forceScreenshot }
      });
      if (isCancelled(runId)) return { errMsgs, aiClickText: "" };

      if (aiRes?.skipped && !warnedMissingAiKey && log) {
        warnedMissingAiKey = true;
        log("💡 Tip: Add your NVIDIA API key in ⚙️ Profile & AI for AI+vision answers on custom questions.", "warn");
      }

      const answers = aiRes?.answers || {};
      aiClickText = aiRes?.clickText || "";
      if (log && Object.keys(answers).length > 0) {
        log(`[AI Solver] Filled ${Object.keys(answers).length} field(s)${forceScreenshot ? " (with screenshot)" : ""}.`, "info");
      }

      for (const f of unresolvedFields) {
        const aiAns = answers[String(f.idx)];
        if (f.type === "radio" && f.group) {
          // Only select if AI explicitly named an option — never default to first.
          const needle = (aiAns || "").toString().toLowerCase();
          if (!needle) continue;
          const m = f.group.find((r) => (r.closest("label")?.innerText || r.value || "").toLowerCase().includes(needle));
          if (m) clickCheckableInput(m);
        } else if (f.type === "select" && f.el) {
          // Only select if AI explicitly named an option — never default to index 1.
          const needle = (aiAns || "").toString().toLowerCase();
          if (!needle) continue;
          const opt = needle ? Array.from(f.el.options).find((o) => o.text.toLowerCase().includes(needle)) : null;
          if (opt) {
            f.el.value = opt.value;
            f.el.dispatchEvent(new Event("change", { bubbles: true }));
          }
        } else if (f.el) {
          // Only use an AI-provided answer. Never guess unknown required answers
          // (e.g. "Yes", "1", "15") — leave them unresolved so the run can pause
          // and let the user supply the answer manually.
          if (aiAns !== undefined && aiAns !== null && String(aiAns).trim()) {
            setNativeValue(f.el, String(aiAns).trim());
          }
          // If no AI answer and field is required, leave it blank for manual review.
          // Optional fields may stay blank too.
        }
      }
    }

    if (log) {
      const errDetail = errMsgs.length > 0 ? ` (${errMsgs.slice(0, 2).join(" | ").slice(0, 120)})` : "";
      log(`[Step Fill] Rules filled ${filledCount} | Unresolved: ${unresolvedFields.length} | Errors: ${errMsgs.length}${errDetail}`, errMsgs.length > 0 ? "warn" : "info");
    }
    const unresolvedRequired = unresolvedFields.filter((f) => Boolean(f.required)).length;
    return { errMsgs, aiClickText, unresolvedRequired };
  }

  function findEnabledModalButton(modal, ariaSelectors, textRx) {
    for (const s of ariaSelectors) {
      for (const b of queryAllDeep(s, modal)) {
        if (isVisible(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true") return b;
      }
    }
    for (const b of queryAllDeep('button, [role="button"], a[role="button"]', modal)) {
      if (!isVisible(b) || b.disabled || b.getAttribute("aria-disabled") === "true") continue;
      const t = (b.innerText || "").replace(/\s+/g, " ").trim();
      const aria = (b.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
      if (textRx.test(t) || textRx.test(aria)) return b;
    }
    return null;
  }

  async function closeAndDiscardEasyApplyModal(runId = null) {
    const curModal = findActiveEasyApplyContainer()?.el;
    if (!curModal) return false;
    const closeBtn = queryAllDeep('button[aria-label="Dismiss"], button[aria-label="Close"], button[data-test-modal-close-btn]', curModal)[0];
    if (closeBtn) closeBtn.click();
    await cancellableSleep(450, runId);
    if (isCancelled(runId)) return false;
    const discardBtn = queryAllDeep('button[data-control-name="discard_application_confirm_btn"], button.artdeco-modal__confirm-dialog-btn, button')
      .find((b) => isVisible(b) && (b.matches('[data-control-name="discard_application_confirm_btn"], .artdeco-modal__confirm-dialog-btn') || /^discard$/i.test((b.innerText || "").trim())));
    if (discardBtn) discardBtn.click();
    await cancellableSleep(250, runId);
    return true;
  }

  async function handleLinkedInEasyApplyModal(config, userProfile, qaMemory, jobTitle, company, log, isBatchMode = true, fromFrame = false, description = "", runId = null) {
    if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };

    if (!fromFrame) {
      const easyApplyBtn = findEasyApplyButton();
      if (!easyApplyBtn) {
        log("[Button] No Easy Apply button found on right pane.", "info");
        return { status: "OPPORTUNITY" };
      }

      log(`[Button] Clicking <${easyApplyBtn.tagName.toLowerCase()}> "${(easyApplyBtn.innerText || easyApplyBtn.getAttribute("aria-label") || "").trim().slice(0, 35)}"...`, "info");
      easyApplyBtn.scrollIntoView({ behavior: "smooth", block: "center" });
      highlightElement(easyApplyBtn);
      if (!safeDispatchClick(easyApplyBtn, runId)) return { status: "ABORTED", reason: "Stopped by user" };
    }

    let modalInfo = null;
    const modalStart = Date.now();
    while (Date.now() - modalStart < (fromFrame ? 2000 : 5000) && !isCancelled(runId)) {
      modalInfo = findActiveEasyApplyContainer();
      if (modalInfo) break;
      if (!(await cancellableSleep(250, runId))) return { status: "ABORTED", reason: "Stopped by user" };
    }
    if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };

    if (!modalInfo) {
      if (!fromFrame) {
        const frameCheck = await sendMessageAsync({ type: "SCAN_CROSS_FRAMES" });
        if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };
        const crossModal = frameCheck?.frames?.find((f) => !f.isMain && (f.hasModal || f.inputsCount > 0));
        if (crossModal && crossModal.frameId !== undefined) {
          log(`[Modal] Detected child frame modal (frame ${crossModal.frameId}) — delegating directly into iframe...`, "info");
          const frameRes = await sendMessageAsync({
            type: "RUN_MODAL_IN_FRAME",
            frameId: crossModal.frameId,
            payload: { config, userProfile, qaMemory, jobTitle, company, isBatchMode, description }
          });
          if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };
          if (frameRes && frameRes.status) return frameRes;
        }
        log("[Modal] Easy Apply container did not open within 5s after clicking.", "warn");
        return { status: "OPPORTUNITY", reason: crossModal ? "Cross-origin Easy Apply iframe" : "Easy Apply modal failed to open" };
      }
      return { status: "OPPORTUNITY", reason: "Modal not found in frame" };
    }

    log(`[Modal] Opened via ${modalInfo.type}.`, "info");

    let stepCount = 0;
    let lastStepSig = "";
    let stuckRetries = 0;
    const maxSteps = 20;

    while (stepCount < maxSteps && !isCancelled(runId)) {
      stepCount++;
      dismissForeignModals();

      modalInfo = findActiveEasyApplyContainer();
      if (!modalInfo) {
        // Modal closed: only count as applied if LinkedIn independently confirms
        // submission (post-apply URL or a confirmation dialog/toast). A stale
        // "you applied" badge is not evidence this run submitted the form.
        if (checkLinkedInSubmitConfirmation()) {
          return { status: "APPLIED" };
        }
        break;
      }
      const modal = modalInfo.el;
      // Use error-count + required-field-count as the stuck signature so that
      // minor DOM re-renders (e.g. button text) don't reset the stuckRetries counter.
      const errCount = queryAllDeep('.artdeco-inline-feedback--error, [aria-invalid="true"]', modal).filter((e) => isVisible(e)).length;
      const reqCount = queryAllDeep('input[required], input[aria-required="true"], select[required], textarea[required]', modal).filter((e) => isVisible(e) && !e.value).length;
      const stepProgress = (modal.querySelector('[aria-valuenow]')?.getAttribute('aria-valuenow') || modal.querySelector('.t-12.t-black--light')?.innerText || "").trim();
      const curStepSig = `${stepProgress}|err:${errCount}|req:${reqCount}|inputs:${queryAllDeep("input, select, textarea", modal).length}`;
      if (curStepSig === lastStepSig) stuckRetries++;
      else { stuckRetries = 0; }
      lastStepSig = curStepSig;

      const useScreenshot = stuckRetries >= 1;
      const stepResult = await fillAndSolveLinkedInStep(modal, jobTitle, company, userProfile, qaMemory, log, useScreenshot, description, runId);
      if (!(await cancellableSleep(350, runId))) return { status: "ABORTED", reason: "Stopped by user" };

      // If required answers are missing (AI didn't know them), pause for manual
      // review instead of guessing. Honors Auto-Submit OFF as well.
      if (stepResult.unresolvedRequired > 0) {
        log(`[Step ${stepCount}] ${stepResult.unresolvedRequired} required answer(s) unknown — pausing for review (do not guess).`, "warn");
        return { status: "REVIEW_READY", reason: `unresolved_required:${stepResult.unresolvedRequired}` };
      }

      // Re-resolve active modal in case AI / DOM interactions re-rendered it
      modalInfo = findActiveEasyApplyContainer();
      if (!modalInfo) {
        if (checkLinkedInSubmitConfirmation()) return { status: "APPLIED" };
        break;
      }
      const activeModal = modalInfo.el;

      // 1. Submit button
      const submitBtn = findEnabledModalButton(
        activeModal,
        ['[data-live-test-easy-apply-submit-button]', 'button[aria-label*="Submit application" i]'],
        /^submit(\s+application)?$/i
      );
      if (submitBtn) {
        if (!config.autoSubmit) {
          log(`[Step ${stepCount}] Reached Submit step -> paused (Auto-Submit OFF).`, "warn");
          return { status: "REVIEW_READY" };
        }
        log(`[Step ${stepCount}] Clicking "Submit application"...`, "info");
        submitBtn.scrollIntoView({ behavior: "smooth", block: "center" });
        if (!safeDispatchClick(submitBtn, runId)) return { status: "ABORTED", reason: "Stopped by user" };

        let confirmed = false;
        const clickTime = Date.now();
        const waitEnd = clickTime + 5000;
        while (Date.now() < waitEnd && !isCancelled(runId)) {
          if (!(await cancellableSleep(380, runId))) return { status: "ABORTED", reason: "Stopped by user" };
          const hasErr = queryAllDeep('.artdeco-inline-feedback--error, [aria-invalid="true"]', activeModal).some((e) => isVisible(e));
          const elapsed = Date.now() - clickTime;
          // Positive confirmation only: post-apply URL or a submission confirmation
          // dialog/toast. Do not count a pre-existing "already applied" badge.
          if (!hasErr && checkLinkedInSubmitConfirmation()) {
            confirmed = true;
            break;
          }
        }
        if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };
        if (confirmed) {
          const dismissBtn = queryAllDeep('button[aria-label="Dismiss"], button[aria-label="Done"], button[data-test-modal-close-btn], button.artdeco-modal__confirm-dialog-btn, [role="dialog"] button, dialog button')
            .find((b) => isVisible(b) && (b.matches('[aria-label="Dismiss"], [aria-label="Close"], [data-test-modal-close-btn]') || /^(done|dismiss|close)$/i.test((b.innerText || "").trim())));
          if (dismissBtn) dismissBtn.click();
          return { status: "APPLIED" };
        }
        if (stuckRetries >= 2) {
          if (!isBatchMode) return { status: "OPPORTUNITY", reason: "Submit clicked but confirmation not verified" };
          break;
        }
        continue;
      }

      // 2. Review button — if stuck on same state after a retry, stop hammering Review
      const reviewBtn = findEnabledModalButton(
        activeModal,
        ['[data-live-test-easy-apply-review-button]', 'button[aria-label*="Review your application" i]'],
        /^review(\s+your\s+application)?$/i
      );
      if (reviewBtn) {
        if (stuckRetries >= 2) {
          log(`[Step ${stepCount}] Stuck on Review step — blocked by unresolvable required field.`, "warn");
          break;
        }
        log(`[Step ${stepCount}] Clicking "Review"...`, "info");
        if (!safeDispatchClick(reviewBtn, runId)) return { status: "ABORTED", reason: "Stopped by user" };
        if (!(await cancellableSleep(1100, runId))) return { status: "ABORTED", reason: "Stopped by user" };
        continue;
      }

      // 3. Next / Continue / Proceed button
      const nextBtn = findEnabledModalButton(
        activeModal,
        ['[data-easy-apply-next-button]', '[data-live-test-easy-apply-next-button]', 'button[aria-label*="Continue to next step" i]'],
        /^(next|next\s+step|continue|save\s*(&|and)\s*continue|proceed)\b/i
      );
      if (nextBtn) {
        if (stuckRetries >= 2) {
          log(`[Step ${stepCount}] Step blocked by validation errors after retry.`, "warn");
          break;
        }
        log(`[Step ${stepCount}] Clicking "${(nextBtn.innerText || "Next").trim().slice(0, 24)}"...`, "info");
        if (!safeDispatchClick(nextBtn, runId)) return { status: "ABORTED", reason: "Stopped by user" };
        if (!(await cancellableSleep(1100, runId))) return { status: "ABORTED", reason: "Stopped by user" };
        continue;
      }

      break;
    }

    if (isCancelled(runId)) {
      return { status: "ABORTED", reason: "Stopped by user" };
    }
    if (!isBatchMode) {
      return { status: "OPPORTUNITY", reason: "Modal left open for manual completion" };
    }
    await closeAndDiscardEasyApplyModal(runId);
    return { status: "OPPORTUNITY", reason: "Required custom step incomplete" };
  }

  // -------------------------------------------------------------------------
  // Processing & Batch Orchestrator
  // -------------------------------------------------------------------------
  function getCanonicalLinkedInJobUrl(jobId, card) {
    const numMatch = String(jobId || "").match(/(\d{7,})/) || window.location.href.match(/(?:currentJobId=|\/jobs\/view\/)(\d{7,})/);
    if (numMatch) return `https://www.linkedin.com/jobs/view/${numMatch[1]}/`;
    const link = findSafeJobLinkInCard(card);
    if (link) {
      const href = link.getAttribute("href") || "";
      if (href.startsWith("http")) return href.split("?")[0];
      if (href.startsWith("/")) return `https://www.linkedin.com${href.split("?")[0]}`;
    }
    return window.location.href;
  }

  async function processOpenedLinkedInJob({ config, userProfile, qaMemory, jobId, jobUrl, card, stats, log, updateStats, isBatchMode, runId = null }) {
    if (isCancelled(runId)) return;
    const { title, company, location, description, criteria } = extractRightPaneDetails(card);
    if (stats) log(`[${stats.scanned}/${config.maxJobs || 30}] Checking: "${title}" at ${company}...`);
    else log(`⚡ Processing current job: "${title}" at ${company}...`, "info");

    if (config.enableRoleFilter && config.targetRoles && config.targetRoles.trim()) {
      const roles = config.targetRoles.split(",").map((r) => r.trim().toLowerCase()).filter(Boolean);
      if (!roles.some((r) => title.toLowerCase().includes(r))) {
        log(`⏩ Skipped "${title}" -> Outside target role keywords`, "info");
        return;
      }
    }

    if (config.filterExperience) {
      const expEval = evaluateJobExperience(title, criteria, description);
      if (!expEval.eligible) {
        if (stats) {
          stats.skipped++;
          updateStats(stats);
        }
        log(`❌ Skipped: "${title}" -> ${expEval.reason}`, "warn");
        return;
      }
    }

    if (isAlreadyAppliedInRightPane()) {
      log(`✅ Already Applied previously: "${title}" at ${company}`, "info");
      if (stats) { stats.saved++; updateStats(stats); }
      safeSendMessage({
        type: "SAVE_OPPORTUNITY",
        opportunity: { id: `li-${jobId}`, title, company, location, url: jobUrl, easyApply: true, status: "APPLIED", experienceVerdict: "Already Applied", timestamp: Date.now() }
      });
      return;
    }

    log(`✅ Eligible: "${title}" at ${company}`, "success");

    // Wait briefly for right-pane CTA button (Easy Apply / External Apply) to mount in React
    let easyApplyBtn = findEasyApplyButton();
    let externalUrl = easyApplyBtn ? "" : findExternalApplyUrl();
    if (!easyApplyBtn && !externalUrl) {
      for (let w = 0; w < 4 && !isCancelled(runId); w++) {
        if (!(await cancellableSleep(280, runId))) return;
        if (isAlreadyAppliedInRightPane()) {
          log(`✅ Already Applied previously: "${title}" at ${company}`, "info");
          if (stats) { stats.saved++; updateStats(stats); }
          safeSendMessage({
            type: "SAVE_OPPORTUNITY",
            opportunity: { id: `li-${jobId}`, title, company, location, url: jobUrl, easyApply: true, status: "APPLIED", experienceVerdict: "Already Applied", timestamp: Date.now() }
          });
          return;
        }
        easyApplyBtn = findEasyApplyButton();
        externalUrl = easyApplyBtn ? "" : findExternalApplyUrl();
        if (easyApplyBtn || externalUrl) break;
      }
    }
    if (isCancelled(runId)) return;

    const profileMatch = evaluateProfileMatch(title, criteria, description);
    let finalStatus = "OPPORTUNITY";

    if (easyApplyBtn) {
      log(`⚡ Easy Apply found for "${title}"! Initiating...`, "info");
      const applyRes = await handleLinkedInEasyApplyModal(config, userProfile, qaMemory, title, company, log, isBatchMode, false, description, runId);
      if (applyRes.status === "ABORTED" || isCancelled(runId)) return;
      if (applyRes.status === "APPLIED") {
        if (stats) stats.applied++;
        finalStatus = "APPLIED";
        log(`🎉 Verified & Submitted Easy Apply for "${title}" at ${company}!`, "success");
      } else if (applyRes.status === "REVIEW_READY") {
        log(`⏸️ Paused at Review step for "${title}". Unknown required answers need your input.`, "warn");
        finalStatus = "REVIEW_READY";
      } else {
        log(`ℹ️ Saved "${title}" as opportunity (${applyRes.reason || "needs manual review"}).`, "info");
      }
    } else if (profileMatch.isSpecialMention) {
      log(`🌟 SPECIAL MENTION (${profileMatch.matchScore}% Match - ${profileMatch.matchedSkills.join(", ")}): "${title}" at ${company}!`, "success");
    } else {
      log(`📌 External Apply: Saved "${title}" at ${company} to dashboard.`, "info");
    }

    if (isCancelled(runId)) return;
    // Only count as "saved" when we did NOT successfully apply AND not pending review
    if (finalStatus !== "APPLIED" && finalStatus !== "REVIEW_READY" && stats) { stats.saved++; updateStats(stats); }

    safeSendMessage({
      type: "SAVE_OPPORTUNITY",
      opportunity: {
        id: `li-${jobId}`,
        title,
        company,
        location,
        description,
        url: externalUrl || jobUrl,
        easyApply: Boolean(easyApplyBtn),
        status: finalStatus,
        specialMention: profileMatch.isSpecialMention,
        matchScore: profileMatch.matchScore,
        matchedSkills: profileMatch.matchedSkills,
        experienceVerdict: config.filterExperience ? "Eligible (0-1 yrs)" : "Direct View",
        dateAdded: new Date().toLocaleDateString("en-US", { day: "numeric", month: "short", year: "numeric" }),
        timestamp: Date.now()
      }
    });
  }

  function findNextPageButton() {
    const classic = queryAllDeep(
      'button[aria-label="View next page"], button[aria-label="Next"], button.artdeco-pagination__button--next, button[aria-label*="Next page" i], button[data-testid*="next" i], a[data-testid*="next" i], li.artdeco-pagination__indicator--number.active + li button, li.artdeco-pagination__indicator--number.active + li a'
    ).find((b) => isVisible(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && !b.closest('[role="dialog"], header, nav'));
    if (classic) return classic;

    // Numbered [aria-current="true" / "page"] active page -> next sibling link/button
    for (const cur of queryAllDeep('[aria-current="page"], [aria-current="true"]')) {
      const nextSib = cur.closest("li")?.nextElementSibling?.querySelector("button, a") || cur.nextElementSibling;
      if (nextSib && isVisible(nextSib) && !nextSib.disabled && /^\d+$/.test((nextSib.innerText || "").trim())) {
        return nextSib;
      }
    }

    const twoPane = window.innerWidth >= 700 && Boolean(findLeftListContainer());
    for (const el of queryAllDeep('button, a[role="button"], a')) {
      if (!isVisible(el) || el.disabled || el.getAttribute("aria-disabled") === "true") continue;
      if (el.closest('[role="dialog"], header, nav, #job-details')) continue;
      const txt = (el.innerText || "").replace(/\s+/g, " ").trim();
      const aria = (el.getAttribute("aria-label") || "").replace(/\s+/g, " ").trim();
      if (/^(next|next\s*[>›»])$/i.test(txt) || /^(next|next\s*page|view\s*next(\s*page)?)$/i.test(aria)) {
        if (!twoPane || el.getBoundingClientRect().left < window.innerWidth * 0.88) return el;
      }
    }
    return null;
  }

  function findShowMoreJobsButton() {
    for (const b of queryAllDeep('button, a[role="button"]')) {
      if (!isVisible(b) || b.disabled || b.closest('[role="dialog"], header, nav')) continue;
      const t = (b.innerText || b.getAttribute("aria-label") || "").trim();
      if (/^(see|show|load)\s+more(\s+jobs)?$/i.test(t)) return b;
    }
    return null;
  }

  function beginRun() {
    cancelActiveRuns();
    activeRunId = currentRunId;
    return activeRunId;
  }

  async function waitForLinkedInCards(maxWaitMs = 6000, runId = null) {
    const start = Date.now();
    while (Date.now() - start < maxWaitMs && !isCancelled(runId)) {
      dismissForeignModals();
      const cards = findLinkedInJobCards();
      if (cards.length > 0) return cards;
      if (isSingleJobView()) return [{ isSingleJob: true }];
      if (Date.now() - start > 900) {
        const listContainer = findLeftListContainer();
        if (listContainer) listContainer.scrollBy({ top: 180, behavior: "smooth" });
        else window.scrollBy({ top: 180, behavior: "smooth" });
      }
      if (!(await cancellableSleep(400, runId))) break;
    }
    return isCancelled(runId) ? [] : findLinkedInJobCards();
  }

  async function runLinkedInBatch(config, userProfile, qaMemory) {
    const myRunId = beginRun();

    const log = (text, level = "info") => {
      if (!isCancelled(myRunId)) safeSendMessage({ type: "LINKEDIN_LOG", data: { text, level } });
    };
    const updateStats = (stats) => {
      if (!isCancelled(myRunId)) safeSendMessage({ type: "LINKEDIN_STATS", data: stats });
    };
    const stats = { scanned: 0, skipped: 0, applied: 0, saved: 0 };
    updateStats(stats);

    try {
      if (!window.location.hostname.includes("linkedin.com") || !window.location.pathname.includes("/jobs")) {
        log("⚠️ Please open LinkedIn Jobs (linkedin.com/jobs) first!", "warn");
        return;
      }
      log("🚀 Starting Dedicated LinkedIn Auto-Apply...", "info");
      dismissForeignModals();
      if (!isSingleJobView() && findActiveEasyApplyContainer()) {
        await closeAndDiscardEasyApplyModal(myRunId);
      }
      if (isCancelled(myRunId)) return;
      log(config.filterExperience ? "🛡️ Filter: Skipping 2+ yrs / Senior / Lead (0-1 yrs only)" : "ℹ️ Filter: Processing all levels", "info");

      const processedJobIds = new Set();
      const maxJobs = config.maxJobs || 30;
      const delay = parseInt(config.delay, 10) || 2500;

      const initialCards = await waitForLinkedInCards(6000, myRunId);
      if (isCancelled(myRunId)) return;
      if (initialCards.length === 0) {
        log("⚠️ No job cards detected. Click '🔍 Test Page Scan' or refresh LinkedIn (F5).", "warn");
        return;
      }
      if (initialCards.length === 1 && initialCards[0].isSingleJob) {
        stats.scanned = 1;
        updateStats(stats);
        const curId = (window.location.href.match(/(?:\/jobs\/view\/|currentJobId=)(\d+)/) || [])[1] || `${Date.now()}`;
        await processOpenedLinkedInJob({ config, userProfile, qaMemory, jobId: curId, jobUrl: getCanonicalLinkedInJobUrl(curId, null), card: null, stats, log, updateStats, isBatchMode: true, runId: myRunId });
        return;
      }

      log(`📋 Detected ${initialCards.length} initial job card(s) on this page.`, "info");
      let pageTurns = 0;

      const findAllScrollContainers = (sampleCard) => {
        const seen = new Set();
        const result = [];
        const addIfScrollable = (el) => {
          if (!el || seen.has(el)) return;
          seen.add(el);
          if (el.scrollHeight > el.clientHeight + 20) result.push(el);
        };
        let cur = sampleCard?.parentElement;
        while (cur) {
          addIfScrollable(cur);
          cur = cur.parentElement;
        }
        const root = findLeftListContainer();
        if (root) {
          addIfScrollable(root);
          root.querySelectorAll("div, ul").forEach((child) => addIfScrollable(child));
        }
        if (document.scrollingElement) addIfScrollable(document.scrollingElement);
        return result;
      };

      while (stats.scanned < maxJobs && !isCancelled(myRunId)) {
        const cards = findLinkedInJobCards();
        if (cards.length === 0) break;
        let foundNewCard = false;

        for (let i = 0; i < cards.length && stats.scanned < maxJobs && !isCancelled(myRunId); i++) {
          dismissForeignModals();
          const card = cards[i];
          if (isNonJobElement(card) || isInRightDetailPane(card)) continue;

          const jobId = getCardJobId(card);
          if (!jobId || processedJobIds.has(jobId)) continue;
          processedJobIds.add(jobId);

          const prevSig = getRightPaneSignature();
          if (!triggerJobCardClick(card)) continue;

          let paneUpdated = await waitForRightPaneUpdate(prevSig, card, delay, myRunId);
          if (isCancelled(myRunId)) break;
          if (!paneUpdated && !isInRightDetailPane(card)) {
            triggerJobCardClick(card);
            paneUpdated = await waitForRightPaneUpdate(prevSig, card, 950, myRunId);
          }
          if (isCancelled(myRunId)) break;

          const curSig = getRightPaneSignature();
          const urlHasCardId = Boolean(/^\d{6,}$/.test(jobId) && window.location.href.includes(jobId));
          if (!paneUpdated && !urlHasCardId && curSig === prevSig && stats.scanned > 0) {
            continue;
          }

          foundNewCard = true;
          stats.scanned++;
          updateStats(stats);

          await processOpenedLinkedInJob({ config, userProfile, qaMemory, jobId, jobUrl: getCanonicalLinkedInJobUrl(jobId, card), card, stats, log, updateStats, isBatchMode: true, runId: myRunId });
          if (!(await cancellableSleep(600, myRunId))) break;
        }

        if (!foundNewCard && !isCancelled(myRunId)) {
          const scrollContainers = findAllScrollContainers(cards[cards.length - 1]);
          let hydratedNew = false;
          let stalledScrolls = 0;

          // Scroll all viable scrollable containers (up to 12 steps) to hydrate every card on the page
          for (let scrollTry = 0; scrollTry < 12 && !hydratedNew && !isCancelled(myRunId); scrollTry++) {
            const curCards = findLinkedInJobCards();
            const lastCard = curCards[curCards.length - 1];
            const prevTops = scrollContainers.map((s) => s.scrollTop);
            if (lastCard) {
              try { lastCard.scrollIntoView({ behavior: "instant", block: "start" }); } catch (e) {}
            }
            for (const sc of scrollContainers) {
              try { sc.scrollBy({ top: 520, behavior: "instant" }); } catch (e) {}
            }
            window.scrollBy({ top: 520, behavior: "instant" });

            const showMore = findShowMoreJobsButton();
            if (showMore) {
              dispatchClickSequence(showMore);
              if (!(await cancellableSleep(1200, myRunId))) break;
            }
            if (!(await cancellableSleep(850, myRunId))) break;

            const refreshedCards = findLinkedInJobCards();
            hydratedNew = refreshedCards.some((c) => {
              const id = getCardJobId(c);
              return id && !processedJobIds.has(id);
            });
            const anyMoved = scrollContainers.some((sc, idx) => Math.abs(sc.scrollTop - prevTops[idx]) > 4);
            if (!hydratedNew && !anyMoved) {
              stalledScrolls++;
              if (stalledScrolls >= 2) break;
            } else {
              stalledScrolls = 0;
            }
          }
          if (isCancelled(myRunId)) break;

          if (hydratedNew) {
            log(`📜 Scrolled list -> loaded more cards (${findLinkedInJobCards().length} visible now).`, "info");
            continue;
          }

          const nextBtn = findNextPageButton();
          if (nextBtn && pageTurns < 15) {
            pageTurns++;
            log(`➡️ Moving to page ${pageTurns + 1} of search results...`, "info");
            nextBtn.scrollIntoView({ behavior: "smooth", block: "center" });
            dispatchClickSequence(nextBtn);
            if (!(await cancellableSleep(2800, myRunId))) break;
            for (const sc of findAllScrollContainers(findLinkedInJobCards()[0])) {
              try { sc.scrollTop = 0; } catch (e) {}
            }
            continue;
          } else {
            log("🏁 Batch complete! Reached end of search results.", "success");
            break;
          }
        }
      }
      if (!isCancelled(myRunId)) {
        log(`🏁 Summary — Scanned: ${stats.scanned} | Skipped: ${stats.skipped} | Applied: ${stats.applied} | Saved: ${stats.saved}`, "success");
      }
    } catch (err) {
      if (!isCancelled(myRunId)) log(`Execution error: ${err.message}`, "error");
    } finally {
      if (activeRunId === myRunId) activeRunId = 0;
      if (currentRunId === myRunId) {
        safeSendMessage({ type: "LINKEDIN_FINISHED", runId: myRunId });
      }
    }
  }

  async function applyToCurrentJob(config, userProfile, qaMemory) {
    const myRunId = beginRun();
    const log = (text, level = "info") => {
      if (!isCancelled(myRunId)) safeSendMessage({ type: "LINKEDIN_LOG", data: { text, level } });
    };

    try {
      dismissForeignModals();
      const curId = (window.location.href.match(/(?:\/jobs\/view\/|currentJobId=)(\d+)/) || [])[1] || `${Date.now()}`;
      await processOpenedLinkedInJob({
        config: { ...config, enableRoleFilter: false },
        userProfile,
        qaMemory,
        jobId: curId,
        jobUrl: getCanonicalLinkedInJobUrl(curId, null),
        card: null,
        stats: null,
        log,
        updateStats: null,
        isBatchMode: false,
        runId: myRunId
      });
    } catch (err) {
      if (!isCancelled(myRunId)) log(`Error applying to current job: ${err.message}`, "error");
    } finally {
      if (activeRunId === myRunId) activeRunId = 0;
      if (currentRunId === myRunId) {
        safeSendMessage({ type: "LINKEDIN_FINISHED", runId: myRunId });
      }
    }
  }

  function diagnosePage() {
    const listRoot = findLeftListContainer();
    const rightRoot = getRightPaneRoot();
    const scan = findLinkedInJobCards(true);
    const cards = scan.merged || [];
    const details = extractRightPaneDetails(null);
    const eaBtn = findEasyApplyButton();
    const modalInfo = findActiveEasyApplyContainer();
    const nextBtn = findNextPageButton();
    return {
      url: window.location.href,
      twoPane: isLinkedInTwoPaneSearch(),
      listRootFound: Boolean(listRoot),
      listScrollable: listRoot ? `${listRoot.scrollHeight}/${listRoot.clientHeight}` : "none",
      cardCount: cards.length,
      tierCounts: scan.counts || {},
      nextPageFound: Boolean(nextBtn),
      rightPaneFound: Boolean(rightRoot),
      title: details.title,
      company: details.company,
      easyApplyFound: Boolean(eaBtn),
      easyApplyBtnTag: eaBtn ? eaBtn.tagName : "",
      easyApplyBtnText: eaBtn ? (eaBtn.innerText || eaBtn.getAttribute("aria-label") || "").trim().slice(0, 45) : "",
      easyApplyInShadow: eaBtn ? isInShadowDom(eaBtn) : false,
      modalOpen: Boolean(modalInfo),
      modalType: modalInfo ? modalInfo.type : "",
      modalFieldsCount: modalInfo ? queryAllDeep("input, select, textarea", modalInfo.el).length : 0
    };
  }

  chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.type === "EXECUTE_LINKEDIN_BATCH") {
      runLinkedInBatch(request.payload.config, request.payload.userProfile, request.payload.qaMemory);
      sendResponse({ started: true, runId: activeRunId });
      return false;
    }
    if (request.type === "EXECUTE_APPLY_CURRENT_JOB") {
      applyToCurrentJob(request.payload.config, request.payload.userProfile, request.payload.qaMemory);
      sendResponse({ started: true, runId: activeRunId });
      return false;
    }
    if (request.type === "ABORT_LINKEDIN_BATCH") {
      cancelActiveRuns();
      sendResponse({ aborted: true });
      return false;
    }
    if (request.type === "PING_LINKEDIN_STATE") {
      sendResponse({ active: activeRunId !== 0 && !isCancelled(activeRunId), runId: activeRunId });
      return false;
    }
    if (request.type === "DIAGNOSE_LINKEDIN_PAGE") {
      sendResponse(diagnosePage());
      return false;
    }
    if (request.type === "EXECUTE_MODAL_IN_FRAME") {
      const p = request.payload || {};
      const myRunId = beginRun();
      const log = (text, level = "info") => {
        if (!isCancelled(myRunId)) safeSendMessage({ type: "LINKEDIN_LOG", data: { text, level } });
      };
      handleLinkedInEasyApplyModal(p.config || {}, p.userProfile || {}, p.qaMemory || [], p.jobTitle || "", p.company || "", log, Boolean(p.isBatchMode), true, p.description || "", myRunId)
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ status: "OPPORTUNITY", reason: err.message }))
        .finally(() => {
          if (activeRunId === myRunId) activeRunId = 0;
        });
      return true;
    }
  });
})();
