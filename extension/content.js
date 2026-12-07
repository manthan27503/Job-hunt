// content.js - harvest LinkedIn Recommended / Top job picks from the logged-in
// page. The extension never decides what is legitimate: it only extracts what
// is visible. updater/sync_jobs.py filters, scores and injects the report.
//
// Design notes:
//   * Two-pane LinkedIn updates the right pane when a card is clicked. We click
//     the card, wait for the detail pane title to change, then read the pane.
//   * If the pane does not update, we fall back to the card text and mark the
//     description empty rather than risk saving the previous job's details.
//   * Human-like delays are intentional. Scrolling and clicking faster than a
//     person is the quickest way to get the account restricted.

(function () {
  if (window.__JOBHUNT_LI_HARVESTER__) return;
  window.__JOBHUNT_LI_HARVESTER__ = true;

  const DEFAULT_STATE = {
    running: false,
    phase: "idle",
    scanned: 0,
    totalCards: 0,
    jobsFound: 0,
    kept: 0,
    easyApply: 0,
    added: 0,
    duplicates: 0,
    rejected: 0,
    current: "",
    startedAt: "",
    finishedAt: "",
    updatedAt: "",
    pageUrl: "",
    error: "",
    syncError: "",
    results: [],
    lastSync: null
  };

  const DEFAULT_OPTIONS = {
    maxJobs: 25,
    minDelay: 1200,
    maxDelay: 2800,
    autoSync: true,
    dryRun: false
  };

  let scanState = { ...DEFAULT_STATE };
  let running = false;
  let cancelRequested = false;
  let saveChain = Promise.resolve();

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
  const rand = (min, max) => Math.floor(Math.random() * (Math.max(min, max) - Math.min(min, max) + 1)) + Math.min(min, max);
  const clean = (value) => String(value || "").replace(/\s+/g, " ").trim();
  const norm = (value) => clean(value).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const nowIso = () => new Date().toISOString();
  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    const style = window.getComputedStyle(el);
    return style.display !== "none" && style.visibility !== "hidden" && style.opacity !== "0";
  };

  function absUrl(href) {
    if (!href) return "";
    try {
      return new URL(href, location.origin).href;
    } catch (e) {
      return "";
    }
  }

  function currentPageJobId() {
    const m = location.href.match(/\/jobs\/view\/(\d{6,})/) || location.href.match(/[?&]currentJobId=(\d{6,})/);
    return m ? m[1] : "";
  }

  function queryFirst(scope, selectors) {
    if (!scope) return null;
    for (const selector of selectors) {
      let nodes = [];
      try {
        nodes = scope.querySelectorAll(selector);
      } catch (e) {
        continue;
      }
      for (const node of nodes) {
        if (isVisible(node) && clean(node.innerText || node.textContent)) return node;
      }
    }
    return null;
  }

  function firstText(scope, selectors) {
    const node = queryFirst(scope, selectors);
    return node ? clean(node.innerText || node.textContent) : "";
  }

  function saveState(patch) {
    Object.assign(scanState, patch || {});
    scanState.updatedAt = nowIso();
    const snapshot = { ...scanState, results: Array.isArray(scanState.results) ? scanState.results.slice(0, 60) : [] };
    saveChain = saveChain.then(async () => {
      try {
        await chrome.storage.local.set({ liScanState: snapshot });
      } catch (e) {}
      try {
        chrome.runtime.sendMessage({ type: "SCAN_PROGRESS", state: snapshot }, () => {
          try { void chrome.runtime.lastError; } catch (e) {}
        });
      } catch (e) {}
    });
    return saveChain;
  }

  // -------------------------------------------------------------------------
  // Page structure
  // -------------------------------------------------------------------------

  function findListRoot() {
    const direct = [
      ".jobs-search-results-list",
      ".scaffold-layout__list",
      "ul.scaffold-layout__list-container",
      ".jobs-search-results-list__list",
      "div[data-results-list-top-scroll-sentinel]"
    ];
    for (const selector of direct) {
      const node = document.querySelector(selector);
      if (!node || !isVisible(node)) continue;
      return node.closest(".jobs-search-results-list, .scaffold-layout__list") || node.parentElement || node;
    }

    // 2026 obfuscated UI: choose the tallest scrollable column on the left.
    let best = null;
    let bestScore = 0;
    for (const el of document.querySelectorAll("div, ul, section, main")) {
      if (!isVisible(el) || el.closest('header, nav, [role="dialog"]')) continue;
      const rect = el.getBoundingClientRect();
      if (rect.left > window.innerWidth * 0.48 || rect.width < 240 || rect.height < 280) continue;
      const style = window.getComputedStyle(el);
      const scrollable = /(auto|scroll|overlay)/i.test(style.overflowY || "") || el.scrollHeight > el.clientHeight + 80;
      if (!scrollable) continue;
      const cards = el.querySelectorAll(
        "[data-occludable-job-id], .job-card-container, li.scaffold-layout__list-item, li.jobs-search-results-list__list-item"
      ).length;
      if (!cards) continue;
      const score = cards * 100 + Math.min(Math.floor(el.scrollHeight / 100), 100);
      if (score > bestScore) {
        bestScore = score;
        best = el;
      }
    }
    return best;
  }

  function getCardId(card) {
    if (!card) return "";
    const raw =
      card.getAttribute("data-occludable-job-id") ||
      card.getAttribute("data-job-id") ||
      card.getAttribute("data-entity-urn") ||
      "";
    let m = raw.match(/(\d{6,})/);
    if (m) return m[1];

    const link = card.matches && card.matches('a[href*="/jobs/view/"], a[href*="currentJobId="]')
      ? card
      : card.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="]');
    if (link) {
      const href = link.getAttribute("href") || "";
      m = href.match(/\/jobs\/view\/(\d{6,})/) || href.match(/[?&]currentJobId=(\d{6,})/);
      if (m) return m[1];
    }

    const urnNode = card.querySelector("[data-entity-urn]");
    const urn = urnNode ? urnNode.getAttribute("data-entity-urn") || "" : "";
    m = urn.match(/(\d{6,})/);
    return m ? m[1] : "";
  }

  function cardKey(card) {
    const id = getCardId(card);
    if (id) return "id:" + id;
    return "txt:" + norm(card.innerText || "").slice(0, 160);
  }

  function collectCards() {
    const scope = findListRoot() || document.body || document;
    const selectors = [
      "li[data-occludable-job-id]",
      "div.job-card-container",
      "li.scaffold-layout__list-item",
      "li.jobs-search-results-list__list-item",
      "div[data-job-id]",
      "div.job-card-list",
      "a.job-card-list__title",
      "a.job-card-container__link",
      "a[href*='/jobs/view/']",
      "a[href*='currentJobId=']"
    ];
    const raw = [];
    for (const selector of selectors) {
      let nodes = [];
      try {
        nodes = scope.querySelectorAll(selector);
      } catch (e) {
        continue;
      }
      for (const node of nodes) {
        if (!isVisible(node)) continue;
        if (node.closest('header, nav, [role="navigation"], [role="dialog"]')) continue;
        const href = node.getAttribute("href") || "";
        if (href && /\/(company|in|school|feed|learning|premium)\//i.test(href)) continue;
        const hasJobLink = Boolean(
          node.matches('a[href*="/jobs/view/"], a[href*="currentJobId="]') ||
          node.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="]')
        );
        if (!hasJobLink) continue;
        const txt = clean(node.innerText || node.textContent);
        if (txt.length < 8) continue;
        raw.push(node);
      }
    }

    // Prefer the smallest card container when selectors return nested nodes.
    const unique = [];
    const seen = new Set();
    for (const node of raw) {
      const key = cardKey(node);
      if (!key || seen.has(key)) continue;
      if (unique.some((other) => other === node || other.contains(node) || node.contains(other))) continue;
      seen.add(key);
      unique.push(node);
    }
    unique.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
    return unique;
  }

  function getDetailRoot() {
    const selectors = [
      ".jobs-search__job-details--container",
      ".jobs-search__job-details",
      ".scaffold-layout__detail",
      ".job-details-jobs-unified-top-card",
      ".jobs-details__main-content",
      "#job-details",
      "[data-view-name*='job-detail']"
    ];
    for (const selector of selectors) {
      const node = document.querySelector(selector);
      if (node && isVisible(node)) return node;
    }
    return null;
  }

  function topCard(root) {
    if (!root) return null;
    const direct =
      root.querySelector(".job-details-jobs-unified-top-card") ||
      root.querySelector(".jobs-unified-top-card") ||
      root.querySelector(".job-details-jobs-unified-top-card__content--two-pane");
    if (direct) return direct;
    // Fallback for the 2026 obfuscated UI: climb from the h1 until the
    // container also holds the company link, so we never read a similar-job
    // card from elsewhere in the pane.
    const titleNode = root.querySelector("h1, .job-details-jobs-unified-top-card__job-title, .jobs-unified-top-card__job-title");
    let cursor = titleNode;
    for (let i = 0; i < 7 && cursor && cursor !== root; i++) {
      if (cursor.querySelector && cursor.querySelector("a[href*='/company/']")) return cursor;
      cursor = cursor.parentElement;
    }
    return titleNode ? titleNode.parentElement || root : root;
  }

  function detailTitle(root) {
    if (!root) return "";
    return firstText(root, [
      ".job-details-jobs-unified-top-card__job-title h1",
      ".job-details-jobs-unified-top-card__job-title",
      ".jobs-unified-top-card__job-title",
      "h1.t-24",
      "h1",
      "h2"
    ]);
  }

  function cardTitle(card) {
    return firstText(card, [
      ".job-card-list__title",
      ".job-card-container__link",
      ".artdeco-entity-lockup__title",
      "a[href*='/jobs/view/']",
      "a[href*='currentJobId=']",
      "h3",
      "h4",
      "strong"
    ]);
  }

  function cardCompany(card) {
    return firstText(card, [
      ".job-card-container__primary-description",
      ".job-card-container__company-name",
      ".artdeco-entity-lockup__subtitle",
      "h4"
    ]);
  }

  function cardFallback(card) {
    const lines = String(card.innerText || "")
      .split(/\n+/)
      .map(clean)
      .filter(Boolean);
    const noise = /^(easy apply|apply|save|saved|promoted|verified|actively recruiting|be an early applicant|viewed|applied|job|jobs|new)$/i;
    const title = cardTitle(card) || lines.find((line) => !noise.test(line)) || "";
    const company =
      cardCompany(card) ||
      lines.find(
        (line, index) =>
          index > 0 &&
          line !== title &&
          !noise.test(line) &&
          !/\bago\b|applicants?|employees?|followers?|,\s*[A-Z]{2}\b|India|Remote|Hybrid|On-site|Bengaluru|Bangalore|Mumbai|Pune|Delhi|Noida|Gurgaon|Hyderabad|Chennai/i.test(line)
      ) ||
      "";
    const location =
      lines.find((line) =>
        /,\s*[A-Z]{2}\b|India|Remote|Hybrid|On-site|Bengaluru|Bangalore|Mumbai|Pune|Delhi|Noida|Gurgaon|Gurugram|Hyderabad|Chennai|Kolkata|Ahmedabad|Jaipur/i.test(line)
      ) || "";
    const posted = lines.find((line) => /\b(?:just now|today|\d+\s+(?:minute|hour|day|week|month)s?\s+ago)\b/i.test(line)) || "";
    return { title, company, location, posted };
  }

  function clickCard(card) {
    if (!card) return false;
    card.scrollIntoView({ behavior: "instant", block: "center" });
    const link = card.matches('a[href*="/jobs/view/"], a[href*="currentJobId="]')
      ? card
      : card.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="]');
    const clickable =
      link ||
      card.querySelector(".job-card-container, .job-card-list__entity-lockup, [role='button']") ||
      card;
    if (!clickable) return false;

    const preventHardNav = (event) => {
      if (!event.defaultPrevented) event.preventDefault();
    };
    window.addEventListener("click", preventHardNav, false);
    try {
      const view = window;
      clickable.focus?.({ preventScroll: true });
      clickable.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, view }));
      clickable.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view }));
      clickable.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, view }));
      clickable.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, view }));
      clickable.click();
    } finally {
      setTimeout(() => window.removeEventListener("click", preventHardNav, false), 350);
    }
    return true;
  }

  async function waitForDetail(card, timeoutMs = 6500) {
    const id = getCardId(card);
    const fallback = cardFallback(card);
    const fallbackNorm = norm(fallback.title).slice(0, 24);
    const start = Date.now();
    let root = getDetailRoot();
    let title = detailTitle(topCard(root));
    while (Date.now() - start < timeoutMs) {
      root = getDetailRoot();
      title = detailTitle(topCard(root));
      const urlId = currentPageJobId();
      const titleNorm = norm(title);
      const titleMatches =
        Boolean(titleNorm && fallbackNorm) &&
        (titleNorm.includes(fallbackNorm) || fallbackNorm.includes(titleNorm.slice(0, 24)));
      if (root && title && (titleMatches || (id && urlId === id))) return root;
      await sleep(220);
    }
    return getDetailRoot();
  }

  function companyVerified(top) {
    if (!top) return false;
    const companyNode = queryFirst(top, [
      ".job-details-jobs-unified-top-card__company-name",
      ".jobs-unified-top-card__company-name"
    ]);
    const holder = (companyNode && (companyNode.closest("div, span") || companyNode)) || top;
    if (holder.querySelector && holder.querySelector('svg[aria-label*="Verified" i], [aria-label*="Verified" i]')) return true;
    return /verified/i.test(holder.getAttribute?.("aria-label") || "");
  }

  function detectApply(root, card) {
    const scope = root || document;
    const nodes = Array.from(scope.querySelectorAll("button, a")).filter(
      (el) => isVisible(el) && !el.closest('header, nav, [role="navigation"]')
    );
    for (const el of nodes) {
      const label = `${clean(el.innerText)} ${el.getAttribute("aria-label") || ""}`;
      if (/\beasy apply\b/i.test(label)) {
        return { easy: true, externalUrl: "" };
      }
    }
    for (const el of nodes) {
      const text = clean(el.innerText);
      const aria = el.getAttribute("aria-label") || "";
      if (/^apply$/i.test(text) || /^apply to\b/i.test(aria) || /^apply for\b/i.test(aria)) {
        const href = el.tagName === "A" ? absUrl(el.getAttribute("href")) : "";
        const external = href && !/linkedin\.com/i.test(href) ? href.split("?")[0] : "";
        return { easy: false, externalUrl: external };
      }
    }
    const externalLink = Array.from(scope.querySelectorAll("a[href]")).find((el) => {
      if (!isVisible(el)) return false;
      const label = clean(el.innerText);
      const href = absUrl(el.getAttribute("href"));
      return /apply on company|company website|apply externally/i.test(label) && href && !/linkedin\.com/i.test(href);
    });
    if (externalLink) {
      return { easy: false, externalUrl: absUrl(externalLink.getAttribute("href")).split("?")[0] };
    }
    if (card && /\beasy apply\b/i.test(card.innerText || "")) {
      return { easy: true, externalUrl: "" };
    }
    return { easy: false, externalUrl: "" };
  }

  function parseDescription(root) {
    if (!root) return "";
    const node = queryFirst(root, [
      "#job-details",
      ".jobs-description-content__text",
      ".jobs-description__content",
      ".jobs-box__html-content",
      "[class*='jobs-description']",
      "article"
    ]);
    if (!node) return "";
    let value = String(node.innerText || "").replace(/\r\n/g, "\n");
    value = value.replace(/^\s*(about the job|job description|description)\s*/i, "");
    value = value.replace(/\n{3,}/g, "\n\n").trim();
    return value.slice(0, 6000);
  }

  function parseIndustry(topText, root) {
    const rx = /(software development|information technology|it services|internet|financial services|banking|investment banking|insurance|management consulting|consulting|accounting|e-learning|education management|higher education|professional training|staffing and recruiting|human resources|marketing and advertising|advertising services|media and telecommunications|telecommunications|manufacturing|automotive|retail|consumer goods|healthcare|hospital|pharmaceuticals|biotechnology|medical devices|logistics and supply chain|transportation|real estate|construction|energy|oil and gas|renewables|hospitality|travel|airlines|legal services|government administration|non-profit|research|analytics|business consulting)/i;
    const segments = String(topText || "")
      .split(/[·•|\n]/)
      .map(clean)
      .filter(Boolean);
    for (const segment of segments) {
      if (rx.test(segment) && !/employees?|followers?|ago|applicants?/i.test(segment)) return segment.slice(0, 150);
    }
    if (root) {
      for (const dt of root.querySelectorAll("dt, .job-details-jobs-unified-top-card__job-insight")) {
        if (/industry/i.test(dt.innerText || "")) {
          const dd = dt.nextElementSibling;
          if (dd) return clean(dd.innerText).slice(0, 150);
        }
      }
    }
    return "";
  }

  function parseCounts(textValue) {
    const text = String(textValue || "");
    const employees = text.match(/([\d,]{2,})\s*\+?\s*employees/i);
    const followers = text.match(/([\d.,]+\s*[KMB]?)\s*followers/i);
    return {
      employee_count: employees ? employees[0] : "",
      followers: followers ? followers[0] : ""
    };
  }

  function parseDetail(root, card) {
    const fallback = cardFallback(card);
    const top = topCard(root) || root;
    const topText = top ? String(top.innerText || "") : "";
    const rootText = root ? String(root.innerText || "") : "";
    const urlId = currentPageJobId();
    const cardId = getCardId(card);
    const trustedPane = Boolean(root && cardId && urlId === cardId);

    let title = root ? firstText(top, [
      ".job-details-jobs-unified-top-card__job-title h1",
      ".job-details-jobs-unified-top-card__job-title",
      ".jobs-unified-top-card__job-title",
      "h1.t-24",
      "h1",
      "h2"
    ]) : "";
    let company = root ? firstText(top, [
      ".job-details-jobs-unified-top-card__company-name a",
      ".jobs-unified-top-card__company-name a",
      ".job-details-jobs-unified-top-card__company-name",
      ".jobs-unified-top-card__company-name",
      "a[href*='/company/']"
    ]) : "";

    title = clean(title);
    company = clean(company.split("·")[0]);
    if (!title) title = fallback.title;
    if (!company) company = fallback.company;

    const titleNorm = norm(title).slice(0, 24);
    const fallbackNorm = norm(fallback.title).slice(0, 24);
    const titleMatches =
      Boolean(titleNorm && fallbackNorm) &&
      (titleNorm.includes(fallbackNorm) || fallbackNorm.includes(titleNorm));
    const paneUsable = Boolean(root && (trustedPane || titleMatches));

    let location = "";
    let posted = "";
    let applicants = "";
    let description = "";
    let industry = "";
    let counts = { employee_count: "", followers: "" };
    let verified = false;
    let apply = { easy: false, externalUrl: "" };

    if (paneUsable) {
      location = firstText(top, [
        ".job-details-jobs-unified-top-card__bullet",
        ".jobs-unified-top-card__bullet",
        ".job-details-jobs-unified-top-card__primary-description-container .tvm__text",
        ".jobs-unified-top-card__primary-description",
        "[class*='primary-description']"
      ]);
      posted = firstText(top, [
        ".job-details-jobs-unified-top-card__posted-date",
        ".jobs-unified-top-card__posted-date"
      ]);
      applicants = firstText(top, [
        ".job-details-jobs-unified-top-card__applicant-count",
        ".jobs-unified-top-card__applicant-count"
      ]);
      description = parseDescription(root);
      industry = parseIndustry(topText, root);
      counts = parseCounts(topText || rootText);
      verified = companyVerified(top);
      apply = detectApply(root, card);

      if (!location) {
        const m = topText.match(/([A-Z][A-Za-z .'-]+,\s*[A-Z][A-Za-z .'-]+(?:,\s*[A-Z][A-Za-z .'-]+)?)/);
        if (m) location = clean(m[1]);
      }
      if (!posted) {
        const m = topText.match(/\b(?:just now|today|\d+\s+(?:minute|hour|day|week|month)s?\s+ago)\b/i);
        if (m) posted = clean(m[0]);
      }
      if (!applicants) {
        const m = topText.match(/\b\d[\d,]*\s+(?:applicants?|people clicked apply)\b/i);
        if (m) applicants = clean(m[0]);
      }
    } else {
      location = fallback.location;
      posted = fallback.posted;
      apply = detectApply(null, card);
      verified =
        Boolean(card.querySelector && card.querySelector('svg[aria-label*="Verified" i], [aria-label*="Verified" i]')) ||
        /(^|\n)\s*verified\s*($|\n)/i.test(card.innerText || "");
    }

    if (!location) location = fallback.location;
    if (!posted) posted = fallback.posted;
    if (!description) description = "";

    const workModeMatch = `${location} ${topText}`.match(/\b(remote|hybrid|on[- ]?site)\b/i);
    const workMode = workModeMatch
      ? workModeMatch[1].toLowerCase().replace(/^on-?site$/, "On-site").replace(/^remote$/, "Remote").replace(/^hybrid$/, "Hybrid")
      : "";

    const companyAnchor = top ? top.querySelector("a[href*='/company/']") : null;
    const companyUrl = companyAnchor ? absUrl(companyAnchor.getAttribute("href")).split("?")[0] : "";

    const id = cardId || urlId;
    const canonical = id ? `https://www.linkedin.com/jobs/view/${id}/` : "";

    return {
      jobId: id,
      url: canonical,
      title: title.slice(0, 300),
      company: company.slice(0, 200),
      company_url: companyUrl,
      company_verified: verified,
      employee_count: counts.employee_count,
      followers: counts.followers,
      industry,
      location: location.slice(0, 250),
      work_mode: workMode,
      posted: posted.slice(0, 120),
      easy_apply: Boolean(apply.easy),
      external_apply_url: apply.externalUrl || "",
      description,
      applicants: applicants.slice(0, 80),
      fetched_at: nowIso()
    };
  }

  // -------------------------------------------------------------------------
  // Scan
  // -------------------------------------------------------------------------

  async function scrollStep() {
    const list = findListRoot();
    if (list && (list.scrollHeight > list.clientHeight + 60 || /(auto|scroll|overlay)/i.test(window.getComputedStyle(list).overflowY || ""))) {
      list.scrollTop = Math.min(list.scrollTop + Math.max(list.clientHeight * 0.9, 600), list.scrollHeight);
    } else {
      window.scrollBy(0, Math.max(window.innerHeight * 0.9, 600));
    }
    const cards = collectCards();
    if (cards.length) {
      cards[cards.length - 1].scrollIntoView({ behavior: "instant", block: "end" });
    }
    await sleep(rand(450, 850));
  }

  async function loadCards(maxJobs) {
    const target = Math.max(maxJobs * 2, 30);
    let stable = 0;
    let last = 0;
    const list = findListRoot();
    if (list && list.scrollHeight > list.clientHeight + 60) list.scrollTop = 0;
    await sleep(rand(500, 900));

    for (let round = 0; round < 26 && !cancelRequested; round++) {
      const cards = collectCards();
      await saveState({
        phase: "loading",
        totalCards: cards.length,
        current: `Loading cards (${cards.length} found)`
      });
      if (cards.length >= target) break;
      if (cards.length <= last) stable += 1;
      else stable = 0;
      if (stable >= 3) break;
      last = cards.length;
      await scrollStep();
    }
    return collectCards();
  }

  function payloadFor(jobs) {
    return {
      source: "linkedin_recommended",
      fetched_at: nowIso(),
      page_url: location.href,
      jobs
    };
  }

  async function syncPayload(payload, options) {
    const response = await chrome.runtime.sendMessage({
      type: "SYNC_JOBS",
      payload: { ...payload, dry_run: Boolean(options.dryRun) }
    });
    if (!response || !response.ok) {
      throw new Error((response && response.error) || "The local receiver refused the batch.");
    }
    return response.data || {};
  }

  function mergeSyncResult(data) {
    const results = Array.isArray(data.results) ? data.results : [];
    return {
      added: Number(data.added || 0),
      duplicates: Number(data.duplicates || 0),
      rejected: Number(data.rejected || 0),
      kept: Number(data.added || 0) + Number(data.duplicates || 0),
      results: results.slice(0, 60),
      lastSync: {
        at: nowIso(),
        dryRun: Boolean(data.dry_run),
        totalInStore: Number(data.total_in_store || 0),
        reportPath: data.report_path || "",
        reportsChanged: data.reports_changed || []
      }
    };
  }

  async function startScan(options) {
    if (running) return { ok: false, error: "A scan is already running in this tab." };
    if (!/linkedin\.com\/jobs\//i.test(location.href)) {
      return { ok: false, error: "Open LinkedIn Jobs first (Recommended or a jobs search page)." };
    }

    const opts = { ...DEFAULT_OPTIONS, ...(options || {}) };
    opts.maxJobs = Math.max(1, Math.min(100, Number(opts.maxJobs) || 25));
    opts.minDelay = Math.max(400, Math.min(15000, Number(opts.minDelay) || 1200));
    opts.maxDelay = Math.max(opts.minDelay, Math.min(20000, Number(opts.maxDelay) || 2800));

    running = true;
    cancelRequested = false;
    scanState = {
      ...DEFAULT_STATE,
      running: true,
      phase: "loading",
      startedAt: nowIso(),
      pageUrl: location.href
    };
    await saveState({});

    const jobs = [];
    const seen = new Set();
    try {
      const cards = await loadCards(opts.maxJobs);
      const selected = cards.slice(0, opts.maxJobs);
      await saveState({
        phase: "scanning",
        totalCards: cards.length,
        jobsFound: 0,
        current: `Reading ${selected.length} cards`
      });

      for (let i = 0; i < selected.length; i++) {
        if (cancelRequested) break;
        const card = selected[i];
        const fallback = cardFallback(card);
        await saveState({
          current: `Reading ${i + 1}/${selected.length}: ${fallback.title || "job"}`
        });

        let root = null;
        try {
          clickCard(card);
          root = await waitForDetail(card);
        } catch (e) {
          root = null;
        }

        let job = null;
        try {
          job = parseDetail(root, card);
        } catch (e) {
          job = null;
        }
        if (!job) {
          job = {
            jobId: getCardId(card),
            url: getCardId(card) ? `https://www.linkedin.com/jobs/view/${getCardId(card)}/` : "",
            title: fallback.title,
            company: fallback.company,
            location: fallback.location,
            posted: fallback.posted,
            easy_apply: /\beasy apply\b/i.test(card.innerText || ""),
            fetched_at: nowIso()
          };
        }

        const key = job.jobId ? `id:${job.jobId}` : `txt:${norm(job.company)}|${norm(job.title)}`;
        if ((job.title || job.company) && !seen.has(key)) {
          seen.add(key);
          jobs.push(job);
          if (job.easy_apply) scanState.easyApply += 1;
        }

        await saveState({
          scanned: i + 1,
          jobsFound: jobs.length,
          easyApply: scanState.easyApply,
          current: `Read ${i + 1}/${selected.length}: ${job.title || "job"}`
        });

        await sleep(rand(opts.minDelay, opts.maxDelay));
      }

      const payload = payloadFor(jobs);
      try {
        await chrome.storage.local.set({ liLastPayload: payload });
      } catch (e) {}

      if (cancelRequested) {
        await saveState({
          running: false,
          phase: "cancelled",
          finishedAt: nowIso(),
          jobsFound: jobs.length,
          error: "Stopped by you. The cards read so far are saved as the last scan."
        });
        running = false;
        return { ok: true, cancelled: true, state: scanState, payload };
      }

      if (!jobs.length) {
        await saveState({
          running: false,
          phase: "done",
          finishedAt: nowIso(),
          jobsFound: 0,
          error: "No job cards found. Open the Recommended tab, scroll once, then scan again."
        });
        running = false;
        return { ok: false, error: scanState.error, state: scanState, payload };
      }

      if (opts.autoSync) {
        await saveState({ phase: "syncing", current: `Sending ${jobs.length} jobs to the local receiver` });
        try {
          const data = await syncPayload(payload, opts);
          const merged = mergeSyncResult(data);
          await saveState({
            ...merged,
            phase: "done",
            running: false,
            finishedAt: nowIso(),
            jobsFound: jobs.length,
            current: merged.lastSync.dryRun
              ? `Dry run: ${merged.added} would be added`
              : `Added ${merged.added}, ${merged.duplicates} duplicate, ${merged.rejected} filtered`
          });
        } catch (e) {
          await saveState({
            phase: "done",
            running: false,
            finishedAt: nowIso(),
            jobsFound: jobs.length,
            syncError: String(e.message || e),
            current: "Scan finished but the sync failed"
          });
        }
      } else {
        await saveState({
          phase: "done",
          running: false,
          finishedAt: nowIso(),
          jobsFound: jobs.length,
          current: "Scan finished. Click Sync last scan to send it."
        });
      }

      running = false;
      return { ok: true, state: scanState, payload };
    } catch (e) {
      running = false;
      await saveState({
        running: false,
        phase: "error",
        finishedAt: nowIso(),
        error: String(e.message || e)
      });
      return { ok: false, error: String(e.message || e), state: scanState };
    }
  }

  async function syncLast(options) {
    const stored = await chrome.storage.local.get(["liLastPayload", "liScanState"]);
    const payload = stored.liLastPayload;
    if (!payload || !Array.isArray(payload.jobs) || !payload.jobs.length) {
      return { ok: false, error: "No saved scan yet. Run a scan first." };
    }
    const opts = { ...DEFAULT_OPTIONS, ...(options || {}) };
    await saveState({ phase: "syncing", current: `Sending ${payload.jobs.length} saved jobs` });
    try {
      const data = await syncPayload(payload, opts);
      const merged = mergeSyncResult(data);
      await saveState({
        ...merged,
        phase: "done",
        running: false,
        finishedAt: nowIso(),
        jobsFound: payload.jobs.length,
        syncError: "",
        current: merged.lastSync.dryRun
          ? `Dry run: ${merged.added} would be added`
          : `Added ${merged.added}, ${merged.duplicates} duplicate, ${merged.rejected} filtered`
      });
      return { ok: true, state: scanState, data };
    } catch (e) {
      await saveState({ phase: "done", syncError: String(e.message || e) });
      return { ok: false, error: String(e.message || e) };
    }
  }

  chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
    if (!message || !message.type) return false;
    if (message.type === "PING") {
      sendResponse({ ok: true, url: location.href, running, state: scanState });
      return true;
    }
    if (message.type === "GET_STATE") {
      sendResponse({ ok: true, state: scanState, running });
      return true;
    }
    if (message.type === "START_SCAN") {
      startScan(message.options || {}).then(sendResponse).catch((e) =>
        sendResponse({ ok: false, error: String(e.message || e) })
      );
      return true;
    }
    if (message.type === "CANCEL_SCAN") {
      cancelRequested = true;
      sendResponse({ ok: true });
      return true;
    }
    if (message.type === "SYNC_LAST") {
      syncLast(message.options || {}).then(sendResponse).catch((e) =>
        sendResponse({ ok: false, error: String(e.message || e) })
      );
      return true;
    }
    return false;
  });

  // Restore the last state so the popup shows something sensible after a reload.
  chrome.storage.local.get("liScanState").then((stored) => {
    if (stored && stored.liScanState && !running) {
      const previous = stored.liScanState;
      const stale = previous.running && previous.updatedAt && Date.now() - Date.parse(previous.updatedAt) > 5 * 60 * 1000;
      scanState = { ...DEFAULT_STATE, ...previous };
      if (previous.running) {
        scanState.running = false;
        scanState.phase = stale ? "error" : "done";
        if (stale) scanState.error = "The previous scan was interrupted when the tab closed.";
      }
      saveState({});
    }
  }).catch(() => {});
})();
