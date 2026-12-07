// content.js - Unified Jobhunt LinkedIn Assistant
// Single worker executing Search + Easy Apply + Automatic Report Sync in one pass.

(function () {
  if (window.__JOBHUNT_UNIFIED_INJECTED__ && window.__JOBHUNT_CONTEXT_ACTIVE__ && window.__JOBHUNT_CONTEXT_ACTIVE__()) return;
  window.__JOBHUNT_UNIFIED_INJECTED__ = true;
  window.__JOBHUNT_CONTEXT_ACTIVE__ = () => {
    try { return Boolean(typeof chrome !== "undefined" && chrome.runtime && chrome.runtime.id); } catch (e) { return false; }
  };

  // ──────────────────────────────────────────────────────────────────────────────
  // Shared Utilities
  // ──────────────────────────────────────────────────────────────────────────────

  const sleep = (ms) => new Promise((r) => setTimeout(r, Math.max(0, ms)));
  const rand = (a, b) => Math.floor(Math.random() * (Math.max(a, b) - Math.min(a, b) + 1)) + Math.min(a, b);
  const clean = (v) => String(v || "").replace(/\s+/g, " ").trim();
  const norm = (v) => clean(v).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const nowIso = () => new Date().toISOString();
  const escHtml = (v) => String(v == null ? "" : v)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");

  const getElementDoc = (el) => {
    const root = el?.getRootNode ? el.getRootNode() : document;
    if (root instanceof ShadowRoot) return root;
    return el?.ownerDocument || document;
  };

  const isVisible = (el) => {
    if (!el || !el.isConnected) return false;
    const root = getElementDoc(el);
    const win = (root.defaultView || (root.host && root.host.ownerDocument?.defaultView)) || window;
    const s = win.getComputedStyle(el);
    if (s.display === "none" || s.visibility === "hidden" || s.opacity === "0") return false;
    const r = el.getBoundingClientRect();
    if (r.width >= 2 && r.height >= 2) return true;
    if ((s.display === "contents" || ((el.tagName === "A" || el.tagName === "BUTTON") && s.display === "inline")) && el.children && el.children.length > 0) {
      return Array.from(el.children).some((ch) => isVisible(ch));
    }
    return false;
  };

  const absUrl = (href) => {
    if (!href) return "";
    try { return new URL(href, location.origin).href; } catch (e) { return ""; }
  };

  const currentPageJobId = () => {
    const m = location.href.match(/\/jobs\/view\/(\d{6,})/) || location.href.match(/[?&]currentJobId=(\d{6,})/);
    return m ? m[1] : "";
  };

  const queryFirst = (scope, selectors) => {
    if (!scope) return null;
    for (const s of selectors) {
      const nodes = queryAllDeep(s, scope);
      for (const n of nodes) {
        if (isVisible(n) && clean(n.innerText || n.textContent)) return n;
      }
    }
    return null;
  };

  const firstText = (scope, selectors) => {
    const n = queryFirst(scope, selectors);
    return n ? clean(n.innerText || n.textContent) : "";
  };

  function queryAllDeep(selector, root = document, visited = new Set()) {
    const results = [];
    if (!root || visited.has(root)) return results;
    visited.add(root);
    if (root.tagName === "IFRAME") {
      try {
        const childDoc = root.contentDocument || root.contentWindow?.document;
        if (childDoc && !visited.has(childDoc)) {
          results.push(...queryAllDeep(selector, childDoc, visited));
        }
      } catch (e) {
        // Cross-origin iframe handled via SCAN_CROSS_FRAMES
      }
      return results;
    }
    if (root.shadowRoot && !visited.has(root.shadowRoot)) {
      results.push(...queryAllDeep(selector, root.shadowRoot, visited));
    }
    try {
      results.push(...root.querySelectorAll(selector));
    } catch (e) {}
    let allNodes = [];
    try {
      allNodes = root.querySelectorAll("*");
    } catch (e) {}
    for (const el of allNodes) {
      if (el.shadowRoot) {
        results.push(...queryAllDeep(selector, el.shadowRoot, visited));
      }
      if (el.tagName === "IFRAME") {
        try {
          const childDoc = el.contentDocument || el.contentWindow?.document;
          if (childDoc && !visited.has(childDoc)) {
            results.push(...queryAllDeep(selector, childDoc, visited));
          }
        } catch (e) {
          // Cross-origin iframe handled via SCAN_CROSS_FRAMES
        }
      }
    }
    return results;
  }

  async function makeJobId(company, role, url) {
    const _norm = (v) => String(v || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
    const cleanUrl = (url || "").split("?")[0].replace(/\/+$/, "").toLowerCase();
    const seed = `${_norm(company)}|${_norm(role)}|${cleanUrl}`;
    const data = new TextEncoder().encode(seed);
    const hashBuffer = await crypto.subtle.digest("SHA-1", data);
    return Array.from(new Uint8Array(hashBuffer)).map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // Run Control & Cancellation
  // ──────────────────────────────────────────────────────────────────────────────

  let currentRunId = 0;
  let activeRunId = 0;
  let runPaused = false;
  let cancelRequested = false;
  let warnedMissingAiKey = false;
  const sleepWaiters = new Set();

  function isCancelled(runId) {
    return cancelRequested || (runId !== null && runId !== undefined && runId !== currentRunId);
  }

  function beginRun() {
    cancelActiveRuns();
    cancelRequested = false;
    runPaused = false;
    warnedMissingAiKey = false;
    activeRunId = currentRunId;
    return activeRunId;
  }

  function cancelActiveRuns() {
    currentRunId++;
    activeRunId = 0;
    cancelRequested = true;
    runPaused = false;
    for (const wake of Array.from(sleepWaiters)) {
      try { wake(); } catch (e) {}
    }
    sleepWaiters.clear();
  }

  function cancellableSleep(ms, runId = null) {
    if (isCancelled(runId)) return Promise.resolve(false);
    return new Promise((resolve) => {
      let done = false;
      const timer = setTimeout(() => {
        done = true;
        sleepWaiters.delete(wake);
        resolve(true);
      }, Math.max(0, ms));
      const wake = () => {
        if (!done) {
          done = true;
          clearTimeout(timer);
          sleepWaiters.delete(wake);
          resolve(false);
        }
      };
      sleepWaiters.add(wake);
    });
  }

  async function waitWhilePaused(runId, statusFn) {
    while (runPaused && !isCancelled(runId)) {
      if (statusFn) await statusFn();
      await cancellableSleep(300, runId);
    }
    return !isCancelled(runId);
  }

  function safeSendMessage(message, options = { essential: false }) {
    try {
      return chrome.runtime.sendMessage(message).then((response) => {
        // For essential operations, treat null/undefined response as failure
        if (options.essential && (!response || response === null)) {
          const err = new Error(`Essential message returned no response: ${message.type}`);
          err.code = 'MESSAGE_FAILED';
          throw err;
        }
        return response;
      }).catch((e) => {
        // For essential operations, re-throw; otherwise return null as best-effort
        if (options.essential) {
          const err = new Error(`Essential message send failed: ${e?.message || e}`);
          err.code = 'MESSAGE_FAILED';
          throw err;
        }
        // Log non-essential messaging failures for diagnostics
        console.debug(`[Jobhunt] Non-essential message failed: ${message.type || "unknown"} - ${e?.message || e}`);
        return null;
      });
    } catch (e) {
      // For essential operations, re-throw; otherwise return null as best-effort
      if (options.essential) {
        const err = new Error(`Essential message send catch failed: ${e?.message || e}`);
        err.code = 'MESSAGE_FAILED';
        throw err;
      }
      console.debug(`[Jobhunt] Non-essential message send caught failed: ${message.type || "unknown"} - ${e?.message || e}`);
      return Promise.resolve(null);
    }
  }

  function emitLog(text, level = "info", runId = null) {
    if (runId !== null && isCancelled(runId)) return;
    safeSendMessage({ type: "CONTENT_UNIFIED_LOG", data: { text, level } });
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // LinkedIn Page & Card Discovery
  // ──────────────────────────────────────────────────────────────────────────────

  function isSignInOrChallengePage() {
    const href = location.href;
    if (/linkedin\.com\/(login|signup|auth|challenge|checkpoint|authwall)/i.test(href)) return true;
    const bodyText = String(document.body && document.body.innerText || "");
    if (/sign in to view|sign in to save|join linkedin|verification challenge|security verification|unusual activity/i.test(bodyText)) return true;
    if (document.querySelector("#authwall, .authwall, [id*='authwall'], form[action*='login'], #challenge-form")) return true;
    return false;
  }

  function isScrollableElement(el) {
    if (!el || el === document.body || el === document.documentElement || !isVisible(el)) return false;
    const style = window.getComputedStyle(el);
    return /(auto|scroll|overlay)/i.test(style.overflowY || "") && el.scrollHeight > el.clientHeight + 20;
  }

  function isUiNoiseTitle(txt) {
    const t = clean(txt);
    if (!t) return false;
    return /^(?:send feedback|feedback|help us improve|how (?:are|were) these (?:job )?results|are these results helpful|rate these results|report this job|notifications|messaging|search|filters?|try premium|get hired faster|show more|see more|see all|show all|more|role|company|apply|easy apply|continue applying|resume application|save|saved|share|learn more|promoted|reposted|actively recruiting|actively reviewing applicants|responses managed off linkedin|be an early applicant|with verification|about the job|job description|about the company|similar jobs|people you can reach out to|meet the hiring team|how your profile fits|set alert|job details|benefits|qualifications|responsibilities)$/i.test(t);
  }

  function findScrollableListContainer(seedCard = null) {
    const pickBestScrollable = (candidates) => {
      const valid = (candidates || []).filter((el) => isScrollableElement(el) && el.clientHeight >= 120);
      if (!valid.length) return null;
      const withoutDetails = valid.filter((el) => !el.querySelector("#job-details, .jobs-search__job-details--container"));
      const pool = withoutDetails.length ? withoutDetails : valid;
      pool.sort((a, b) => (b.scrollHeight - b.clientHeight) - (a.scrollHeight - a.clientHeight));
      return pool[0];
    };

    const ancestorCandidates = [];
    let cur = seedCard && seedCard.isConnected ? seedCard.parentElement : null;
    while (cur && cur !== document.body && cur !== document.documentElement) {
      if (isScrollableElement(cur)) ancestorCandidates.push(cur);
      cur = cur.parentElement;
    }
    const bestAncestor = pickBestScrollable(ancestorCandidates);
    if (bestAncestor) return bestAncestor;

    const root = findListRoot();
    if (root) {
      if (isScrollableElement(root) && root.clientHeight >= 120) return root;
      const inner = root.querySelector(".jobs-search-results-list, ul.scaffold-layout__list-container, .jobs-search-results-list__list");
      if (inner && isScrollableElement(inner) && inner.clientHeight >= 120) return inner;
      const rootChildren = pickBestScrollable(Array.from(root.querySelectorAll("div, ul, section")));
      if (rootChildren) return rootChildren;
      const parentCandidates = [];
      let p = root.parentElement;
      while (p && p !== document.body && p !== document.documentElement) {
        if (isScrollableElement(p)) parentCandidates.push(p);
        p = p.parentElement;
      }
      const bestParent = pickBestScrollable(parentCandidates);
      if (bestParent) return bestParent;
    }
    return null;
  }

  function countListCandidateNodes(root) {
    if (!root || !root.querySelectorAll) return 0;
    try {
      const nodes = root.querySelectorAll(
        "[data-occludable-job-id], .job-card-container, li.scaffold-layout__list-item, li.jobs-search-results-list__list-item, div[data-job-id], [data-view-name*='job-card'], [data-testid*='job-card'], [data-entity-urn*='jobPosting'], [data-chameleon-result-urn*='jobPosting'], a[href*='/jobs/view/'], a[href*='currentJobId=']"
      );
      const top = [];
      for (const n of nodes) {
        if (!isVisible(n) || isNonJobElement(n)) continue;
        if (top.some((p) => p.contains(n) || n.contains(p))) continue;
        top.push(n);
      }
      if (top.length >= 2) return top.length;
      if (root.tagName === "UL" || root.tagName === "OL" || root.tagName === "DIV") {
        let siblingCards = 0;
        for (const ch of root.children || []) {
          if (!isVisible(ch) || isNonJobElement(ch)) continue;
          const r = ch.getBoundingClientRect();
          if (r.width >= 180 && r.height >= 45 && r.height <= 560 && clean(ch.innerText || "").length >= 20) {
            if (!ch.querySelector(".artdeco-pagination, [aria-current='page']")) siblingCards++;
          }
        }
        if (siblingCards > top.length) return siblingCards;
      }
      return top.length;
    } catch (e) {
      return 0;
    }
  }

  let cachedListRoot = null;
  let cachedListRootAt = 0;
  let findingListRoot = false;

  function findListRoot() {
    if (findingListRoot) return cachedListRoot;
    if (cachedListRoot && cachedListRoot.isConnected && isVisible(cachedListRoot) && Date.now() - cachedListRootAt < 500) {
      return cachedListRoot;
    }
    findingListRoot = true;
    try {
      const direct = [
        ".jobs-search-results-list",
        ".scaffold-layout__list",
        "ul.scaffold-layout__list-container",
        ".jobs-search-results-list__list",
        "[data-testid='search-results-list']",
        "[data-view-name*='results-list']",
      ];
      let bestDirect = null;
      let bestDirectScore = 0;
      let bestDirectCount = 0;
      for (const sel of direct) {
        let nodes = [];
        try { nodes = document.querySelectorAll(sel); } catch (e) { continue; }
        for (const node of nodes) {
          if (!isVisible(node) || node.closest('header, nav, [role="dialog"]')) continue;
          let candidate = node;
          if (!isScrollableElement(node)) {
            const container = node.closest(".jobs-search-results-list, .scaffold-layout__list");
            if (container && isVisible(container)) {
              candidate = container;
            } else if (
              node.parentElement &&
              isVisible(node.parentElement) &&
              !node.parentElement.querySelector("#job-details, .jobs-search__job-details--container")
            ) {
              candidate = node.parentElement;
            }
          }
          const count = countListCandidateNodes(candidate);
          const score = (count >= 2 ? 2000 : 0) + (isScrollableElement(candidate) ? 500 : 0) + count * 100;
          if (score > bestDirectScore) {
            bestDirectScore = score;
            bestDirect = candidate;
            bestDirectCount = count;
          }
        }
      }
      if (bestDirect && bestDirectCount >= 6) {
        cachedListRoot = bestDirect;
        cachedListRootAt = Date.now();
        return bestDirect;
      }

      let best = bestDirect;
      let bestCount = bestDirectCount;
      let bestScore = bestDirectCount >= 2 ? bestDirectScore : (bestDirect ? 1 : 0);
      const twoPaneLayout = window.innerWidth >= 700 && !isSingleJobView() && Boolean(getDetailRoot());
      for (const el of document.querySelectorAll("main, div, ul, ol, section")) {
        if (!isVisible(el) || el.closest('header, nav, [role="navigation"], [role="dialog"]')) continue;
        if (el.querySelector("#job-details, .jobs-search__job-details--container, [data-testid='expandable-text-box'], [data-view-name*='job-detail']")) continue;
        const rect = el.getBoundingClientRect();
        if (rect.left > window.innerWidth * 0.62 || rect.width < 180 || rect.height < 140) continue;
        if (twoPaneLayout && rect.width > window.innerWidth * 0.65) continue;
        const cards = countListCandidateNodes(el);
        if (!cards) continue;
        const scrollableBonus = isScrollableElement(el) ? 500 : 0;
        const score = (cards >= 2 ? 2000 : 0) + scrollableBonus + cards * 100 + Math.min(Math.floor((el.scrollHeight || 0) / 100), 100);
        if (score > bestScore && (!best || cards > bestCount || (isScrollableElement(el) && !isScrollableElement(best)))) {
          bestScore = score;
          bestCount = cards;
          best = el;
        }
      }
      cachedListRoot = best;
      cachedListRootAt = Date.now();
      return best;
    } finally {
      findingListRoot = false;
    }
  }

  function isNonJobElement(el) {
    if (!el) return true;
    if (el.closest && el.closest('[data-test-feedback], [class*="feedback" i]')) return true;
    const txt = clean(el.innerText || el.textContent);
    if (!txt || txt.length < 8) return true;
    if (isUiNoiseTitle(txt) || /^(?:are these results helpful|help us improve|send feedback|try premium|get hired faster)\b/i.test(txt)) return true;
    const ownHref = (el.getAttribute && el.getAttribute("href")) || "";
    if (ownHref) {
      if (/\/jobs\/view\/|currentJobId=/i.test(ownHref)) return false;
      if (/\/(company|in|school|feed|learning|premium|sales|jobs\/collections)\//i.test(ownHref)) return true;
    }
    return false;
  }

  function extractJobIdFromUrn(raw) {
    const s = String(raw || "");
    if (!s || /\b(?:company|member|school|organization|group)\b/i.test(s)) return "";
    if (!/(?:job|posting|occludable)/i.test(s)) return "";
    const m = s.match(/(\d{6,})/);
    return m ? m[1] : "";
  }

  function getCardId(card) {
    if (!card) return "";
    const explicitJobAttrs = [
      "data-occludable-job-id",
      "data-job-id",
      "data-job-posting-id",
    ];
    for (const attr of explicitJobAttrs) {
      const raw = card.getAttribute ? (card.getAttribute(attr) || "") : "";
      const m = raw.match(/(\d{6,})/);
      if (m) return m[1];
    }
    for (const urnAttr of ["data-entity-urn", "data-chameleon-result-urn"]) {
      const raw = card.getAttribute ? (card.getAttribute(urnAttr) || "") : "";
      const id = extractJobIdFromUrn(raw);
      if (id) return id;
    }
    const ck = card.getAttribute ? (card.getAttribute("componentkey") || "") : "";
    if (/job|posting/i.test(ck)) {
      const m = ck.match(/(\d{7,})/);
      if (m) return m[1];
    }
    const link = card.matches && card.matches('a[href*="/jobs/view/"], a[href*="currentJobId="], a[href*="jobId="]')
      ? card
      : (card.querySelector ? card.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="], a[href*="jobId="]') : null);
    if (link) {
      const href = link.getAttribute("href") || "";
      const m = href.match(/\/jobs\/view\/(\d{6,})/) || href.match(/[?&](?:currentJobId|jobId)=(\d{6,})/);
      if (m) return m[1];
    }
    const idNode = card.querySelector
      ? card.querySelector("[data-occludable-job-id], [data-job-id], [data-job-posting-id], [data-entity-urn*='jobPosting'], [data-chameleon-result-urn*='jobPosting']")
      : null;
    if (idNode) {
      for (const attr of explicitJobAttrs) {
        const raw = idNode.getAttribute(attr) || "";
        const m = raw.match(/(\d{6,})/);
        if (m) return m[1];
      }
      for (const urnAttr of ["data-entity-urn", "data-chameleon-result-urn"]) {
        const id = extractJobIdFromUrn(idNode.getAttribute(urnAttr) || "");
        if (id) return id;
      }
    }
    return "";
  }

  function countDistinctJobIds(el) {
    if (!el) return 0;
    const ids = new Set();
    const own = getCardId(el);
    if (own) ids.add(own);
    if (!el.querySelectorAll) return ids.size;
    let nodes = [];
    try {
      nodes = el.querySelectorAll(
        "a[href*='/jobs/view/'], a[href*='currentJobId='], a[href*='jobId='], [data-occludable-job-id], [data-job-id], [data-job-posting-id], [data-entity-urn*='jobPosting'], [data-chameleon-result-urn*='jobPosting']"
      );
    } catch (e) {
      return ids.size;
    }
    for (const n of nodes) {
      const cid = getCardId(n);
      if (cid) ids.add(cid);
      if (ids.size > 1) return ids.size;
    }
    return ids.size;
  }

  function isMultiCardContainer(el) {
    if (!el || !el.querySelectorAll) return false;
    if (countDistinctJobIds(el) > 1) return true;
    try {
      const innerCards = el.querySelectorAll(
        "li[data-occludable-job-id], div.job-card-container, li.scaffold-layout__list-item, li.jobs-search-results-list__list-item, div[data-job-id], [data-view-name*='job-card'], [data-testid*='job-card']"
      );
      const topInner = [];
      for (const inner of innerCards) {
        if (inner === el || !isVisible(inner) || isNonJobElement(inner)) continue;
        if (topInner.some((prev) => prev.contains(inner) || inner.contains(prev))) continue;
        topInner.push(inner);
        if (topInner.length > 1) return true;
      }
    } catch (e) {}
    return false;
  }

  function cardKey(card) {
    const id = getCardId(card);
    if (id) return "id:" + id;
    return "txt:" + norm(card.innerText || "").slice(0, 160);
  }

  function promoteToCardContainer(node, scope) {
    if (!node || !node.matches || !node.matches("a[href]")) return node;
    const ownId = getCardId(node);
    let best = node;
    let cur = node.parentElement;
    for (let depth = 0; depth < 6 && cur && cur !== scope && cur !== document.body && cur !== document.documentElement; depth++) {
      if (/^(UL|OL|MAIN|SECTION|BODY|HTML|HEADER|NAV)$/i.test(cur.tagName)) break;
      const rect = cur.getBoundingClientRect();
      if (rect.height > 560 || rect.width < 120) break;
      const txt = clean(cur.innerText || cur.textContent || "");
      if (txt.length > 1200) break;
      const ids = new Set();
      if (ownId) ids.add(ownId);
      for (const a of cur.querySelectorAll("a[href*='/jobs/view/'], a[href*='currentJobId='], [data-occludable-job-id], [data-job-id]")) {
        const cid = getCardId(a);
        if (cid) ids.add(cid);
        if (ids.size > 1) break;
      }
      if (ids.size > 1 || isMultiCardContainer(cur)) break;
      const chs = cur.children ? Array.from(cur.children) : [];
      if (chs.length >= 2) {
        let cardLikeChildren = 0;
        for (const ch of chs) {
          if (!isVisible(ch) || isNonJobElement(ch)) continue;
          const chLines = String(ch.innerText || ch.textContent || "").split(/\n+/).map(clean).filter(Boolean);
          const chRect = ch.getBoundingClientRect ? ch.getBoundingClientRect() : null;
          const hasSubCardSignals = Boolean(
            getCardId(ch) ||
            (ch.matches && ch.matches("li, [role='button'], [data-view-name*='job-card'], [data-testid*='job-card'], [data-job-id], [data-occludable-job-id]")) ||
            (ch.querySelector && ch.querySelector("a[href*='/jobs/view/'], a[href*='currentJobId='], [role='button'], strong, h3, h4"))
          );
          if (hasSubCardSignals && chLines.length >= 2 && (!chRect || chRect.height >= 45)) {
            cardLikeChildren++;
            if (cardLikeChildren >= 2) break;
          }
        }
        if (cardLikeChildren >= 2) break;
      }
      best = cur;
      if (cur.matches && cur.matches("li, .job-card-container, [data-occludable-job-id], [data-job-id], [data-view-name*='job-card'], [data-testid*='job-card']")) {
        break;
      }
      cur = cur.parentElement;
    }
    return best;
  }

  function collectStructuralSiblingCards(listRoot, detailRoot) {
    const searchRoot = listRoot || document.body || document;
    const containers = [];
    if (searchRoot && searchRoot !== document.body && searchRoot.querySelectorAll) {
      if (searchRoot.tagName === "UL" || searchRoot.tagName === "OL" || searchRoot.tagName === "DIV") {
        containers.push(searchRoot);
      }
      for (const sub of searchRoot.querySelectorAll("ul, ol, div")) {
        containers.push(sub);
      }
    } else if (searchRoot && searchRoot.querySelectorAll) {
      for (const sub of searchRoot.querySelectorAll("ul, ol, div, section")) {
        const r = sub.getBoundingClientRect();
        if (r.left <= window.innerWidth * 0.62 && r.width >= 180 && r.height >= 140) containers.push(sub);
      }
    }

    let bestGroup = [];
    for (const box of containers) {
      if (!isVisible(box) || box.closest('header, nav, [role="navigation"], [role="dialog"]')) continue;
      if (detailRoot && (detailRoot === box || detailRoot.contains(box) || box.contains(detailRoot))) continue;
      if (box.querySelector("#job-details, .jobs-search__job-details--container")) continue;
      const group = [];
      for (const child of box.children || []) {
        if (!/^(LI|DIV|ARTICLE)$/i.test(child.tagName)) continue;
        if (!isVisible(child) || isNonJobElement(child) || isMultiCardContainer(child)) continue;
        if (child.querySelector(".artdeco-pagination, [aria-current='page'], button[aria-label='View next page'], button[aria-label='Next']")) continue;
        const rect = child.getBoundingClientRect();
        if (rect.width < 180 || rect.height < 45 || rect.height > 560) continue;
        const txt = clean(child.innerText || "");
        if (txt.length < 20 || txt.length > 1500) continue;
        const hasInteractive = Boolean(
          getCardId(child) ||
          child.querySelector("a, h3, h4, strong, [role='button'], [tabindex]") ||
          /\n/.test(child.innerText || "")
        );
        if (!hasInteractive) continue;
        group.push(child);
      }
      if (group.length > bestGroup.length) bestGroup = group;
    }
    return bestGroup.length >= 2 ? bestGroup : [];
  }

  function collectCards() {
    const listRoot = findListRoot();
    const scope = listRoot || document.body || document;
    const rawDetailRoot = getDetailRoot();
    const detailRoot = rawDetailRoot && (!listRoot || (rawDetailRoot !== listRoot && !rawDetailRoot.contains(listRoot)))
      ? rawDetailRoot
      : null;
    const explicitCardSelector = "li[data-occludable-job-id], div.job-card-container, li.scaffold-layout__list-item, li.jobs-search-results-list__list-item, div[data-job-id], [data-view-name*='job-card'], [data-testid*='job-card'], [data-entity-urn*='jobPosting'], [data-chameleon-result-urn*='jobPosting']";
    const selectors = [
      "li[data-occludable-job-id]",
      "div.job-card-container",
      "li.scaffold-layout__list-item",
      "li.jobs-search-results-list__list-item",
      "div[data-job-id]",
      "[data-view-name*='job-card']",
      "[data-testid*='job-card']",
      "[data-entity-urn*='jobPosting']",
      "[data-chameleon-result-urn*='jobPosting']",
      "div.job-card-list",
      "a.job-card-list__title",
      "a.job-card-container__link",
      "a[href*='/jobs/view/']",
      "a[href*='currentJobId=']",
    ];
    const raw = [];
    for (const sel of selectors) {
      let nodes = [];
      try { nodes = scope.querySelectorAll(sel); } catch (e) { continue; }
      for (const node of nodes) {
        if (!isVisible(node)) continue;
        if (node.closest('header, nav, [role="navigation"], [role="dialog"]')) continue;
        if (detailRoot && detailRoot.contains(node)) continue;
        if (isNonJobElement(node)) continue;
        if (isMultiCardContainer(node)) continue;
        const hasJobLink = Boolean(
          node.matches('a[href*="/jobs/view/"], a[href*="currentJobId="], a[href*="jobId="]') ||
          node.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="], a[href*="jobId="]')
        );
        const cardId = getCardId(node);
        if (!hasJobLink && !cardId) {
          const rect = node.getBoundingClientRect();
          const txtLen = clean(node.innerText || "").length;
          const explicitCard = node.matches && node.matches(explicitCardSelector);
          if (!explicitCard || txtLen < 16 || rect.height < 40 || rect.height > 560) continue;
        }
        const promoted = promoteToCardContainer(node, scope);
        if (promoted && !isNonJobElement(promoted) && !isMultiCardContainer(promoted)) raw.push(promoted);
      }
    }
    const unique = [];
    const seen = new Set();
    const pushUnique = (node) => {
      const key = cardKey(node);
      if (!key || seen.has(key)) return;
      if (unique.some((o) => o === node || o.contains(node) || node.contains(o))) return;
      seen.add(key);
      unique.push(node);
    };
    for (const node of raw) pushUnique(node);

    if (!isSingleJobView()) {
      const sibs = collectStructuralSiblingCards(listRoot, detailRoot);
      if (unique.length <= 1) {
        for (const sib of sibs) pushUnique(sib);
      } else if (sibs.length > unique.length) {
        const sharesList = sibs.some((sib) => unique.some((u) => u === sib || sib.contains(u) || u.contains(sib)));
        if (sharesList) {
          for (const sib of sibs) pushUnique(sib);
        }
      }
    }

    unique.sort((a, b) => a.getBoundingClientRect().top - b.getBoundingClientRect().top);
    return unique;
  }

  function cardFallback(card) {
    const rawLines = String(card && card.innerText || "").split(/\n+/).map(clean).filter(Boolean);
    const lines = rawLines.map((l) => l.replace(/\s+with verification$/i, "").trim()).filter(Boolean);
    const noise = /^(easy apply|apply|continue applying|resume application|save|saved|promoted|reposted|verified|with verification|actively recruiting|actively reviewing applicants|be an early applicant|responses managed off linkedin|viewed|applied|job|jobs|new|see all|show all)$/i;
    const isCardNoise = (txt) => !txt || noise.test(txt) || isUiNoiseTitle(txt) || /\bhired \d+ people\b|\bschool alumni\b|\bconnections? work here\b/i.test(txt);
    let title = "";
    for (const sel of [
      ".job-card-list__title", ".job-card-container__link", ".artdeco-entity-lockup__title",
      "[data-testid*='job-title' i]", "[data-view-name*='job-title' i]",
      "a[href*='/jobs/view/']", "a[href*='currentJobId=']", "h3", "h4", "strong",
    ]) {
      const candidate = firstText(card, [sel]).replace(/\s+with verification$/i, "").trim();
      if (candidate && !isCardNoise(candidate)) {
        title = candidate;
        break;
      }
    }
    if (!title) {
      title = (lines.find((l) => !isCardNoise(l)) || "").replace(/\s+with verification$/i, "").trim();
    }
    const company = clean((firstText(card, [
      ".job-card-container__primary-description", ".job-card-container__company-name",
      ".artdeco-entity-lockup__subtitle", "a[href*='/company/']", "[data-testid*='company']", "h4",
    ]) || lines.find((l, i) =>
      i > 0 &&
      norm(l) !== norm(title) &&
      !isCardNoise(l) &&
      !/^(?:remote|hybrid|on[- ]?site|\(remote\)|\(hybrid\)|\(on[- ]?site\))$/i.test(l) &&
      !/\bago\b|applicants?|employees?|followers?|,\s*(?:[A-Z]{2}|India|Karnataka|Maharashtra|Delhi|Telangana|Tamil Nadu|Uttar Pradesh|Haryana)\b/i.test(l)
    ) || "").split("·")[0]);
    const location = lines.find((l) => /,\s*[A-Z]{2}\b|\b(?:India|Remote|Hybrid|On-site|Bengaluru|Bangalore|Mumbai|Pune|Delhi|Noida|Gurgaon|Gurugram|Hyderabad|Chennai)\b/i.test(l) && norm(l) !== norm(company)) || "";
    const posted = lines.find((l) => /\b(?:just now|today|\d+\s+(?:minute|hour|day|week|month)s?\s+ago)\b/i.test(l)) || "";
    const verified = Boolean(
      (card && card.querySelector && card.querySelector('svg[aria-label*="Verified" i], [aria-label*="Verified" i], [data-test-icon*="verified" i]')) ||
      /\bwith verification\b/i.test(rawLines.join("\n"))
    );
    return { title, company, location, posted, verified };
  }

  function rememberVisibleCards(found, cards) {
    for (const card of cards || []) {
      const key = cardKey(card);
      if (!key) continue;
      const previous = found.get(key);
      const fresh = cardFallback(card);
      const fallback = previous
        ? Object.fromEntries(Object.keys(fresh).map((name) => [name, fresh[name] || previous.fallback[name] || ""]))
        : fresh;
      found.set(key, {
        key,
        id: getCardId(card) || (previous && previous.id) || "",
        element: card,
        fallback,
        easyApply: /\beasy apply\b/i.test(card.innerText || "") || Boolean(previous && previous.easyApply),
      });
    }
    return found;
  }

  function visibleCardFor(ref) {
    const card = collectCards().find((c) => cardKey(c) === ref.key || (ref.id && getCardId(c) === ref.id));
    if (card) return card;
    return ref.element && ref.element.isConnected ? ref.element : null;
  }

  async function restoreCard(ref, runId = null) {
    let card = visibleCardFor(ref);
    if (card) return card;
    if (ref.element && ref.element.isConnected) {
      try { ref.element.scrollIntoView({ behavior: "instant", block: "center" }); } catch (e) {}
      if (!(await cancellableSleep(180, runId))) return null;
      card = visibleCardFor(ref);
      if (card) return card;
    }
    let list = findScrollableListContainer(collectCards()[0]);
    if (list && isScrollableElement(list)) list.scrollTop = 0;
    else window.scrollTo(0, 0);
    for (let round = 0; round < 35 && !isCancelled(runId); round++) {
      if (!(await cancellableSleep(150, runId))) return null;
      card = visibleCardFor(ref);
      if (card) return card;
      list = findScrollableListContainer(collectCards()[0]) || list;
      if (list && isScrollableElement(list)) {
        const step = Math.max(list.clientHeight * 0.65, 360);
        if (list.scrollTop + list.clientHeight >= list.scrollHeight - 8) break;
        list.scrollTop = Math.min(list.scrollTop + step, list.scrollHeight);
      } else {
        window.scrollBy(0, Math.max(window.innerHeight * 0.65, 360));
      }
    }
    return null;
  }

  function findSeeMoreJobs() {
    const listRoot = findListRoot();
    if (!listRoot) return null;
    for (const el of listRoot.querySelectorAll("button, a")) {
      if (!isVisible(el) || el.closest('header, nav, [role="navigation"], [role="dialog"]')) continue;
      if (el.tagName === "A") {
        const href = el.getAttribute("href") || "";
        if (!href || !/\/jobs\/search/i.test(href) || /\/(company|in|school|feed|learning|premium)\//i.test(href)) continue;
      }
      const text = clean(el.innerText || el.getAttribute("aria-label") || "");
      if (!text || text.length > 60) continue;
      if (/^(?:see|show|load)\s+more\s+jobs$/i.test(text)) return el;
    }
    return null;
  }

  function findNextPageButton() {
    const classic = queryAllDeep(
      'button[aria-label="View next page"], button[aria-label="Next"], button.artdeco-pagination__button--next, button[data-testid*="next" i], a[data-testid*="next" i], li.artdeco-pagination__indicator--number.active + li button, li.artdeco-pagination__indicator--number.active + li a, .artdeco-pagination button[aria-label*="next" i], .artdeco-pagination a[aria-label*="next" i], nav[aria-label*="pagination" i] button[aria-label*="next" i], nav[aria-label*="pagination" i] a[aria-label*="next" i]'
    ).find((b) => isVisible(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true" && !b.closest('[role="dialog"], header'));
    if (classic) return classic;

    // Fallback: look for any visible button with "next" in text or aria-label near pagination
    const fallback = queryAllDeep(
      'button:not([disabled]):not([aria-disabled="true"]), a[role="button"]:not([disabled])'
    ).find((b) => {
      if (!isVisible(b) || b.closest('[role="dialog"], header')) return false;
      const text = (b.innerText || b.getAttribute("aria-label") || "").toLowerCase();
      const pagination = b.closest("nav, [role='navigation'], .artdeco-pagination");
      const paginationText = `${pagination?.innerText || ""} ${pagination?.getAttribute?.("aria-label") || ""}`;
      return text.includes("next") && /page|pagination/i.test(paginationText);
    });
    if (fallback) return fallback;

    for (const cur of queryAllDeep('[aria-current="page"], [aria-current="true"]')) {
      const nextSib = cur.closest("li")?.nextElementSibling?.querySelector("button, a") || cur.nextElementSibling;
      if (nextSib && isVisible(nextSib) && !nextSib.disabled && /^\d+$/.test((nextSib.innerText || "").trim())) {
        return nextSib;
      }
    }
    return null;
  }

  async function loadCards(maxJobs, runId, onProgress, seenIds = null) {
    const target = Math.max(maxJobs, 25);
    const found = new Map();
    const countUnseen = () => {
      if (!seenIds || !seenIds.size) return found.size;
      let unseen = 0;
      for (const ref of found.values()) {
        const rk = ref.id ? `id:${ref.id}` : ref.key;
        if (!rk || !seenIds.has(rk)) unseen++;
      }
      return unseen;
    };
    let stable = 0;
    let last = 0;
    let pages = 0;
    let lastScrollTop = -1;
    let stagnantScrolls = 0;
    let list = findScrollableListContainer();
    if (list && isScrollableElement(list)) list.scrollTop = 0;

    const makeCardsResult = (items, reason = "") => {
      const arr = Array.isArray(items) ? items : [];
      arr.completionReason = reason;
      return arr;
    };

    let waited = 0;
    while (!collectCards().length && waited < 12000 && !isCancelled(runId)) {
      if (isSingleJobView()) return makeCardsResult([{ isSingleJob: true }], "singleJobView");
      if (!(await cancellableSleep(500, runId))) return makeCardsResult([], "cancelled");
      waited += 500;
      if (onProgress) await onProgress("loading", 0, `Waiting for LinkedIn results (${Math.round(waited / 1000)}s)`);
    }
    if (isSingleJobView()) return makeCardsResult([{ isSingleJob: true }], "singleJobView");
    if (!(await cancellableSleep(450, runId))) return makeCardsResult([], "cancelled");
    // If a paginated page just painted only 1 card so far, allow a brief settle wait for sibling cards
    if (collectCards().length === 1 && findNextPageButton()) {
      for (let w = 0; w < 3 && collectCards().length <= 1 && !isCancelled(runId); w++) {
        if (!(await cancellableSleep(450, runId))) return makeCardsResult([], "cancelled");
      }
    }

    // Track completion reason: 'maxJobsReached', 'targetReached', 'noNewCards', 'roundLimit', 'cancelled', 'unsupportedUrl'
    let completionReason = null;
    const maxRounds = 200; // increased from 65; will exit early on stagnation
    let roundsWithoutNewCards = 0;

    for (let round = 0; round < maxRounds && !isCancelled(runId); round++) {
      if (!isSupportedListingUrl()) {
        completionReason = 'unsupportedUrl';
        break;
      }
      const current = collectCards();
      rememberVisibleCards(found, current);
      if (onProgress) await onProgress("loading", found.size, `Loading job cards (${found.size} found)...`);
      if (seenIds && seenIds.size > 0) {
        if (countUnseen() >= maxJobs) {
          completionReason = 'maxJobsReached';
          break;
        }
        if (found.size >= 250) {
          completionReason = 'targetReached';
          break;
        }
      } else if (found.size >= target) {
        completionReason = 'targetReached';
        break;
      }
      // Track progress: if we found new cards, reset counters; otherwise increment
      if (found.size > last) {
        roundsWithoutNewCards = 0;
        stable = 0;
        last = found.size;
      } else {
        roundsWithoutNewCards++;
        stable++;
      }
      // If no new cards found after several rounds, try scrolling/SeeMore before giving up
      if (roundsWithoutNewCards >= 15) {
        // Try SeeMore if available
        if (found.size < target && findSeeMoreJobs() && pages < 20) {
          try { findSeeMoreJobs().scrollIntoView({ behavior: "instant", block: "center" }); findSeeMoreJobs().click(); } catch (e) {}
          pages++;
          roundsWithoutNewCards = 0;
          stable = 0;
          if (!(await cancellableSleep(rand(900, 1500), runId))) {
            completionReason = 'cancelled';
            break;
          }
          continue;
        }
        // Check if scrolling can still produce new cards
        const scrollList = findScrollableListContainer(current[0]) || list;
        const canStillScroll = Boolean(
          (scrollList && isScrollableElement(scrollList) && scrollList.scrollTop + scrollList.clientHeight < scrollList.scrollHeight - 8) ||
          (document.scrollingElement && document.scrollingElement.scrollTop + window.innerHeight < document.scrollingElement.scrollHeight - 8)
        );
        if (canStillScroll) {
          // Reset and keep trying — scrolling may reveal more cards
          roundsWithoutNewCards = 0;
          stable = 0;
        } else {
          completionReason = 'noNewCards';
          break;
        }
      }
      const stableLimit = (found.size <= 3 && findNextPageButton()) ? 6 : 4;
      if (stable >= stableLimit) {
        const more = findSeeMoreJobs();
        if (more && pages < 20) {
          try { more.scrollIntoView({ behavior: "instant", block: "center" }); more.click(); } catch (e) {}
          pages++;
          stable = 0;
          roundsWithoutNewCards = 0;
          if (!(await cancellableSleep(rand(900, 1500), runId))) {
            completionReason = 'cancelled';
            break;
          }
          continue;
        }
        if (list && !list.isConnected) list = null;
        list = findScrollableListContainer(current[0]) || list;
        const canScrollList = Boolean(list && isScrollableElement(list) && list.scrollTop + list.clientHeight < list.scrollHeight - 8);
        const docScrollEl = document.scrollingElement || document.documentElement;
        const bodyStyle = document.body ? window.getComputedStyle(document.body) : null;
        const canScrollBody = Boolean(
          document.body &&
          bodyStyle &&
          /(auto|scroll|overlay)/i.test(bodyStyle.overflowY || "") &&
          document.body.scrollHeight > document.body.clientHeight + 20 &&
          document.body.scrollTop + document.body.clientHeight < document.body.scrollHeight - 8
        );
        const canScrollDoc = Boolean(docScrollEl && docScrollEl.scrollTop + window.innerHeight < docScrollEl.scrollHeight - 8);
        const canScrollPage = canScrollDoc || canScrollBody;
        if (!canScrollList && !canScrollPage) {
          if (found.size < target && roundsWithoutNewCards < 6) {
            stable = Math.max(0, stableLimit - 1);
            if (!(await cancellableSleep(rand(350, 500), runId))) {
              completionReason = 'cancelled';
              break;
            }
            continue;
          }
          completionReason = 'noScrollPossible';
          break;
        }
        stable = 0;
      }

      // First try bringing the first unhydrated virtualized card slot into view
      const slotScope = findListRoot() || document;
      const unhydratedSlot = Array.from(slotScope.querySelectorAll(
        "li[data-occludable-job-id], li.scaffold-layout__list-item, li.jobs-search-results-list__list-item, div[data-job-id], [data-view-name*='job-card'], [data-testid*='job-card']"
      ))
        .find((slot) => {
          const k = cardKey(slot);
          return (!k || !found.has(k)) && clean(slot.innerText || "").length < 8;
        });
      if (list && !list.isConnected) list = null;
      list = findScrollableListContainer(current[0]) || list;
      const beforeScrollTop = (list && isScrollableElement(list)) ? list.scrollTop : window.scrollY;
      let scrolledToUnhydrated = false;
      if (unhydratedSlot) {
        try {
          unhydratedSlot.scrollIntoView({ behavior: "instant", block: "center" });
          const afterUnhydratedTop = (list && isScrollableElement(list)) ? list.scrollTop : window.scrollY;
          scrolledToUnhydrated = afterUnhydratedTop !== beforeScrollTop;
        } catch (e) {}
      }
      let scrolledContainer = scrolledToUnhydrated;
      if (!scrolledToUnhydrated) {
        if (list && isScrollableElement(list)) {
          const beforeTop = list.scrollTop;
          const step = Math.max(Math.min(list.clientHeight * 0.85, 600), 250);
          list.scrollTop = Math.min(list.scrollTop + step, list.scrollHeight);
          scrolledContainer = list.scrollTop !== beforeTop;
          if (list.scrollTop === lastScrollTop) stagnantScrolls++;
          else stagnantScrolls = 0;
          lastScrollTop = list.scrollTop;
        }
        if (!scrolledContainer) {
          const beforeY = window.scrollY;
          const docStep = Math.max(Math.min(window.innerHeight * 0.85, 600), 250);
          window.scrollBy(0, docStep);
          let movedDoc = window.scrollY !== beforeY;
          if (!movedDoc && document.body && document.body.scrollHeight > document.body.clientHeight + 20) {
            const beforeBodyTop = document.body.scrollTop;
            document.body.scrollTop = Math.min(document.body.scrollTop + docStep, document.body.scrollHeight);
            movedDoc = document.body.scrollTop !== beforeBodyTop;
          }
          if (!movedDoc) stagnantScrolls++;
          else stagnantScrolls = 0;
        }
      } else {
        stagnantScrolls = 0;
        if (list && isScrollableElement(list)) lastScrollTop = list.scrollTop;
      }
      const after = collectCards();
      rememberVisibleCards(found, after);
      if (after.length && !scrolledContainer && !unhydratedSlot) {
        try { after[after.length - 1].scrollIntoView({ behavior: "instant", block: "start" }); } catch (e) {}
      }
      const sleepDelay = (!scrolledContainer && !unhydratedSlot && stagnantScrolls > 0)
        ? rand(250, 400)
        : rand(420, 720);
      if (!(await cancellableSleep(sleepDelay, runId))) {
        completionReason = 'cancelled';
        break;
      }
      // A virtualized list needs to be walked to its end even when no new cards
      // hydrate in the current viewport; stop only after repeated no-motion rounds.
      if (stagnantScrolls >= 3 && stable >= stableLimit) {
        completionReason = 'noNewCards';
        break;
      }
    }
    // If loop ended without breaking for a specific reason and we haven't reached target
    if (!completionReason && found.size < target) {
      completionReason = 'roundLimit';
    }
    return makeCardsResult(Array.from(found.values()), completionReason || "");
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // Detail Pane Extraction
  // ──────────────────────────────────────────────────────────────────────────────

  function isSingleJobViewUrl(url) {
    return /\/jobs\/view\/\d+/i.test(String(url || ""));
  }

  function isSingleJobView() {
    return isSingleJobViewUrl(window.location.href);
  }

  function isCompanyJobsUrl(url = location.href) {
    return /^https:\/\/(?:[\w-]+\.)?linkedin\.com\/company\/[^/?#]+\/jobs/i.test(String(url || ""));
  }

  function isSavedJobsUrl(url = location.href) {
    return /^https:\/\/(?:[\w-]+\.)?linkedin\.com\/my-items\/saved-jobs/i.test(String(url || ""));
  }

  function isLinkedInHostUrl(url = location.href) {
    return /^https:\/\/(?:[\w-]+\.)?linkedin\.com\//i.test(String(url || ""));
  }

  function isSupportedListingUrl(url = location.href, startPageUrl = "", pendingEasyApply = null) {
    const raw = String(url || "");
    if (pendingEasyApply && (/\/jobs\/apply\//i.test(raw) || /openSDUIApplyFlow/i.test(raw))) {
      return true;
    }
    if (/^https:\/\/(?:[\w-]+\.)?linkedin\.com\/jobs\//i.test(raw) || isCompanyJobsUrl(raw) || isSavedJobsUrl(raw)) {
      return true;
    }
    if (startPageUrl && isLinkedInHostUrl(raw)) {
      return raw.split("#")[0] === String(startPageUrl).split("#")[0];
    }
    return false;
  }

  function resolveListingUrl(...candidates) {
    for (const u of candidates) {
      if (u && !isSingleJobViewUrl(u) && isLinkedInHostUrl(u)) {
        return String(u);
      }
    }
    return "";
  }

  function isSearchPageUrl() {
    return /\/jobs\/(?:search|collections)/i.test(window.location.href);
  }

  const FILTER_BAR_SELECTOR = '.jobs-search-filters, .search-reusables__filter-pill-group, [data-test-reusables-filters-bar]';

  function hasDetailHeaderAndAction(el) {
    if (!el) return false;
    const hasTitleOrCompany = queryAllDeep(
      "h1, .job-details-jobs-unified-top-card__job-title, .jobs-unified-top-card__job-title, a[href*='/company/']",
      el
    ).length > 0;
    const hasApplyAction = queryAllDeep(
      "button, a[href*='apply'], a[href*='openSDUIApplyFlow'], [data-view-name='job-apply-button'], .jobs-s-apply, .jobs-apply-button--applied, [data-control-name='jobdetails_topcard_applied']",
      el
    ).length > 0;
    return hasTitleOrCompany && hasApplyAction;
  }

  function getDetailRoot() {
    const containers = [
      ".jobs-search__job-details--container",
      ".jobs-search__job-details",
      ".scaffold-layout__detail",
      ".jobs-details__main-content",
      ".jobs-details",
      "[data-view-name*='job-detail']",
    ];
    let fallbackContainer = null;
    for (const sel of containers) {
      for (const n of queryAllDeep(sel)) {
        if (!isVisible(n)) continue;
        if (hasDetailHeaderAndAction(n)) return n;
        if (!fallbackContainer && sel !== "[data-view-name*='job-detail']") fallbackContainer = n;
      }
    }
    const listRoot = findListRoot();
    for (const sel of [".job-details-jobs-unified-top-card", "#job-details", "[data-testid='expandable-text-box']"]) {
      for (const n of queryAllDeep(sel)) {
        if (!isVisible(n)) continue;
        if (listRoot && listRoot.contains(n)) continue;
        const wrapper = n.closest(".jobs-search__job-details--container, .jobs-search__job-details, .scaffold-layout__detail, .jobs-details__main-content, .jobs-details, [data-view-name*='job-detail']");
        if (wrapper && isVisible(wrapper) && (!listRoot || !wrapper.contains(listRoot)) && hasDetailHeaderAndAction(wrapper)) return wrapper;
        let cur = n.parentElement;
        let bestAncestor = null;
        for (let i = 0; i < 10 && cur && cur !== document.body && cur !== document.documentElement; i++) {
          if (listRoot && (cur === listRoot || cur.contains(listRoot))) break;
          const r = cur.getBoundingClientRect ? cur.getBoundingClientRect() : null;
          if (window.innerWidth >= 700 && !isSingleJobView() && r && r.width > window.innerWidth * 0.78) break;
          const hasTitleOrCompany = queryAllDeep("h1, .job-details-jobs-unified-top-card__job-title, .jobs-unified-top-card__job-title, a[href*='/company/']", cur).length > 0;
          const hasApplyAction = queryAllDeep("button, a[href*='apply'], a[href*='openSDUIApplyFlow'], [data-view-name='job-apply-button'], .jobs-s-apply, .jobs-apply-button--applied, [data-control-name='jobdetails_topcard_applied']", cur).length > 0;
          if (hasTitleOrCompany && hasApplyAction) return cur;
          if (hasTitleOrCompany && !bestAncestor) bestAncestor = cur;
          cur = cur.parentElement;
        }
        if (bestAncestor) return bestAncestor;
      }
    }
    if (listRoot || (window.innerWidth >= 700 && !isSingleJobView())) {
      let best = null;
      let bestScore = 0;
      for (const el of queryAllDeep("div, section")) {
        if (!isVisible(el) || el.closest('header, nav, [role="navigation"], [role="dialog"]')) continue;
        if (listRoot && (listRoot.contains(el) || el.contains(listRoot))) continue;
        const rect = el.getBoundingClientRect();
        if (rect.left < window.innerWidth * 0.30 || rect.width < 260 || rect.height < 240) continue;
        const txt = clean(el.innerText || "");
        if (txt.length < 120) continue;
        const hasApplyOrCompany = queryAllDeep("a[href*='/company/'], button, a[href*='apply']", el).length > 0;
        if (!hasApplyOrCompany) continue;
        const jobLinks = queryAllDeep("a[href*='/jobs/view/'], a[href*='currentJobId=']", el).length;
        if (jobLinks > 2) continue;
        if (queryAllDeep("#job-details, h1, h2", el).length === 0 && !/\b(about the job|easy apply)\b/i.test(txt)) continue;
        if (/\b(try premium|get hired faster|career insights)\b/i.test(txt) && queryAllDeep("#job-details", el).length === 0) continue;
        const score = Math.min(txt.length, 4000) + (/\b(about the job|easy apply|apply)\b/i.test(txt) ? 1000 : 0);
        if (score > bestScore) { bestScore = score; best = el; }
      }
      if (best) return best;
    }
    return fallbackContainer;
  }

  function topCard(root) {
    if (!root) return null;
    const direct = queryAllDeep(".job-details-jobs-unified-top-card, .jobs-unified-top-card, .job-details-jobs-unified-top-card__content--two-pane", root)
      .find((el) => isVisible(el));
    if (direct) return direct;
    const jdSel = "#job-details, .jobs-description__content, [data-testid='expandable-text-box'], [data-view-name*='job-description']";
    const titleNode = queryAllDeep(
      "h1, .job-details-jobs-unified-top-card__job-title, .jobs-unified-top-card__job-title, [data-testid*='job-title' i], [data-view-name*='job-title' i], [role='heading']",
      root
    ).find((n) => isVisible(n) && !n.closest?.(jdSel) && !isUiNoiseTitle(clean(n.innerText || n.textContent)));
    const anchorNode = titleNode || queryAllDeep("a[href*='/company/']", root).find((n) => isVisible(n) && !n.closest?.(jdSel));
    let cursor = anchorNode;
    let companyAncestor = null;
    for (let i = 0; i < 8 && cursor && cursor !== root; i++) {
      const hasJd = queryAllDeep(jdSel, cursor).length > 0;
      const hasCompany = queryAllDeep("a[href*='/company/']", cursor).length > 0;
      const hasAction = queryAllDeep("button, a[href*='apply'], a[href*='openSDUIApplyFlow'], [data-view-name='job-apply-button'], .jobs-s-apply", cursor).length > 0;
      if (hasJd && companyAncestor) break;
      if (hasCompany && hasAction && !hasJd) return cursor;
      if (hasCompany && !hasJd && !companyAncestor) companyAncestor = cursor;
      cursor = cursor.parentElement;
    }
    return companyAncestor || (anchorNode ? anchorNode.parentElement || root : root);
  }

  function detailTitle(root) {
    if (!root) return "";
    const jdOrFooter = '[data-test-feedback], [class*="feedback" i], footer, #job-details, .jobs-description__content, [data-testid="expandable-text-box"], [data-view-name*="job-description"]';
    const isBadTitle = (txt) => {
      if (!txt || txt.length < 2 || txt.length > 180) return true;
      if (isUiNoiseTitle(txt)) return true;
      if (/\bhired \d+ people\b|\bschool alumni\b|\bconnections? work here\b|\bapplicants?\b|\bpeople clicked apply\b/i.test(txt)) return true;
      if (/^(?:just now|today|\d+\s+(?:minute|hour|day|week|month)s?\s+ago|remote|hybrid|on[- ]?site|full[- ]?time|part[- ]?time|internship|contract)$/i.test(txt)) return true;
      return false;
    };
    const selectors = [
      ".job-details-jobs-unified-top-card__job-title h1",
      ".job-details-jobs-unified-top-card__job-title",
      ".jobs-unified-top-card__job-title",
      "[data-testid*='job-title' i]",
      "[data-view-name*='job-title' i]",
      "h1.t-24",
      "h1",
      "[role='heading'][aria-level='1']",
      "[role='heading'][aria-level='2']",
      "h2",
    ];
    for (const sel of selectors) {
      for (const n of queryAllDeep(sel, root)) {
        if (!isVisible(n) || n.closest?.(jdOrFooter)) continue;
        // A heading inside a side dialog (e.g. "Send Feedback") is never the job title
        const ownerDialog = n.closest?.('[role="dialog"], dialog, [aria-modal="true"], .artdeco-modal');
        if (ownerDialog && !ownerDialog.matches('.jobs-easy-apply-modal, [data-test-modal-id="easy-apply-modal"], [data-testid*="easy-apply-modal" i], [data-view-name*="easy-apply" i]')) continue;
        const txt = clean(n.innerText || n.textContent);
        if (!isBadTitle(txt)) return txt;
      }
    }
    const headerScope = topCard(root) || root;
    for (const a of queryAllDeep("a[href*='/jobs/view/']", headerScope)) {
      if (!isVisible(a) || a.closest?.(jdOrFooter) || a.closest?.('[data-view-name="job-apply-button"]')) continue;
      if (/openSDUIApplyFlow/i.test(a.getAttribute?.("href") || "")) continue;
      const txt = clean(a.innerText || a.textContent);
      if (!isBadTitle(txt)) return txt;
    }
    const companyNames = new Set(
      queryAllDeep("a[href*='/company/']", headerScope)
        .map((a) => norm(a.innerText || a.textContent || ""))
        .filter(Boolean)
    );
    const firstCompanyLink = queryAllDeep("a[href*='/company/']", headerScope).find((a) => isVisible(a));
    const companyTop = firstCompanyLink?.getBoundingClientRect ? firstCompanyLink.getBoundingClientRect().top : Infinity;
    let bestTxt = "";
    let bestScore = -1;
    for (const el of queryAllDeep("[role='heading'], p, span, strong, div", headerScope)) {
      if (!isVisible(el) || el.closest?.(jdOrFooter) || el.closest?.("button, a[href*='/company/']")) continue;
      if (el.children && el.children.length > 2) continue;
      const txt = clean(el.innerText || el.textContent);
      if (isBadTitle(txt) || txt.length < 3 || txt.length > 120) continue;
      if (companyNames.has(norm(txt))) continue;
      if (/^[A-Z][A-Za-z .'-]+,\s*[A-Z][A-Za-z .'-]+/.test(txt) && /\b(India|Remote|Hybrid|On-site)\b/i.test(txt)) continue;
      const win = getElementDoc(el).defaultView || window;
      const fontSize = parseFloat(win.getComputedStyle?.(el)?.fontSize || "0") || 0;
      const rect = el.getBoundingClientRect ? el.getBoundingClientRect() : null;
      const aboveCompany = rect && Number.isFinite(companyTop) && rect.top <= companyTop + 4;
      if (fontSize < 17 && !aboveCompany) continue;
      const score = (fontSize >= 17 ? fontSize * 10 : 0) + (aboveCompany ? 50 : 0);
      if (score > bestScore) {
        bestScore = score;
        bestTxt = txt;
      }
    }
    if (bestTxt) return bestTxt;
    if (isSingleJobView() && typeof document !== "undefined" && document.title) {
      let dt = clean(document.title).replace(/^\(\d+\)\s*/, "").replace(/\s*[|\-–]\s*LinkedIn\s*$/i, "").trim();
      const parts = dt.split(/\s+\|\s+|\s+[-–]\s+/).map(clean).filter(Boolean);
      if (parts.length >= 2) dt = parts[0];
      if (dt && !/^(?:linkedin|jobs|sign in|log in)$/i.test(dt) && !isBadTitle(dt)) return dt;
    }
    return "";
  }

  function detailCompany(top, root) {
    const companySelectors = [
      ".job-details-jobs-unified-top-card__company-name a",
      ".jobs-unified-top-card__company-name a",
      ".job-details-jobs-unified-top-card__company-name",
      ".jobs-unified-top-card__company-name",
      "[data-testid*='company'] a",
      "[data-testid*='company']",
      "a[href*='/company/']",
    ];
    let company = firstText(top, companySelectors);
    if (!company && root && root !== top) {
      company = firstText(root, companySelectors);
    }
    if (!company && isSingleJobView()) {
      const mainScope = document.querySelector("main") || document;
      company = firstText(mainScope, companySelectors);
    }
    return clean(company.split("·")[0]);
  }

  const DESCRIPTION_SELECTORS = [
    "#job-details",
    ".jobs-description-content__text",
    ".jobs-description__content .jobs-box__html-content",
    ".jobs-box__html-content",
    ".jobs-description__content",
    ".jobs-description__container",
    "#job-description",
    "[class*='jobs-description']",
    "[data-testid='expandable-text-box']",
    "[data-view-name*='job-description']",
    "article",
  ];

  function collectDescriptionCandidates(root) {
    if (!root) return [];
    const candidates = [];
    const seen = new Set();
    const addCandidate = (node) => {
      if (!node || !node.isConnected || seen.has(node)) return;
      seen.add(node);
      candidates.push(node);
    };
    for (const sel of DESCRIPTION_SELECTORS) {
      for (const node of queryAllDeep(sel, root)) {
        addCandidate(node);
      }
    }
    for (const heading of queryAllDeep("h2, h3, h4, strong, span, p", root)) {
      if (!isVisible(heading)) continue;
      const hTxt = clean(heading.innerText || heading.textContent);
      if (!/^(?:about the job|job description|about this role)$/i.test(hTxt)) continue;
      const container = heading.closest("section, article, div");
      if (container && container !== root) {
        const cTxt = clean(container.innerText || container.textContent);
        if (cTxt.length >= 60 && cTxt.length <= 25000 && !/^(?:similar jobs|about the company)\b/i.test(cTxt)) {
          addCandidate(container);
        }
      }
      if (heading.nextElementSibling) {
        const sTxt = clean(heading.nextElementSibling.innerText || heading.nextElementSibling.textContent);
        if (sTxt.length >= 40) addCandidate(heading.nextElementSibling);
      }
    }
    return candidates;
  }

  function descriptionNode(root) {
    for (const node of collectDescriptionCandidates(root)) {
      const text = String(node.innerText || node.textContent || "").trim();
      if (text.length >= 40) return node;
    }
    return null;
  }

  function cleanDescriptionText(value) {
    let text = String(value || "").replace(/\r\n?/g, "\n").replace(/\u00a0/g, " ");
    text = text.replace(/\n?\s*(?:(?:\u2026|\.\.\.)\s*)?(?:report this job|(?:see|show)\s+more|more|show less|save|saved|apply|easy apply|show more options)\s*$/gi, "");
    text = text.replace(/^\s*(?:about the job|job description|description|about this role)\s*/i, "");
    return text.replace(/[ \t]+\n/g, "\n").replace(/\n{3,}/g, "\n\n").trim();
  }

  async function expandDescription(root, runId = null) {
    if (!root) return;
    const scope = descriptionNode(root) || root;
    const buttons = queryAllDeep("button, a[role='button'], span[role='button'], [role='button']", scope)
      .filter((el) => isVisible(el) && !el.closest("header, nav, [role='navigation']"))
      .filter((el) => {
        const label = clean(el.innerText || el.getAttribute("aria-label") || "");
        const aria = clean(el.getAttribute("aria-label") || "");
        return /^(?:(?:\u2026|\.\.\.)\s*)?(?:(?:see|show)\s+)?more$/i.test(label) || /(?:see|show)\s+more(?:\s+description)?$/i.test(aria);
      });
    for (const btn of buttons.slice(0, 2)) {
      try { btn.click(); } catch (e) {}
      if (!(await cancellableSleep(rand(220, 420), runId))) return;
    }
  }

  async function parseDescription(root, runId = null) {
    if (!root) return "";
    await expandDescription(root, runId);
    const candidates = collectDescriptionCandidates(root);
    let best = "";
    for (const node of candidates) {
      const inner = cleanDescriptionText(node.innerText || "");
      const full = cleanDescriptionText(node.textContent || "");
      let value = inner;
      if (full.length > inner.length && (inner.length < 200 || /\u2026|\.\.\.\s*$/.test(inner))) value = full;
      if (value.length > best.length) best = value;
    }
    return best.slice(0, 30000);
  }

  function clickCard(card, preferLink = false) {
    if (!card) return false;
    try { card.scrollIntoView({ behavior: "instant", block: "center" }); } catch (e) {}
    const link = (card.matches && card.matches('a[href*="/jobs/view/"], a[href*="currentJobId="]'))
      ? card
      : (card.querySelector ? card.querySelector('a[href*="/jobs/view/"], a[href*="currentJobId="]') : null);
    const isActionControlButton = (el) => {
      if (!el) return false;
      const label = `${el.getAttribute?.("aria-label") || ""} ${clean(el.innerText || el.textContent || "")}`;
      return /\b(dismiss|hide|close|remove|save|bookmark|more|options)\b/i.test(label);
    };
    const roleButtons = card.querySelectorAll ? Array.from(card.querySelectorAll("[role='button']")) : [];
    const safeRoleBtn = roleButtons.find(
      (c) => c && !isActionControlButton(c) && !c.matches?.("a[href*='/company/']") && !c.closest?.("a[href*='/company/']")
    ) || null;
    const titleOrLockup = [
      card.querySelector ? card.querySelector(".job-card-list__title") : null,
      card.querySelector ? card.querySelector(".job-card-container") : null,
      card.querySelector ? card.querySelector(".job-card-list__entity-lockup") : null,
      card.querySelector ? card.querySelector(".artdeco-entity-lockup") : null,
    ].find((c) => c && !c.matches?.("a[href*='/company/']") && !c.closest?.("a[href*='/company/']"));
    const containerHasCompanyLink = Boolean(titleOrLockup && titleOrLockup.querySelector?.("a[href*='/company/'], a[href*='/in/'], a[href*='/school/']"));
    const safeContainer = (preferLink || containerHasCompanyLink)
      ? (link || titleOrLockup || safeRoleBtn)
      : (titleOrLockup || link || safeRoleBtn);
    const clickable = safeContainer || link || card;
    if (!clickable) return false;
    const prevTarget = link && link.getAttribute("target");
    if (link && prevTarget) link.removeAttribute("target");
    const blockNonJobNav = (e) => {
      const anchor = e.target && e.target.closest && e.target.closest("a[href]");
      if (!anchor) return;
      const h = anchor.getAttribute("href") || "";
      if (/\/(company|in|school|feed|learning|premium|sales)\//i.test(h) && !/\/jobs\/view\/|currentJobId=/i.test(h)) {
        e.preventDefault();
        e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
      }
    };
    const preventHardNav = (e) => {
      const anchor = e.target && e.target.closest && e.target.closest("a[href]");
      if (!anchor) return;
      if (!e.defaultPrevented) e.preventDefault();
    };
    document.addEventListener("click", blockNonJobNav, true);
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
      document.removeEventListener("click", blockNonJobNav, true);
      window.removeEventListener("click", preventHardNav, false);
      if (link && prevTarget) {
        setTimeout(() => {
          try { link.setAttribute("target", prevTarget); } catch (e) {}
        }, 150);
      }
    }
    return true;
  }

  function titlesMatch(a, b) {
    const an = norm(a);
    const bn = norm(b);
    if (!an || !bn) return false;
    if (an === bn) return true;
    if (an.length >= 12 && bn.length >= 12 && (an.includes(bn) || bn.includes(an))) return true;
    const at = new Set(an.split(" ").filter((w) => w.length > 2));
    const bt = new Set(bn.split(" ").filter((w) => w.length > 2));
    if (!at.size || !bt.size) return false;
    let overlap = 0;
    for (const word of at) if (bt.has(word)) overlap++;
    return overlap / Math.min(at.size, bt.size) >= 0.6;
  }

  async function waitForDetail(card, timeoutMs = 8000, runId = null, prevTitle = "") {
    const id = getCardId(card);
    const fallback = cardFallback(card);
    const start = Date.now();
    const applyGraceDeadline = start + Math.min(timeoutMs, 2500);
    let root = null;
    let matched = false;
    while (Date.now() - start < timeoutMs && !isCancelled(runId)) {
      root = getDetailRoot();
      const top = topCard(root) || root;
      const title = detailTitle(top);
      const comp = detailCompany(top, root);
      const urlId = currentPageJobId();
      const idMatchesPane = Boolean(id && urlId === id);
      const titleMatches = Boolean(fallback.title && titlesMatch(title, fallback.title));
      const companyMatches = !fallback.company || !comp || titlesMatch(comp, fallback.company);
      const changedFromPrev = !prevTitle || norm(title) !== norm(prevTitle) || (Boolean(fallback.company) && Boolean(comp) && titlesMatch(comp, fallback.company));
      const titleAndCompanyMatch = Boolean(titleMatches && companyMatches && (changedFromPrev || !id || !urlId || Date.now() - start > 900));
      const desc = descriptionNode(root);
      const descLength = desc ? String(desc.innerText || desc.textContent || "").trim().length : 0;
      const singlePageReady = Boolean(isSingleJobView() && root && (clean(title) || descLength >= 40));
      matched = Boolean(root && (idMatchesPane || titleAndCompanyMatch || singlePageReady));
      if (matched && descLength >= 40) {
        const applyReady = detectApply(root, card).method !== "unknown" || isAlreadyAppliedInRightPane();
        if (applyReady || Date.now() >= applyGraceDeadline) return { root, matched: true };
      }
      if (matched && Date.now() - start > 2500) return { root, matched: true };
      if (!(await cancellableSleep(200, runId))) break;
    }
    return { root: getDetailRoot(), matched: Boolean(matched) };
  }

  async function waitForSingleJobViewReady(timeoutMs = 7000, runId = null) {
    const start = Date.now();
    while (Date.now() - start < timeoutMs && !isCancelled(runId)) {
      const root = getDetailRoot();
      if (root) {
        const title = detailTitle(topCard(root));
        const desc = descriptionNode(root);
        const descLen = desc ? String(desc.innerText || desc.textContent || "").trim().length : 0;
        const apply = detectApply(root, null);
        const alreadyApplied = isAlreadyAppliedInRightPane();
        if ((title || descLen >= 40) && (apply.method !== "unknown" || alreadyApplied || Date.now() - start > 2500)) {
          return root;
        }
      }
      if (!(await cancellableSleep(220, runId))) break;
    }
    return getDetailRoot();
  }

  function isFilterPillControl(el) {
    if (!el) return false;
    if (el.closest && el.closest(FILTER_BAR_SELECTOR)) return true;
    const aria = clean(el.getAttribute?.("aria-label") || "");
    const text = clean(el.innerText || "");
    return /\bfilter\b\.?$/i.test(aria) && !/apply to|apply for|openSDUIApplyFlow/i.test(`${aria} ${el.getAttribute?.("href") || ""}`) && text.length <= 30;
  }

  const EASY_APPLY_LABEL_RX = /\b(easy apply|continue applying|resume application)\b/i;

  function detectApply(root, card) {
    const scope = root || card;
    if (!scope) return { method: "unknown", externalUrl: "", button: null };
    // Don't exclude [role="dialog"] if the scope itself is or resides inside a dialog (detail pane in two-pane layout)
    const scopeInsideDialog = Boolean(scope && (scope.getAttribute?.("role") === "dialog" || scope.closest?.('[role="dialog"]')));
    const rawNodes = [
      ...queryAllDeep("button, a, [role='button']", scope),
      ...queryAllDeep("[data-view-name='job-apply-button']", scope),
    ].filter(
      (el) => isVisible(el) &&
        !el.closest('header, nav, [role="navigation"]') &&
        !isFilterPillControl(el) &&
        (scopeInsideDialog || !el.closest('[role="dialog"]')) &&
        !(el.tagName === "A" && /\/(company|in|school)\//i.test(el.getAttribute("href") || ""))
    );
    const nodes = [];
    const seenNodes = new Set();
    for (const rawEl of rawNodes) {
      const el = unwrapInteractiveApplyElement(rawEl) || rawEl;
      if (!seenNodes.has(el)) {
        seenNodes.add(el);
        nodes.push(el);
      }
    }

    // Primary: explicit "Easy Apply" / "Continue applying" / "Resume application" text/label or SDUI Easy Apply href
    for (const el of nodes) {
      const label = `${clean(el.innerText || el.textContent)} ${el.getAttribute?.("aria-label") || ""}`;
      if (/\b(?:learn more|what is|about easy apply)\b/i.test(label)) continue;
      const href = (el.getAttribute?.("href") || "").toLowerCase();
      if (EASY_APPLY_LABEL_RX.test(label) || (href.includes("opensduiapplyflow") && /\bapply\b/i.test(label))) {
        return { method: "easy_apply", externalUrl: "", button: el };
      }
    }

    // Secondary: data attributes and test IDs that LinkedIn uses for Easy Apply
    for (const el of nodes) {
      const testId = el.getAttribute("data-test-id") || el.getAttribute("data-testid") || "";
      const controlName = el.getAttribute("data-control-name") || "";
      const liveTest = el.getAttribute("data-live-test") || "";
      if (/easy.?apply/i.test(testId) || /easy.?apply/i.test(controlName) || /easy.?apply/i.test(liveTest)) {
        return { method: "easy_apply", externalUrl: "", button: el };
      }
    }

    // Standard external apply detection
    for (const el of nodes) {
      const text = clean(el.innerText || el.textContent);
      const aria = el.getAttribute("aria-label") || "";
      if (/^apply$/i.test(text) || /^apply to\b/i.test(aria) || /^apply for\b/i.test(aria)) {
        const href = el.tagName === "A" ? absUrl(el.getAttribute("href")) : "";
        const external = href && !/linkedin\.com/i.test(href) ? href : "";
        return { method: "confirmed_external", externalUrl: external, button: el };
      }
    }

    const externalLink = queryAllDeep("a[href]", scope).find((el) => {
      if (!isVisible(el)) return false;
      const label = clean(el.innerText || el.textContent);
      const href = absUrl(el.getAttribute("href"));
      return /apply on company|company website|apply externally/i.test(label) && href && !/linkedin\.com/i.test(href);
    });
    if (externalLink) {
      return { method: "confirmed_external", externalUrl: absUrl(externalLink.getAttribute("href")), button: externalLink };
    }

    // Tertiary: explicit Easy Apply classes; generic apply classes are external.
    for (const el of nodes) {
      const className = el.className || "";
      const label = `${clean(el.innerText || el.textContent)} ${el.getAttribute("aria-label") || ""}`;
      if (/\bjobs-easy-apply\b/i.test(className) || (/\bapply-button\b/i.test(className) && EASY_APPLY_LABEL_RX.test(label))) {
        return { method: "easy_apply", externalUrl: "", button: el };
      }
      if (/\bjobs-apply-button\b|\bapply-button\b/i.test(className) && /\bapply\b/i.test(label)) {
        return { method: "confirmed_external", externalUrl: "", button: el };
      }
    }

    // Fallback: check card for Easy Apply badge or aria-label
    if (card && (EASY_APPLY_LABEL_RX.test(card.innerText || card.textContent || "") || queryAllDeep('[aria-label*="Easy Apply" i]', card).length > 0)) {
      return { method: "easy_apply", externalUrl: "", button: null };
    }

    // Last resort: look for any visible apply-like button in the detail pane
    const anyApplyBtn = nodes.find((el) => {
      const label = `${clean(el.innerText || el.textContent)} ${el.getAttribute("aria-label") || ""}`.toLowerCase();
      return /\bapply\b/i.test(label) && !/save|share|report|flag/i.test(label);
    });
    if (anyApplyBtn) {
      const href = anyApplyBtn.tagName === "A" ? absUrl(anyApplyBtn.getAttribute("href")) : "";
      const external = href && !/linkedin\.com/i.test(href) ? href : "";
      return { method: "confirmed_external", externalUrl: external, button: anyApplyBtn };
    }

    return { method: "unknown", externalUrl: "", button: null };
  }

  function parseIndustry(topText, root) {
    const rx = /(software development|information technology|it services|internet|financial services|banking|investment banking|insurance|management consulting|consulting|accounting|e-learning|education management|higher education|professional training|staffing and recruiting|human resources|marketing and advertising|media and telecommunications|telecommunications|manufacturing|automotive|retail|consumer goods|healthcare|hospital|pharmaceuticals|biotechnology|medical devices|logistics and supply chain|transportation|real estate|construction|energy|oil and gas|renewables|hospitality|travel|airlines|legal services|government administration|non-profit|research|analytics|business consulting)/i;
    const segments = String(topText || "").split(/[·•|\n]/).map(clean).filter(Boolean);
    for (const seg of segments) if (rx.test(seg) && !/employees?|followers?|ago|applicants?/i.test(seg)) return seg.slice(0, 150);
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
    return { employee_count: employees ? employees[0] : "", followers: followers ? followers[0] : "" };
  }

  function isDomOrNonSerializable(val) {
    if (!val) return false;
    if (typeof val === "function") return true;
    if (typeof val !== "object") return false;
    if (typeof val.nodeType === "number") return true;
    if (typeof Element !== "undefined" && val instanceof Element) return true;
    if (typeof Node !== "undefined" && val instanceof Node) return true;
    if (typeof val.getBoundingClientRect === "function" || typeof val.querySelector === "function") return true;
    return false;
  }

  function sanitizeJobForMessaging(job) {
    if (!job || typeof job !== "object") return job;
    const cleanJob = {};
    for (const [key, value] of Object.entries(job)) {
      if (key === "apply_button" || key === "topText" || key === "directFromCardNoPane") continue;
      if (isDomOrNonSerializable(value)) continue;
      if (value && typeof value === "object") {
        try {
          JSON.stringify(value);
        } catch (e) {
          continue;
        }
      }
      cleanJob[key] = value;
    }
    return cleanJob;
  }

  async function parseDetail(root, card, paneMatched, fallbackOverride = null, runId = null) {
    const fallback = fallbackOverride || (card ? cardFallback(card) : { title: "", company: "", location: "", posted: "" });
    const top = topCard(root) || root;
    const rawTopText = top ? String(top.innerText || "") : "";
    const topText = rawTopText.replace(/\n\s*(?:about the job|job description|about this role)\b[\s\S]*$/i, "");
    const rootText = root ? String(root.innerText || "") : "";
    const urlId = currentPageJobId();
    const cardId = card ? getCardId(card) : "";
    const detailTitleText = root ? detailTitle(top) : "";
    const detailCompText = root ? detailCompany(top, root) : "";
    const titleMatches = !fallback.title || titlesMatch(detailTitleText, fallback.title);
    const companyMatches = !fallback.company || !detailCompText || titlesMatch(detailCompText, fallback.company);
    const urlMismatch = Boolean(cardId && urlId && cardId !== urlId);
    const paneUsable = Boolean(
      root &&
      ((paneMatched !== false && !urlMismatch) || (fallback.title && titleMatches && companyMatches))
    );

    let title = paneUsable ? clean(detailTitleText) : "";
    let company = paneUsable ? detailCompText : "";
    if (isUiNoiseTitle(title)) title = "";
    if (!title || (fallback.title && !titleMatches && paneMatched === false)) {
      title = isUiNoiseTitle(fallback.title) ? "" : fallback.title;
    }
    if (!company) company = fallback.company;

    let location = "";
    let posted = "";
    let applicants = "";
    let description = "";
    let industry = "";
    let verified = false;
    let counts = { employee_count: "", followers: "" };
    let apply = { method: "unknown", externalUrl: "", button: null };

    if (paneUsable) {
      location = firstText(top, [
        ".job-details-jobs-unified-top-card__bullet",
        ".jobs-unified-top-card__bullet",
        ".job-details-jobs-unified-top-card__primary-description-container .tvm__text",
        ".job-details-jobs-unified-top-card__tertiary-description-container .tvm__text",
        ".jobs-unified-top-card__primary-description",
        "[data-testid*='location' i]",
        "[data-view-name*='location' i]",
        "[class*='primary-description']",
      ]);
      posted = firstText(top, [".job-details-jobs-unified-top-card__posted-date", ".jobs-unified-top-card__posted-date"]);
      applicants = firstText(top, [".job-details-jobs-unified-top-card__applicant-count", ".jobs-unified-top-card__applicant-count"]);
      description = await parseDescription(root, runId);
      industry = parseIndustry(topText, root);
      counts = parseCounts(`${topText}\n${rootText}`);
      verified = Boolean(top && top.querySelector && top.querySelector('svg[aria-label*="Verified" i], [aria-label*="Verified" i], [data-test-icon*="verified" i]'));
      apply = detectApply(root, card);
      if (!location) {
        const sentenceStopwords = /\b(?:are|is|was|were|will|would|should|must|with|for|the|and|such|like|having|handling|looking|seeking|experience|knowledge|degree|skills|priority|areas|ideal|candidate)\b/i;
        for (const rawLine of topText.split(/\n+/)) {
          const line = clean(rawLine);
          if (!line || line.length > 100) continue;
          const m = line.match(/\b([A-Z][A-Za-z '-]{1,35},\s*[A-Z][A-Za-z '-]{1,35}(?:,\s*[A-Z][A-Za-z '-]{1,35})?)\b/);
          if (m && !sentenceStopwords.test(m[1])) {
            location = clean(m[1]);
            break;
          }
        }
      }
      if (!posted) { const m = topText.match(/\b(?:just now|today|\d+\s+(?:minute|hour|day|week|month)s?\s+ago)\b/i); if (m) posted = clean(m[0]); }
      if (!applicants) { const m = topText.match(/\b\d[\d,]*\s+(?:applicants?|people clicked apply)\b/i); if (m) applicants = clean(m[0]); }
    } else {
      location = fallback.location || "";
      posted = fallback.posted || "";
      verified = Boolean(
        fallback.verified ||
        (card && (
          (card.querySelector && card.querySelector('svg[aria-label*="Verified" i], [aria-label*="Verified" i], [data-test-icon*="verified" i]')) ||
          /\bwith verification\b/i.test(card.innerText || "")
        ))
      );
      apply = detectApply(null, card);
    }
    if (!location) location = fallback.location || "";
    if (!posted) posted = fallback.posted || "";

    const workModeMatch = `${location} ${topText} ${card?.innerText || ""}`.match(/\b(remote|hybrid|on[- ]?site)\b/i);
    const workMode = workModeMatch
      ? workModeMatch[1].toLowerCase().replace(/^on-?site$/, "On-site").replace(/^remote$/, "Remote").replace(/^hybrid$/, "Hybrid")
      : "";
    const companyAnchor = (top && top.querySelector("a[href*='/company/']")) ||
      (root && root.querySelector("a[href*='/company/']")) ||
      (isSingleJobView() ? document.querySelector("main a[href*='/company/']") : null) ||
      (card && card.querySelector && card.querySelector("a[href*='/company/']")) ||
      null;
    const companyUrl = companyAnchor ? absUrl(companyAnchor.getAttribute("href")).split("?")[0] : "";
    const id = cardId || urlId;
    const canonical = id ? `https://www.linkedin.com/jobs/view/${id}/` : window.location.href;
    const job_id = await makeJobId(company, title, canonical);

    return {
      jobId: id,
      job_id,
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
      easy_apply: apply.method === "easy_apply",
      apply_method: apply.method,
      apply_evidence: apply.externalUrl
        ? `Apply button present: ${apply.externalUrl}`
        : (apply.method === "easy_apply" ? "Easy Apply button found" : "No Apply button visible"),
      external_apply_url: apply.externalUrl || "",
      description,
      description_chars: description.length,
      topText,
      applicants: applicants.slice(0, 80),
      fetched_at: nowIso(),
    };
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // Eligibility & Profile Match
  // ──────────────────────────────────────────────────────────────────────────────

  function evaluateJobExperience(title, topText, description) {
    const text = `${title} ${topText} ${description}`.toLowerCase();
    if (/\b(senior|sr\.?|lead|principal|staff|manager|director|head of|vp|vice president)\b/i.test(title)) {
      return { eligible: false, reason: "Senior/Lead/Manager title" };
    }
    // Collect every explicit experience requirement, including ranges and reversed phrasing.
    const patterns = [
      /(\d+)\s*(?:\+|\s*[-–]\s*(\d+))?\s*(?:years?|yrs?)\s*(?:of\s*)?(?:experience|exp)/gi,
      /(?:experience|exp)\s*[:\-]?\s*(?:minimum|min|at least)?\s*(\d+)\s*(?:\+|\s*[-–]\s*(\d+))?\s*(?:years?|yrs?)/gi,
      /\b(?:minimum|min|at least)\s+(\d+)\+?\s*(?:years?|yrs?)/gi,
    ];
    let maxRequired = 0;
    for (const rx of patterns) {
      for (const m of text.matchAll(rx)) {
        const low = parseInt(m[1], 10);
        const high = m[2] ? parseInt(m[2], 10) : low;
        if (m[2] && low === 0 && high <= 2) continue;
        if (high > maxRequired) maxRequired = high;
      }
    }
    if (maxRequired > 1) return { eligible: false, reason: `Requires ${maxRequired}+ years experience` };
    return { eligible: true, reason: "0-1 yrs / Entry level" };
  }

  function evaluateAnalystResponsibilities(description) {
    const text = String(description || "").toLowerCase();
    if (text.length < 80) return { eligible: false, unknown: true, reason: "Description missing or too short to verify analyst responsibilities" };
    const groups = [
      /\b(sql|excel|power\s*bi|tableau|looker|pandas|numpy)\b/i,
      /\b(dashboards?|reporting|visuali[sz]ation|data analysis|data cleaning|data validation|data quality)\b/i,
      /\b(stakeholders?|business requirements?|insights?|kpis?|metrics|trend analysis|forecasting)\b/i,
    ];
    const hits = groups.filter((rx) => rx.test(text)).length;
    if (hits >= 2) return { eligible: true, unknown: false, reason: `${hits} analyst responsibility signals found` };
    return { eligible: false, unknown: false, reason: `Only ${hits} analyst responsibility signal(s); need at least 2` };
  }

  function evaluateProfileMatch(title, topText, description) {
    const text = `${title} ${topText} ${description}`.toLowerCase();
    const skillKeywords = [
      "sql", "python", "pandas", "numpy", "power bi", "dax", "tableau", "excel",
      "google analytics", "ga4", "looker", "a/b testing", "etl", "analytics",
      "data analysis", "business intelligence", "reporting", "visualization",
      "dashboard", "statistics", "statistical", "modeling", "machine learning",
      "growth", "product analytics", "marketing analytics", "ab testing",
    ];
    const matched = skillKeywords.filter((kw) => text.includes(kw));
    const score = Math.min(95, 60 + matched.length * 5);
    return { isSpecialMention: matched.length >= 6 && score >= 85, matchScore: score, matchedSkills: matched };
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // Easy Apply Automation (Form Fill, File Upload, Modal Navigation, Strict Verify)
  // ──────────────────────────────────────────────────────────────────────────────

  function highlightElement(el) {
    if (!el || !el.style) return;
    const prev = { outline: el.style.outline, boxShadow: el.style.boxShadow, zIndex: el.style.zIndex };
    el.style.outline = "3px solid #0a66c2";
    el.style.boxShadow = "0 0 0 4px rgba(10,102,194,0.3)";
    el.style.zIndex = "999999";
    setTimeout(() => {
      el.style.outline = prev.outline;
      el.style.boxShadow = prev.boxShadow;
      el.style.zIndex = prev.zIndex;
    }, 1200);
  }

  function dispatchClickSequence(el) {
    if (!el) return;
    const root = getElementDoc(el);
    const view = root.defaultView || window;
    el.focus?.({ preventScroll: true });
    el.dispatchEvent(new PointerEvent("pointerdown", { bubbles: true, cancelable: true, view }));
    el.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true, view }));
    el.dispatchEvent(new PointerEvent("pointerup", { bubbles: true, cancelable: true, view }));
    el.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true, view }));
    el.click();
  }

  function setNativeValue(input, value) {
    if (!input) return;
    const proto = Object.getPrototypeOf(input);
    const descriptor = Object.getOwnPropertyDescriptor(proto, "value") || Object.getOwnPropertyDescriptor(input, "value");
    if (descriptor && descriptor.set) descriptor.set.call(input, value);
    else input.value = value;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function getLabelText(el) {
    if (!el) return "";
    const doc = getElementDoc(el);
    const ariaLabel = el.getAttribute("aria-label") || "";
    if (ariaLabel.trim()) return ariaLabel.trim();
    const labelledBy = el.getAttribute("aria-labelledby") || "";
    if (labelledBy.trim() && doc.getElementById) {
      const lblParts = labelledBy.trim().split(/\s+/).map((id) => clean(doc.getElementById(id)?.innerText || doc.getElementById(id)?.textContent || "")).filter(Boolean);
      if (lblParts.length) return lblParts.join(" ").replace(/[\u2022*]\s*$/i, "").trim();
    }
    if (el.id) {
      try {
        const lbl = doc.querySelector(`label[for="${CSS.escape(el.id)}"]`);
        if (lbl && clean(lbl.innerText)) return clean(lbl.innerText);
      } catch (e) {}
    }
    const parentLabel = el.closest("label");
    if (parentLabel && clean(parentLabel.innerText)) {
      return clean(parentLabel.innerText).replace(/[\u2022*]\s*$/i, "").trim();
    }
    const fbEl = el.closest(".fb-dash-form-element, .fb-form-element, .artdeco-form-item, .jobs-easy-apply-form-element, fieldset");
    if (fbEl) {
      const lbl = fbEl.querySelector("label, legend, [class*='label'], [class*='title']");
      if (lbl && lbl !== el && !el.contains(lbl) && clean(lbl.innerText)) {
        return clean(lbl.innerText).replace(/[\u2022*]\s*$/i, "").trim();
      }
    }
    return clean(el.placeholder || el.name || "");
  }

  function getFieldErrorText(el) {
    if (!el) return "";
    const doc = getElementDoc(el);
    const errId = el.getAttribute("aria-describedby");
    if (errId) {
      const errEl = doc.getElementById ? doc.getElementById(errId) : null;
      if (errEl && clean(errEl.innerText)) return clean(errEl.innerText);
    }
    const fbEl = el.closest(".fb-dash-form-element, .fb-form-element, .artdeco-form-item");
    if (fbEl) {
      const err = fbEl.querySelector(".artdeco-inline-feedback--error, [role='alert']");
      if (err && clean(err.innerText)) return clean(err.innerText);
    }
    return "";
  }

  function unwrapInteractiveApplyElement(el) {
    if (!el) return null;
    const tag = (el.tagName || "").toUpperCase();
    const role = el.getAttribute?.("role") || "";
    if (tag === "BUTTON" || tag === "A") {
      return el;
    }
    if (role === "button") {
      const innerInteractive = queryAllDeep("button, a[href]", el).find(
        (child) => isVisible(child) && !child.disabled && child.getAttribute?.("aria-disabled") !== "true"
      );
      return innerInteractive || el;
    }
    const children = queryAllDeep('button, a[href], [role="button"]', el);
    const enabledChild = children.find(
      (child) => isVisible(child) && !child.disabled && child.getAttribute?.("aria-disabled") !== "true"
    );
    if (enabledChild) return enabledChild;
    if (children.length > 0) return null;
    return el;
  }

  function findEasyApplyButton() {
    const pickFromScope = (scope, twoPaneRightOnly = false) => {
      const scopeInsideDialog = Boolean(scope && (scope.getAttribute?.("role") === "dialog" || scope.closest?.('[role="dialog"]')));
      const listRoot = twoPaneRightOnly ? findListRoot() : null;
      const candidates = queryAllDeep('button, a, [role="button"], [data-view-name="job-apply-button"]', scope)
        .filter((el) => {
          if (!isVisible(el) || el.disabled || el.getAttribute("aria-disabled") === "true") return false;
          if (el.closest('header, nav, [role="navigation"]') || isFilterPillControl(el)) return false;
          if (!scopeInsideDialog && el.closest('[role="dialog"]')) return false;
          if (listRoot && listRoot.contains(el)) return false;
          if (el.tagName === "A" && /\/(company|in|school)\//i.test(el.getAttribute("href") || "")) return false;
          if (twoPaneRightOnly) {
            const rect = el.getBoundingClientRect();
            const minLeft = listRoot ? Math.max(window.innerWidth * 0.32, listRoot.getBoundingClientRect().right - 12) : window.innerWidth * 0.35;
            if (rect.left < minLeft) return false;
          }
          return true;
        });
      const primaryRx = /^(?:easy apply|continue applying|resume application)(?:\s+(?:to|for|on)\b.*)?$/i;
      let fallbackMatch = null;
      for (const rawEl of candidates) {
        const el = unwrapInteractiveApplyElement(rawEl);
        if (!el) continue;
        const text = clean(el.innerText || el.textContent);
        const aria = clean(el.getAttribute?.("aria-label") || "");
        const label = `${text} ${aria}`.trim();
        if (/\b(?:learn more|what is|about easy apply|help)\b/i.test(label)) continue;
        const href = (el.getAttribute?.("href") || "").toLowerCase();
        if (primaryRx.test(text) || primaryRx.test(aria) || (href.includes("opensduiapplyflow") && /\bapply\b/i.test(label))) {
          return el;
        }
        if (!fallbackMatch && EASY_APPLY_LABEL_RX.test(label)) {
          fallbackMatch = el;
        }
      }
      if (fallbackMatch) return fallbackMatch;
      for (const rawEl of candidates) {
        const el = unwrapInteractiveApplyElement(rawEl);
        if (!el) continue;
        const attrs = ["data-test-id", "data-testid", "data-control-name", "data-live-test", "data-view-name"]
          .map((name) => el.getAttribute?.(name) || rawEl.getAttribute?.(name) || "")
          .join(" ");
        if (/easy.?apply/i.test(attrs)) return el;
      }
      // LinkedIn's SDUI flow renders the entry CTA as a plain "Apply" button with no
      // "Easy Apply" text or href. Accept it only inside the job detail pane and only
      // when it is not an external "apply on company website" link.
      if (twoPaneRightOnly || isSingleJobView()) {
        const sduiCta = candidates.find((rawEl) => {
          const el = unwrapInteractiveApplyElement(rawEl);
          if (!el) return false;
          const text = clean(el.innerText || el.textContent);
          const aria = clean(el.getAttribute?.("aria-label") || "");
          if (!/^(?:apply|apply now|start application|submit application)$/i.test(text) && !/^(?:apply|apply now|start application|submit application)(?:\s+(?:to|for)\b.*)?$/i.test(aria)) return false;
          if (/apply on company|company website|apply externally|external/i.test(`${text} ${aria}`)) return false;
          const href = (el.getAttribute?.("href") || "").toLowerCase();
          if (href && !/linkedin\.com|\/jobs\//i.test(href)) return false;
          return true;
        });
        if (sduiCta) return unwrapInteractiveApplyElement(sduiCta) || sduiCta;
      }
      return null;
    };
    const rightPane = getDetailRoot();
    if (rightPane) {
      const inPane = pickFromScope(rightPane, false);
      if (inPane) return inPane;
    }
    return pickFromScope(document, window.innerWidth >= 700 && !isSingleJobView());
  }

  function findActiveEasyApplyContainer() {
    const strict = queryAllDeep('.jobs-easy-apply-modal, [data-test-modal-id="easy-apply-modal"], [data-testid*="easy-apply-modal" i], [data-view-name*="easy-apply" i]');
    for (const node of strict) {
      if (isVisible(node) && queryAllDeep("input, select, textarea, button, [role='button']", node).length > 0) {
        return { type: "modal", el: node };
      }
    }
    const modalBtnRx = /^(?:next|next\s+step|continue|continue\s+to\s+next\s+step|save\s*(&|and)\s*continue|proceed|review|review\s+your\s+application|submit(?:\s+application)?)$/i;
    const isModalNavButton = (b) => {
      if (!isVisible(b)) return false;
      if (b.matches?.('[data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-review-button], [data-live-test-easy-apply-submit-button]')) {
        return true;
      }
      const txt = clean(b.innerText || b.textContent || "");
      const aria = clean(b.getAttribute?.("aria-label") || "");
      return modalBtnRx.test(txt) || modalBtnRx.test(aria) || /^(?:continue to next step|review your application|submit application)/i.test(aria);
    };
    const hasModalNavBtn = (scope) => queryAllDeep('button, [role="button"], a[role="button"], a[href]', scope).some(isModalNavButton);
    const extractModalHeading = (node) => {
      const firstH = queryAllDeep("h1, h2, h3, h4, [role='heading'], .artdeco-modal__header", node).find((h) => isVisible(h));
      if (firstH) return clean(firstH.innerText || firstH.textContent || "");
      const shortTxt = queryAllDeep("p, span, div", node).find((el) => {
        if (!isVisible(el) || (el.children && el.children.length > 2)) return false;
        const t = clean(el.innerText || el.textContent || "");
        return t.length >= 4 && t.length <= 90;
      });
      return clean(shortTxt?.innerText || shortTxt?.textContent || "");
    };
    // A dialog is only an Easy Apply modal when it is not one of LinkedIn's side
    // dialogs (feedback, messaging, alerts, consent) — those also carry a "Submit"
    // button and were previously mistaken for the apply modal.
    const NON_APPLY_DIALOG_RX = /send feedback|help us improve|how (?:are|were) these|are these results helpful|rate these results|feedback|messaging|share this|share|report this|job preferences|job alert|set alert|save this search|sign in|sign up|cookie|consent|gdpr|privacy|newsletter|subscribe|notifications/i;
    const isNonApplyDialog = (node) => {
      const heading = extractModalHeading(node);
      if (heading && NON_APPLY_DIALOG_RX.test(heading)) return true;
      const aria = clean(node.getAttribute("aria-label") || node.getAttribute("aria-labelledby") || "");
      if (aria && NON_APPLY_DIALOG_RX.test(aria)) return true;
      if (queryAllDeep("input, select, textarea", node).length === 0) {
        const ownText = clean(node.innerText || node.textContent || "").slice(0, 400);
        if (NON_APPLY_DIALOG_RX.test(ownText)) return true;
      }
      return false;
    };

    const dialogs = queryAllDeep('[role="dialog"], dialog, [aria-modal="true"], .artdeco-modal');
    for (let i = dialogs.length - 1; i >= 0; i--) {
      const node = dialogs[i];
      if (!isVisible(node) || node.closest("header, nav")) continue;
      if (queryAllDeep("#job-details, .jobs-description__content", node).length > 0) continue;
      if (isNonApplyDialog(node)) continue;
      const heading = extractModalHeading(node);
      const aria = clean(node.getAttribute("aria-label") || "");
      const hasFormFields = queryAllDeep("input, select, textarea", node).length > 0;
      // "Submit"/"Next" text alone is not evidence of an apply modal (feedback and
      // messaging dialogs have them too) — require an Easy Apply control or apply
      // wording plus a real form.
      const strictEasyApplyBtn = queryAllDeep('button, [role="button"], a[role="button"], a[href]', node).some((b) =>
        isVisible(b) && b.matches?.('[data-easy-apply-next-button], [data-live-test-easy-apply-next-button], [data-live-test-easy-apply-review-button], [data-live-test-easy-apply-submit-button], [data-test-modal-id="easy-apply-modal"]')
      );
      const applyWording = /apply|application|contact info|resume|additional questions|work authorization/i.test(`${heading} ${aria}`);
      if (strictEasyApplyBtn || (applyWording && (hasFormFields || queryAllDeep("button, [role='button']", node).length > 0))) {
        return { type: "dialog", el: node };
      }
    }
    const seenIframes = new Set();
    for (const node of [
      ...queryAllDeep('iframe[src*="easyApply"], iframe[src*="apply"]', document),
      ...queryAllDeep("iframe", document),
    ]) {
      if (!node || seenIframes.has(node)) continue;
      seenIframes.add(node);
      const meta = `${node.getAttribute?.("src") || ""} ${node.getAttribute?.("title") || ""} ${node.getAttribute?.("aria-label") || ""} ${node.id || ""} ${node.name || ""}`;
      if (!/easyapply|openSDUIApplyFlow|\/jobs\/apply\/|\bapply\b/i.test(meta)) continue;
      if (isVisible(node) && queryAllDeep("input, select, textarea, button", node).length > 0) {
        return { type: "iframe", el: node };
      }
    }
    if (/\/apply\/|openSDUIApplyFlow/i.test(window.location.href)) {
      for (const container of queryAllDeep("main form, .jobs-easy-apply-content, [data-view-name*='apply' i], [data-testid*='apply' i], form, main, #interop-outlet")) {
        if (!isVisible(container) || container.closest?.("header, nav")) continue;
        if (hasModalNavBtn(container)) return { type: "inline-apply-route", el: container };
      }
    }
    if (window.top && window !== window.top) {
      for (const container of queryAllDeep("form, main")) {
        if (!isVisible(container) || isNonApplyDialog(container)) continue;
        if (hasModalNavBtn(container)) return { type: "iframe-body", el: container };
      }
      if (document.body && isVisible(document.body) && !isNonApplyDialog(document.body)) {
        const heading = extractModalHeading(document.body);
        const hasFields = queryAllDeep('input:not([type="hidden"]), select, textarea', document.body).some(isVisible);
        if (hasModalNavBtn(document.body) || (/apply|contact info|resume|additional questions|work authorization/i.test(heading) && hasFields)) {
          return { type: "iframe-body", el: document.body };
        }
      }
    }
    // React / SDUI portal modal without role="dialog"
    if (document.body && document.body.children) {
      const listRoot = findListRoot();
      for (const child of Array.from(document.body.children).reverse()) {
        if (!isVisible(child) || /^(HEADER|NAV|MAIN|FOOTER|SCRIPT|STYLE)$/i.test(child.tagName)) continue;
        if (listRoot && (child === listRoot || child.contains(listRoot))) continue;
        if (queryAllDeep("#job-details, .jobs-description__content", child).length > 0) continue;
        const heading = extractModalHeading(child);
        if (isNonApplyDialog(child)) continue;
        if (/apply|contact info|resume|additional questions|work authorization/i.test(heading) && hasModalNavBtn(child)) {
          return { type: "dialog", el: child };
        }
      }
    }
    return null;
  }

  function isAlreadyAppliedInRightPane() {
    const rightPane = getDetailRoot();
    if (!rightPane) return false;
    const jdExclude = "#job-details, #job-description, .jobs-description__content, .jobs-box__html-content, [data-testid='expandable-text-box'], [data-view-name*='job-description']";
    const top = topCard(rightPane) || rightPane;
    const scopes = top && top !== rightPane ? [top, rightPane] : [rightPane];
    for (const scope of scopes) {
      const appliedIndicator = queryAllDeep(
        '.jobs-apply-button--applied, [data-control-name="jobdetails_topcard_applied"], .artdeco-inline-feedback--success, .jobs-s-apply__application-link, .artdeco-button--disabled',
        scope
      ).find((b) => isVisible(b) && !b.closest(jdExclude) && /\b(applied|already applied|application submitted)\b/i.test(`${clean(b.innerText || b.textContent)} ${b.getAttribute("aria-label") || ""}`));
      if (appliedIndicator) return true;
      const topBadge = queryAllDeep("span, div, p", scope).find(
        (el) => isVisible(el) && !el.closest(jdExclude) && /^\s*(?:applied(?:\s+on\b.*)?|application submitted)\s*$/i.test(clean(el.innerText || el.textContent))
      );
      if (topBadge) return true;
    }
    return false;
  }

  function checkLinkedInSubmitConfirmation() {
    if (/\/post-apply\//i.test(window.location.href)) return true;
    const appliedToasts = queryAllDeep('.artdeco-toast-item, [data-test-toast]', document)
      .filter((t) => isVisible(t) && /application.*submitted|your application was sent|applied successfully/i.test(t.innerText || t.textContent || ""));
    if (appliedToasts.length > 0) return true;

    const appliedBanner = queryAllDeep('[data-test-applied-banner], .jobs-applied-banner, .jobs-application-success, [data-test-modal-id="post-apply-modal"]', document)
      .find((b) => isVisible(b));
    if (appliedBanner) return true;

    const dialogs = queryAllDeep('[role="dialog"], dialog, .artdeco-modal', document).filter((d) => isVisible(d));
    for (const d of dialogs) {
      const texts = queryAllDeep("h1, h2, h3, [role='heading'], p", d)
        .map((n) => clean(n.innerText || n.textContent || ""))
        .filter(Boolean);
      if (texts.some((t) => /application sent|your application was sent|application submitted/i.test(t))) return true;
    }

    return isAlreadyAppliedInRightPane();
  }

  function dismissForeignModals() {
    for (const m of queryAllDeep('[role="dialog"], .artdeco-modal')) {
      if (!isVisible(m)) continue;
      if (m.matches('.jobs-easy-apply-modal, [data-test-modal-id="easy-apply-modal"]')) continue;
      const txt = (m.innerText || "").toLowerCase();
      // Side dialogs (feedback, consent, alerts) overlay the apply modal and swallow clicks
      if (/cookie|consent|gdpr|privacy|marketing|newsletter|sign.?up|send feedback|help us improve|how (?:are|were) these|rate these results/i.test(txt)) {
        const closeBtn = queryAllDeep('button[aria-label="Dismiss"], button[aria-label="Close"], button[data-test-modal-close-btn]', m)[0];
        if (closeBtn) closeBtn.click();
      }
    }
  }

  async function closeAndDiscardEasyApplyModal(runId = null) {
    const curModal = findActiveEasyApplyContainer()?.el;
    if (!curModal) return false;
    const closeBtn = queryAllDeep('button[aria-label="Dismiss"], button[aria-label="Close"], button[data-test-modal-close-btn]', curModal)[0];
    if (closeBtn) closeBtn.click();
    await cancellableSleep(450, runId);
    if (isCancelled(runId)) return false;
    const discardScopes = queryAllDeep('[role="dialog"], .artdeco-modal')
      .filter((scope) => isVisible(scope) && (scope === curModal || /\bdiscard\b/i.test(clean(scope.innerText))));
    const discardBtn = discardScopes.flatMap((scope) => queryAllDeep('button[data-control-name="discard_application_confirm_btn"], button.artdeco-modal__confirm-dialog-btn, button', scope))
      .find((b) => isVisible(b) && (b.matches('[data-control-name="discard_application_confirm_btn"]') || /^discard$/i.test(clean(b.innerText))));
    if (discardBtn) discardBtn.click();
    await cancellableSleep(250, runId);
    return true;
  }

  async function fillTypeaheadField(input, valueToType, log, runId = null) {
    setNativeValue(input, valueToType.split(",")[0].trim());
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));

    const waitUntil = Date.now() + 1400;
    while (Date.now() < waitUntil && !isCancelled(runId)) {
      if (!(await cancellableSleep(220, runId))) return false;
      const opts = queryAllDeep('[role="option"], .basic-typeahead__selectable, [role="listbox"] li, [class*="typeahead"] li').filter((o) => isVisible(o));
      if (opts.length > 0) {
        const valLow = valueToType.split(",")[0].trim().toLowerCase();
        const match = opts.find((o) => (o.innerText || "").toLowerCase().includes(valLow)) || opts[0];
        dispatchClickSequence(match);
        if (log) log(`[Typeahead] Selected "${clean(match.innerText).slice(0, 40)}"`, "info");
        return true;
      }
    }
    if (isCancelled(runId)) return false;
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "ArrowDown" }));
    input.dispatchEvent(new KeyboardEvent("keydown", { bubbles: true, key: "Enter" }));
    return false;
  }

  function clickCheckableInput(input) {
    const doc = getElementDoc(input);
    let lbl = input.closest("label");
    if (!lbl && input.id && doc.querySelector) {
      try { lbl = doc.querySelector(`label[for="${CSS.escape(input.id)}"]`); } catch (e) {}
    }
    const target = isVisible(input) ? input : (lbl || input);
    dispatchClickSequence(target);
    if (!input.checked && lbl && target !== lbl) dispatchClickSequence(lbl);
    if (!input.checked) {
      try {
        input.checked = true;
        input.dispatchEvent(new Event("input", { bubbles: true }));
        input.dispatchEvent(new Event("change", { bubbles: true }));
      } catch (e) {}
    }
    return input.checked;
  }

  async function uploadResumeToFileInput(fileInput, resumePayload, runId = null) {
    if (!fileInput || !resumePayload?.base64) return { success: false, error: "Missing file input or resume PDF" };
    try {
      const binary = atob(resumePayload.base64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      const root = getElementDoc(fileInput);
      const win = root.defaultView || window;
      const FileCtor = win.File || File;
      const DataTransferCtor = win.DataTransfer || DataTransfer;
      const file = new FileCtor([bytes], resumePayload.filename || "resume.pdf", {
        type: resumePayload.mimeType || "application/pdf",
      });
      const dt = new DataTransferCtor();
      dt.items.add(file);
      fileInput.files = dt.files;
      fileInput.dispatchEvent(new Event("input", { bubbles: true }));
      fileInput.dispatchEvent(new Event("change", { bubbles: true }));
      await cancellableSleep(450, runId);
      return { success: Boolean(fileInput.files && fileInput.files.length > 0), filename: file.name };
    } catch (err) {
      return { success: false, error: err.message };
    }
  }

  async function attachResumePdfIfPresent(modal, log, { jobUrl, jobTitle, company, skills, runId }) {
    try {
      const allFileInputs = queryAllDeep('input[type="file"]', modal);
      const fileInput = allFileInputs.find((el) =>
        /resume|cv|upload|pdf/i.test(`${el.getAttribute?.("accept") || ""} ${el.getAttribute?.("aria-label") || ""} ${el.id || ""} ${getLabelText(el)}`)
      ) || (allFileInputs.length === 1 ? allFileInputs[0] : null);
      if (!fileInput) return { filename: "" };
      if (fileInput.files && fileInput.files.length > 0) {
        return { filename: fileInput.files[0].name };
      }
      const resumeRes = await safeSendMessage({
        type: "GET_RESUME_PDF",
        payload: { url: jobUrl, jobUrl, company, role: jobTitle, jobTitle, skills },
      }, { essential: true });
      if (!resumeRes?.resume?.base64) {
        log("[Resume] Bridge offline or no PDF found for auto-upload.", "warn");
        return { filename: "", missing: true };
      }
      const up = await uploadResumeToFileInput(fileInput, resumeRes.resume, runId);
      if (up.success) {
        log(`[Resume] Attached ${up.filename} (${resumeRes.resume.match_reason || resumeRes.resume.kind || "matched"})`, "success");
        return { filename: up.filename };
      }
      log(`[Resume] Could not attach PDF automatically: ${up.error || "blocked"}`, "warn");
      return { filename: resumeRes.resume.filename || "", error: up.error };
    } catch (e) {
      return { filename: "" };
    }
  }

  function findQaAnswer(qaMemory, questionText) {
    if (!Array.isArray(qaMemory) || !qaMemory.length) return "";
    const cleanQ = String(questionText || "").replace(/[*:]/g, " ").replace(/\s+/g, " ").trim().toLowerCase();
    if (cleanQ.length < 2) return "";
    for (const item of qaMemory) {
      if (!item || !item.answer) continue;
      const phrases = Array.isArray(item.phrases) && item.phrases.length
        ? item.phrases
        : (item.question ? [item.question] : []);
      for (const p of phrases) {
        const needle = String(p || "").trim().toLowerCase();
        if (!needle) continue;
        if (cleanQ.includes(needle) || needle.includes(cleanQ)) {
          return String(item.answer).trim();
        }
      }
    }
    return "";
  }

  async function fillAndSolveLinkedInStep(modal, jobTitle, company, userProfile, qaMemory, log, forceScreenshot = false, jobUrl = "", skills = "", runId = null) {
    if (isCancelled(runId)) return { errMsgs: [], unresolvedLabels: [], aiClickText: "", attachedResume: "" };
    const resAttach = await attachResumePdfIfPresent(modal, log, { jobUrl, jobTitle, company, skills, runId });
    if (isCancelled(runId)) return { errMsgs: [], unresolvedLabels: [], aiClickText: "", attachedResume: resAttach.filename || "" };

    const unresolvedFields = [];
    let filledCount = 0;

    // 1. Text / Numeric Inputs / Typeaheads
    const inputs = queryAllDeep('input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="file"]), textarea', modal);
    for (const input of inputs) {
      if (isCancelled(runId)) return { errMsgs: [], unresolvedLabels: [], aiClickText: "", attachedResume: resAttach.filename || "" };
      if (!isVisible(input)) continue;
      const label = getLabelText(input);
      const q = label.toLowerCase();
      const currentVal = (input.value || "").trim();
      const errTxt = getFieldErrorText(input).toLowerCase();
      const isErrored = input.getAttribute("aria-invalid") === "true" || Boolean(errTxt);
      if (currentVal && !isErrored) continue;

      const wantsPureNumber = input.type === "number" || /whole number|decimal number|numeric|enter a number/i.test(`${q} ${errTxt}`);
      const ctcVal = (userProfile.ctc || "").replace(/[^\d.]/g, "");
      const noticeVal = (userProfile.notice || "").replace(/[^\d]/g, "");

      let chosen = null;
      const isCombo = input.getAttribute("role") === "combobox" || input.getAttribute("aria-autocomplete") === "list";

      if (q.includes("city") || q.includes("location")) {
        const loc = userProfile.location || "";
        if (loc && (isCombo || /typeahead|location/i.test(input.id || input.className || ""))) {
          await fillTypeaheadField(input, loc, log, runId);
          filledCount++;
          continue;
        }
        chosen = loc;
      } else if (q.includes("phone") || q.includes("mobile")) {
        chosen = wantsPureNumber ? (userProfile.phone || "").replace(/[^\d]/g, "").slice(-10) : (userProfile.phone || "");
      } else if (q.includes("email")) {
        chosen = userProfile.email || "";
      } else if (q.includes("first name")) {
        chosen = userProfile.firstName || "";
      } else if (q.includes("last name")) {
        chosen = userProfile.lastName || "";
      } else if (q.includes("full name") || q === "name") {
        chosen = userProfile.fullName || `${userProfile.firstName || ""} ${userProfile.lastName || ""}`.trim();
      } else if (q.includes("linkedin")) {
        chosen = userProfile.linkedIn || "";
      } else if (q.includes("github") || q.includes("website") || q.includes("portfolio")) {
        chosen = userProfile.portfolio || "";
      } else if (q.includes("headline")) {
        chosen = userProfile.headline || "";
      } else if (q.includes("current company") || q.includes("employer") || q.includes("organization")) {
        chosen = userProfile.currentCompany || "";
      } else if (q.includes("current title") || q.includes("current role") || q.includes("designation")) {
        chosen = userProfile.currentTitle || "";
      } else if (/(university|college|institute|school)/i.test(q)) {
        chosen = userProfile.college || "";
      } else if (/(degree|qualification)/i.test(q)) {
        chosen = userProfile.degree || "";
      } else if (/(major|branch|field of study|discipline|stream)/i.test(q)) {
        chosen = userProfile.branch || "";
      } else if (q === "state" || q.includes("state/province")) {
        chosen = userProfile.state || "";
      } else if (q === "country" || q.includes("country/region")) {
        chosen = userProfile.country || "India";
      } else if (/(postal|zip|pin\s*code|pincode)/i.test(q)) {
        chosen = userProfile.postalCode || "";
      } else if (q.includes("cgpa") || q.includes("gpa")) {
        chosen = userProfile.cgpa || "";
      } else if (q.includes("percentage") || q.includes("marks")) {
        chosen = userProfile.percentage || "";
      } else if (q.includes("graduation") || q.includes("passing year")) {
        chosen = userProfile.graduationYear || "";
      } else if (q.includes("notice")) {
        chosen = noticeVal;
      } else if (q.includes("current ctc") || q.includes("current salary")) {
        chosen = userProfile.currentCtc || "";
      } else if (q.includes("expected ctc") || q.includes("expected salary") || q.includes("compensation") || q.includes("ctc")) {
        const annualCtc = ctcVal ? String(Number(ctcVal) * 100000) : "";
        chosen = /lpa|lakh/i.test(q) ? ctcVal : (/annual|year|inr/i.test(q) ? annualCtc : ctcVal);
      } else if (q.includes("how did you hear") || q.includes("source")) {
        chosen = "LinkedIn";
      } else if (input.tagName.toLowerCase() === "textarea" && /(cover letter|message to|note to|hiring|about yourself|why.*company|why.*role|why.*join|additional\s+(info|comments|notes)|summary|describe)/i.test(q)) {
        chosen = `Excited to contribute as ${jobTitle} at ${company}.`;
      } else if (!isErrored || !currentVal) {
        // Never invent skill-year or tool-proficiency answers; use Q&A evidence only.
        const qaAns = findQaAnswer(qaMemory, q);
        if (qaAns) chosen = wantsPureNumber ? (qaAns.match(/[\d.]+/)?.[0] || "") : qaAns;
      }

      if (chosen !== null && chosen !== "" && (!isErrored || chosen !== currentVal)) {
        setNativeValue(input, chosen);
        filledCount++;
      } else if (currentVal && !isErrored) {
        filledCount++;
      } else {
        unresolvedFields.push({
          idx: unresolvedFields.length,
          el: input,
          label: label || "Unnamed input",
          type: wantsPureNumber ? "number" : (input.type || "text"),
          currentValue: currentVal,
          error: errTxt,
          required: input.required || input.getAttribute("aria-required") === "true" || isErrored,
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
      // Never invent answers for authorization, visa, relocation, consent, degree, or hybrid/on-site.
      // These require verified profile/Q&A evidence or manual review.
      if (q.includes("notice") && userProfile.notice) {
        const noticeDays = String(userProfile.notice).match(/\d+/);
        if (noticeDays && pickOpt((o) => new RegExp(`\\b${noticeDays[0]}\\b`).test(o.text))) continue;
      }
      // Never invent Excel/language/skill-year answers; use Q&A evidence or leave for review.
      const qaSel = findQaAnswer(qaMemory, q);
      if (qaSel && pickOpt((o) => o.text.toLowerCase().includes(qaSel.toLowerCase()))) continue;

      unresolvedFields.push({ idx: unresolvedFields.length, el: sel, label: label || "Dropdown", type: "select", options: opts, error: errTxt, required: sel.required || sel.getAttribute("aria-required") === "true" || Boolean(errTxt) });
    }

    // 2B. Custom ARIA Dropdowns
    for (const dd of queryAllDeep('button[aria-haspopup="listbox"], [role="combobox"]:not(input):not(select), div[aria-haspopup="listbox"]', modal)) {
      if (!isVisible(dd) || dd.disabled) continue;
      const curTxt = clean(dd.innerText || "");
      const errTxt = getFieldErrorText(dd);
      if (curTxt && !/^(select an option|select|choose|--)/i.test(curTxt) && !errTxt) continue;

      const label = getLabelText(dd);
      const q = label.toLowerCase();
      dispatchClickSequence(dd);
      if (!(await cancellableSleep(320, runId))) break;
      const opts = queryAllDeep('[role="option"], [role="listbox"] li, .artdeco-dropdown__item').filter((o) => isVisible(o));
      if (opts.length > 0) {
        let pick = null;
        if (q.includes("country") || q.includes("phone")) pick = opts.find((o) => /india|\+91/i.test(o.innerText || ""));
        else if (q.includes("notice") && userProfile.notice) {
          const noticeDays = String(userProfile.notice).match(/\d+/);
          if (noticeDays) pick = opts.find((o) => new RegExp(`\\b${noticeDays[0]}\\b`).test(o.innerText || ""));
        }
        // Only use saved Q&A evidence; never guess authorization, visa, relocation, degree, or skill answers.
        if (!pick) {
          const qaAria = findQaAnswer(qaMemory, q);
          if (qaAria) pick = opts.find((o) => (o.innerText || "").toLowerCase().includes(qaAria.toLowerCase()));
        }
        if (pick) {
          dispatchClickSequence(pick);
          filledCount++;
          await cancellableSleep(150, runId);
        } else {
          // Close dropdown safely without clicking document.body / modal overlay
          closeOpenDropdownSafely(dd, modal);
          unresolvedFields.push({
            idx: unresolvedFields.length,
            el: dd,
            label: label || "Custom dropdown",
            type: "aria-dropdown",
            options: opts.map((o) => clean(o.innerText)).filter(Boolean).slice(0, 20),
            currentValue: curTxt,
            error: errTxt,
            required: dd.getAttribute("aria-required") === "true" || Boolean(errTxt),
          });
        }
      } else {
        unresolvedFields.push({ idx: unresolvedFields.length, el: dd, label: label || "Dropdown", type: "dropdown", currentValue: curTxt, error: errTxt, required: dd.getAttribute("aria-required") === "true" || Boolean(errTxt) });
      }
    }

    // 3. Radio Groups
    const radioGroups = new Map();
    for (const r of queryAllDeep('input[type="radio"]', modal)) {
      const key = r.name || (r.closest("fieldset") ? `fs-${Array.from(queryAllDeep("fieldset", modal)).indexOf(r.closest("fieldset"))}` : "");
      if (!key) continue;
      if (!radioGroups.has(key)) radioGroups.set(key, []);
      radioGroups.get(key).push(r);
    }
    for (const group of radioGroups.values()) {
      if (group.length < 2 || group.some((r) => r.checked)) continue;
      const box = group[0].closest("fieldset, .fb-form-element, .fb-dash-form-element") || group[0].parentElement;
      const legend = clean(box?.innerText || "");
      const low = legend.toLowerCase();
      const optionTexts = group.map((r) => clean(r.closest("label")?.innerText || r.value || ""));
      const pickRadio = (needle) => {
        const match = group.find((r) => (r.closest("label")?.innerText || r.value || "").toLowerCase().includes(needle));
        if (match) { clickCheckableInput(match); filledCount++; return true; }
        return false;
      };
      // Never invent authorization, visa, relocation, degree, or consent answers; use Q&A evidence only.
      const qaRad = findQaAnswer(qaMemory, low);
      if (qaRad && pickRadio(qaRad.toLowerCase())) continue;
      const groupRequired = group.some((r) => r.required || r.getAttribute("aria-required") === "true") || group[0].closest("fieldset")?.getAttribute("aria-required") === "true";
      unresolvedFields.push({ idx: unresolvedFields.length, group, label: legend.split("\n")[0].slice(0, 120) || "Radio choice", type: "radio", options: optionTexts, required: groupRequired });
    }

    // 3B. Custom ARIA [role="radiogroup"]
    for (const rg of queryAllDeep('[role="radiogroup"]', modal)) {
      if (!isVisible(rg)) continue;
      const ariaRadios = queryAllDeep('[role="radio"]', rg).filter((r) => isVisible(r));
      if (ariaRadios.length < 2 || ariaRadios.some((r) => r.getAttribute("aria-checked") === "true")) continue;
      const legend = clean(rg.innerText || getLabelText(rg) || "");
      const low = legend.toLowerCase();
      let needle = "";
      const qaAriaRad = findQaAnswer(qaMemory, low);
      if (qaAriaRad) needle = qaAriaRad.toLowerCase();
      if (needle) {
        const match = ariaRadios.find((r) => (r.innerText || r.getAttribute("aria-label") || "").toLowerCase().includes(needle));
        if (match) { dispatchClickSequence(match); filledCount++; continue; }
      }
      unresolvedFields.push({
        idx: unresolvedFields.length,
        ariaGroup: ariaRadios,
        label: legend.slice(0, 120) || "Choice",
        type: "aria-radio",
        options: ariaRadios.map((r) => clean(r.innerText || r.getAttribute("aria-label") || "")),
        required: rg.getAttribute("aria-required") === "true",
      });
    }

    // 4. Required / Consent Checkboxes
    for (const cb of queryAllDeep('input[type="checkbox"]', modal)) {
      if (cb.checked) continue;
      const lbl = getLabelText(cb).toLowerCase();
      const cbErr = getFieldErrorText(cb);
      const isConsent = /(agree|consent|terms|acknowledge|certify|confirm|privacy|policy)/i.test(lbl);
      const fs = cb.closest ? cb.closest("fieldset") : null;
      const fsCheckboxes = fs ? queryAllDeep('input[type="checkbox"]', fs).length : 0;
      const isSingleRequired = (cb.required || cb.getAttribute?.("aria-required") === "true" || Boolean(cbErr)) && (!fs || fsCheckboxes <= 1);
      if (isConsent || isSingleRequired) {
        if (clickCheckableInput(cb)) filledCount++;
      }
    }

    // 5. Hybrid AI Solver (+ Vision on Retry)
    const errMsgs = queryAllDeep('.artdeco-inline-feedback--error, [role="alert"], [aria-invalid="true"]', modal)
      .map((e) => clean(e.innerText))
      .filter(Boolean);

    let aiClickText = "";
    const stillUnanswered = [];
    const markUnanswered = (field) => {
      if (field.required) stillUnanswered.push(field.label);
    };

    if (unresolvedFields.length > 0 || errMsgs.length > 0 || forceScreenshot) {
      const compactFields = unresolvedFields.map((f) => ({
        idx: f.idx, label: f.label, type: f.type, options: f.options, currentValue: f.currentValue, error: f.error, required: Boolean(f.required),
      }));

      let aiRes = null;
      try {
        aiRes = await safeSendMessage({
          type: "SOLVE_LINKEDIN_FIELDS",
          payload: { jobTitle, company, fields: compactFields, errors: errMsgs, userProfile, qaMemory, includeScreenshot: forceScreenshot },
        }, { essential: true });
      } catch (aiErr) {
        if (log) log(`[AI Solver] Background solver unavailable (${aiErr?.message || aiErr}).`, "warn");
        aiRes = { answers: {}, error: aiErr?.message || String(aiErr) };
      }
      if (isCancelled(runId)) return { errMsgs, unresolvedLabels: [], aiClickText: "", attachedResume: resAttach.filename || "" };

      if (aiRes?.skipped && !warnedMissingAiKey && log) {
        warnedMissingAiKey = true;
        log("Tip: Add NVIDIA API key in Settings for AI answers on custom questions.", "warn");
      }

      const answers = aiRes?.answers || {};
      aiClickText = aiRes?.clickText || "";
      if (log && Object.keys(answers).length > 0) {
        log(`[AI Solver] Answered ${Object.keys(answers).length} custom field(s)${forceScreenshot ? " (+screenshot)" : ""}.`, "info");
      }

      for (const f of unresolvedFields) {
        const rawAns = answers[String(f.idx)];
        const aiAns = rawAns !== undefined && rawAns !== null ? String(rawAns).trim() : "";

        if (f.type === "radio" && f.group) {
          if (aiAns) {
            const m = f.group.find((r) => (r.closest("label")?.innerText || r.value || "").toLowerCase().includes(aiAns.toLowerCase()));
            if (m) { clickCheckableInput(m); filledCount++; continue; }
          }
          markUnanswered(f);
        } else if (f.type === "aria-radio" && f.ariaGroup) {
          if (aiAns) {
            const m = f.ariaGroup.find((r) => (r.innerText || r.getAttribute("aria-label") || "").toLowerCase().includes(aiAns.toLowerCase()));
            if (m) { dispatchClickSequence(m); filledCount++; continue; }
          }
          markUnanswered(f);
        } else if (f.type === "select" && f.el) {
          if (aiAns) {
            const opt = Array.from(f.el.options).find((o) => o.text.toLowerCase().includes(aiAns.toLowerCase()));
            if (opt && !/select an option/i.test(opt.text)) {
              f.el.value = opt.value;
              f.el.dispatchEvent(new Event("change", { bubbles: true }));
              filledCount++;
              continue;
            }
          }
          markUnanswered(f);
        } else if (f.type === "aria-dropdown" && f.el) {
          if (aiAns) {
            dispatchClickSequence(f.el);
            await cancellableSleep(260, runId);
            const opts = queryAllDeep('[role="option"], [role="listbox"] li, .artdeco-dropdown__item').filter((o) => isVisible(o));
            const match = opts.find((o) => (o.innerText || "").toLowerCase().includes(aiAns.toLowerCase()));
            if (match) { dispatchClickSequence(match); filledCount++; continue; }
            closeOpenDropdownSafely(f.el, modal);
          }
          markUnanswered(f);
        } else if (f.el) {
          if (aiAns) {
            setNativeValue(f.el, aiAns);
            filledCount++;
          } else {
            markUnanswered(f);
          }
        }
      }
    }

    const postErrors = queryAllDeep('.artdeco-inline-feedback--error, [role="alert"]', modal)
      .map((e) => clean(e.innerText))
      .filter(Boolean);

    if (log) {
      const errDetail = postErrors.length > 0 ? ` (${postErrors.slice(0, 2).join(" | ").slice(0, 120)})` : "";
      log(`[Step Fill] Filled ${filledCount} | Unanswered: ${stillUnanswered.length} | Errors: ${postErrors.length}${errDetail}`, postErrors.length > 0 || stillUnanswered.length > 0 ? "warn" : "info");
    }
    return {
      errMsgs: postErrors.length ? postErrors : errMsgs,
      unresolvedLabels: Array.from(new Set(stillUnanswered.filter(Boolean))),
      aiClickText,
      attachedResume: resAttach.filename || "",
      missingResume: Boolean(resAttach.missing),
    };
  }

  function closeOpenDropdownSafely(dd, modal) {
    const targets = [dd, modal].filter(Boolean);
    for (const target of targets) {
      try {
        target.dispatchEvent?.(new KeyboardEvent("keydown", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true }));
        target.dispatchEvent?.(new KeyboardEvent("keyup", { key: "Escape", code: "Escape", keyCode: 27, which: 27, bubbles: true, cancelable: true }));
      } catch (e) {}
    }
    const header = modal ? queryAllDeep("h1, h2, h3, .artdeco-modal__header", modal).find((el) => isVisible(el)) : null;
    if (header && typeof header.click === "function") {
      try { header.click(); } catch (e) {}
    }
  }

  function findEnabledModalButton(modal, ariaSelectors, textRx) {
    for (const s of ariaSelectors) {
      for (const b of queryAllDeep(s, modal)) {
        if (isVisible(b) && !b.disabled && b.getAttribute("aria-disabled") !== "true") return b;
      }
    }
    for (const b of queryAllDeep('button, [role="button"], a[role="button"]', modal)) {
      if (!isVisible(b) || b.disabled || b.getAttribute("aria-disabled") === "true") continue;
      const t = clean(b.innerText || b.textContent || "");
      const aria = clean(b.getAttribute("aria-label") || "");
      if (textRx.test(t) || textRx.test(aria)) return b;
    }
    return null;
  }

  async function handleLinkedInEasyApplyModal(config, userProfile, qaMemory, jobTitle, company, log, isBatchMode = true, fromFrame = false, jobUrl = "", skills = "", runId = null, options = {}) {
    if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };

    const alreadyOpened = Boolean(options && options.alreadyOpened);
    const hasRunSerial = options && options.runSerial !== undefined && options.runSerial !== null;
    let persistedPendingEasyApply = false;
    let modalUnloading = false;
    const onModalUnload = () => { modalUnloading = true; };
    window.addEventListener?.("beforeunload", onModalUnload, { once: true });

    const clearPendingEasyApplyIfNeeded = async () => {
      if ((!persistedPendingEasyApply && !options?.clearPendingOnFinish) || modalUnloading) return;
      persistedPendingEasyApply = false;
      try {
        await safeSendMessage({
          type: "UPDATE_UNIFIED_RUN",
          ...(hasRunSerial ? { serial: options.runSerial } : {}),
          patch: { pendingEasyApply: null },
        });
      } catch (e) {}
    };

    try {
      let modalInfo = alreadyOpened ? findActiveEasyApplyContainer() : null;
      if (!fromFrame && !modalInfo && alreadyOpened) {
        const waitOpenEnd = Date.now() + 2500;
        while (!modalInfo && Date.now() < waitOpenEnd && !isCancelled(runId)) {
          if (!(await cancellableSleep(250, runId))) {
            await clearPendingEasyApplyIfNeeded();
            return { status: "ABORTED", reason: "Stopped by user" };
          }
          modalInfo = findActiveEasyApplyContainer();
        }
      }

      if (!fromFrame && !modalInfo) {
        let easyApplyBtn = findEasyApplyButton();
        if (!easyApplyBtn) {
          const waitEnd = Date.now() + 1200;
          while (!easyApplyBtn && Date.now() < waitEnd && !isCancelled(runId)) {
            if (isAlreadyAppliedInRightPane()) return { status: "APPLIED", resume: "" };
            if (!(await cancellableSleep(200, runId))) return { status: "ABORTED", reason: "Stopped by user" };
            easyApplyBtn = findEasyApplyButton();
          }
        }
        if (!easyApplyBtn) {
          if (isAlreadyAppliedInRightPane()) return { status: "APPLIED", resume: "" };
          const paneTxt = clean(getDetailRoot()?.innerText || "");
          if (/no longer accepting applications/i.test(paneTxt)) {
            return { status: "CLOSED_OR_EXPIRED", reason: "No longer accepting applications" };
          }
          const paneCandidates = queryAllDeep("button, a, [role='button']", getDetailRoot() || document)
            .filter((b) => isVisible(b))
            .map((b) => clean(b.innerText || b.getAttribute("aria-label") || ""))
            .filter((t) => t && /apply|submit|next|continue/i.test(t))
            .slice(0, 6);
          const detail = paneCandidates.length ? ` Pane candidates: ${paneCandidates.join(" | ")}` : " Pane has no apply-like controls.";
          return { status: "COULDNT", reason: `Easy Apply button disappeared before click.${detail}` };
        }
        if (easyApplyBtn.tagName === "A") {
          try { easyApplyBtn.removeAttribute?.("target"); } catch (e) {}
        }
        const rawHref = easyApplyBtn.getAttribute ? (easyApplyBtn.getAttribute("href") || "") : "";
        // Any Easy Apply click can navigate (SDUI route), so always persist the
        // pending job first — the run resumes it on the destination page.
        {
          const derivedJobId = (rawHref.match(/\/jobs\/view\/(\d{6,})/) || String(jobUrl || "").match(/\/jobs\/view\/(\d{6,})/) || [])[1] || currentPageJobId() || "";
          const pendingPayload = options?.pendingEasyApply || {
            jobId: derivedJobId,
            title: jobTitle || "",
            company: company || "",
            url: jobUrl || absUrl(rawHref) || window.location.href,
          };
          persistedPendingEasyApply = true;
          if (typeof options?.onBeforeNavigateClick === "function") {
            await options.onBeforeNavigateClick(pendingPayload);
          } else {
            await safeSendMessage({
              type: "UPDATE_UNIFIED_RUN",
              ...(hasRunSerial ? { serial: options.runSerial } : {}),
              patch: { pendingEasyApply: pendingPayload },
            });
          }
          if (isCancelled(runId)) {
            await clearPendingEasyApplyIfNeeded();
            return { status: "ABORTED", reason: "Stopped by user" };
          }
        }
        if (easyApplyBtn && easyApplyBtn.isConnected === false) {
          easyApplyBtn = findEasyApplyButton() || easyApplyBtn;
        }
        log(`[Easy Apply] Opening modal for "${jobTitle}" at ${company}...`, "info");
        easyApplyBtn.scrollIntoView({ behavior: "instant", block: "center" });
        highlightElement(easyApplyBtn);
        dispatchClickSequence(easyApplyBtn);
      }

      if (!modalInfo) {
        const modalStart = Date.now();
        let retriedClick = false;
        while (Date.now() - modalStart < (fromFrame ? 4000 : 8000) && !isCancelled(runId)) {
          modalInfo = findActiveEasyApplyContainer();
          if (modalInfo) break;
          if (!fromFrame && !alreadyOpened && !retriedClick && !modalUnloading && Date.now() - modalStart >= 2500) {
            retriedClick = true;
            const liveBtn = findEasyApplyButton();
            if (liveBtn && isVisible(liveBtn) && !liveBtn.disabled && liveBtn.getAttribute?.("aria-disabled") !== "true") {
              dispatchClickSequence(liveBtn);
            }
          }
          if (!(await cancellableSleep(250, runId))) {
            await clearPendingEasyApplyIfNeeded();
            return { status: "ABORTED", reason: "Stopped by user" };
          }
        }
      }
      if (isCancelled(runId)) {
        await clearPendingEasyApplyIfNeeded();
        return { status: "ABORTED", reason: "Stopped by user" };
      }

      if (!modalInfo) {
        if (!fromFrame) {
          const frameCheck = await safeSendMessage({ type: "SCAN_CROSS_FRAMES" });
          if (isCancelled(runId)) {
            await clearPendingEasyApplyIfNeeded();
            return { status: "ABORTED", reason: "Stopped by user" };
          }
          const isNoiseFrameUrl = (href) => /^(?:about:blank|javascript:|data:)/i.test(href || "") || /recaptcha|doubleclick|googlesyndication|\/preload\/|\/li\/track/i.test(href || "");
          const candidateFrames = (frameCheck?.frames || [])
            .filter((f) => !f.isMain && !isNoiseFrameUrl(f.href) && (f.hasEasyApplyModal || f.hasModal || f.isEasyApplyUrl || (f.hasNavBtn && (f.hasApplyOrSubmit || Number(f.inputsCount || 0) > 0))))
            .sort((a, b) => {
              const score = (f) => (f.hasEasyApplyModal ? 100 : 0) + (f.hasModal ? 50 : 0) + (f.isEasyApplyUrl ? 40 : 0) + (f.hasNavBtn ? 30 : 0) + (f.hasApplyOrSubmit ? 10 : 0) + Math.min(Number(f.inputsCount || 0), 10);
              return score(b) - score(a);
            });
          let lastFrameRes = null;
          for (const crossModal of candidateFrames.slice(0, 3)) {
            if (crossModal.frameId === undefined) continue;
            log(`[Easy Apply] Delegating into child frame ${crossModal.frameId}...`, "info");
            const frameRes = await safeSendMessage({
              type: "RUN_MODAL_IN_FRAME",
              frameId: crossModal.frameId,
              payload: { config, userProfile, qaMemory, jobTitle, company, isBatchMode, jobUrl, skills },
            });
            if (isCancelled(runId)) {
              await clearPendingEasyApplyIfNeeded();
              return { status: "ABORTED", reason: "Stopped by user" };
            }
            if (frameRes && frameRes.status) {
              lastFrameRes = frameRes;
              if (frameRes.status === "APPLIED" || frameRes.status === "REVIEW_READY" || frameRes.status === "NEEDS_YOU" || frameRes.reason !== "Modal not found inside iframe") {
                await clearPendingEasyApplyIfNeeded();
                return frameRes;
              }
            }
          }
          await clearPendingEasyApplyIfNeeded();
          if (lastFrameRes) return lastFrameRes;
          return {
            status: "COULDNT",
            reason: candidateFrames.length > 0
              ? "Cross-origin Easy Apply iframe requires manual interaction"
              : "Easy Apply modal failed to open after clicking",
          };
        }
        return { status: "COULDNT", reason: "Modal not found inside iframe" };
      }

      const findSubmitBtn = (m) => findEnabledModalButton(
        m,
        ['[data-live-test-easy-apply-submit-button]', 'button[aria-label*="Submit application" i]'],
        /^submit(\s+application)?$/i
      );
      const findReviewBtn = (m) => findEnabledModalButton(
        m,
        ['[data-live-test-easy-apply-review-button]', 'button[aria-label*="Review your application" i]'],
        /^review(\s+your\s+application)?$/i
      );
      const findNextBtn = (m) => findEnabledModalButton(
        m,
        ['[data-easy-apply-next-button]', '[data-live-test-easy-apply-next-button]', 'button[aria-label*="Continue to next step" i]'],
        /^(next|next\s+step|continue|save\s*(&|and)\s*continue|proceed)\b/i
      );
      const hasDisabledNavButton = (m) => queryAllDeep('button, [role="button"], a[role="button"]', m).some((b) => {
        if (!isVisible(b)) return false;
        const isDisabled = Boolean(b.disabled || b.getAttribute?.("aria-disabled") === "true");
        if (!isDisabled) return false;
        const label = `${clean(b.innerText || b.textContent || "")} ${clean(b.getAttribute?.("aria-label") || "")}`;
        return /^(submit(\s+application)?|review(\s+your\s+application)?|next|next\s+step|continue|save\s*(&|and)\s*continue|proceed)\b/i.test(label) ||
          Boolean(b.matches?.('[data-live-test-easy-apply-submit-button], [data-live-test-easy-apply-review-button], [data-easy-apply-next-button], [data-live-test-easy-apply-next-button]'));
      });

      let stepCount = 0;
      let lastStepSig = "";
      let stuckRetries = 0;
      let lastStepLabel = "Step 1";
      const collectedUnanswered = new Set();
      let lastErrMsgs = [];
      let attachedResume = "";
      const maxSteps = 20;

      try {
        while (stepCount < maxSteps && !isCancelled(runId)) {
          stepCount++;
          dismissForeignModals();

          modalInfo = findActiveEasyApplyContainer();
          if (!modalInfo) {
            if (checkLinkedInSubmitConfirmation()) return { status: "APPLIED", resume: attachedResume };
            break;
          }

          const modal = modalInfo.el;
          const errCount = queryAllDeep('.artdeco-inline-feedback--error, [aria-invalid="true"]', modal).filter((e) => isVisible(e)).length;
          const reqCount = queryAllDeep('input[required], input[aria-required="true"], select[required], textarea[required]', modal).filter((e) => isVisible(e) && !e.value).length;
          const progressEl = queryAllDeep('[aria-valuenow]', modal)[0] || queryAllDeep(".t-12.t-black--light", modal)[0];
          const stepProgress = clean(progressEl?.getAttribute?.("aria-valuenow") || progressEl?.innerText || progressEl?.textContent || "");
          const stepHeading = clean(
            queryAllDeep("h1, h2, h3, [role='heading']", modal)
              .filter((h) => isVisible(h))
              .map((h) => clean(h.innerText || h.textContent || ""))
              .find(Boolean) || ""
          );
          const preNavBtn = findSubmitBtn(modal) || findReviewBtn(modal) || findNextBtn(modal);
          const activeBtnLabel = clean(preNavBtn?.innerText || preNavBtn?.textContent || preNavBtn?.getAttribute?.("aria-label") || "").toLowerCase();
          const visibleFields = queryAllDeep("input, select, textarea", modal).filter((e) => isVisible(e));
          const fieldLabelsSig = visibleFields
            .map((e) => clean(getLabelText(e) || e.name || e.id || e.type || ""))
            .filter(Boolean)
            .slice(0, 12)
            .join(",");
          lastStepLabel = stepProgress ? `Step ${stepCount} (${stepProgress})` : (stepHeading ? `Step ${stepCount} (${stepHeading.slice(0, 32)})` : `Step ${stepCount}`);
          const curStepSig = `${stepProgress}|h:${stepHeading}|btn:${activeBtnLabel}|err:${errCount}|req:${reqCount}|inputs:${visibleFields.length}|lbls:${fieldLabelsSig}`;
          if (curStepSig === lastStepSig) stuckRetries++; else stuckRetries = 0;
          lastStepSig = curStepSig;

          const stepRes = await fillAndSolveLinkedInStep(modal, jobTitle, company, userProfile, qaMemory, log, stuckRetries >= 1, jobUrl, skills, runId);
          if (stepRes.attachedResume) attachedResume = stepRes.attachedResume;
          for (const lbl of (stepRes.unresolvedLabels || [])) collectedUnanswered.add(lbl);
          if (stepRes.errMsgs?.length) lastErrMsgs = stepRes.errMsgs;

          if (!(await cancellableSleep(350, runId))) return { status: "ABORTED", reason: "Stopped by user" };

          modalInfo = findActiveEasyApplyContainer();
          if (!modalInfo) {
            if (checkLinkedInSubmitConfirmation()) return { status: "APPLIED", resume: attachedResume };
            break;
          }
          const activeModal = modalInfo.el;

          let submitBtn = findSubmitBtn(activeModal);
          let reviewBtn = findReviewBtn(activeModal);
          let nextBtn = findNextBtn(activeModal);

          if (!submitBtn && !reviewBtn && !nextBtn && (stepRes.attachedResume || hasDisabledNavButton(activeModal))) {
            const enableDeadline = Date.now() + 2500;
            while (Date.now() < enableDeadline && !isCancelled(runId)) {
              if (!(await cancellableSleep(250, runId))) return { status: "ABORTED", reason: "Stopped by user" };
              const refreshed = findActiveEasyApplyContainer();
              if (!refreshed) {
                if (checkLinkedInSubmitConfirmation()) return { status: "APPLIED", resume: attachedResume };
                break;
              }
              submitBtn = findSubmitBtn(refreshed.el);
              reviewBtn = findReviewBtn(refreshed.el);
              nextBtn = findNextBtn(refreshed.el);
              if (submitBtn || reviewBtn || nextBtn) break;
            }
            if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };
            modalInfo = findActiveEasyApplyContainer();
            if (!modalInfo) {
              if (checkLinkedInSubmitConfirmation()) return { status: "APPLIED", resume: attachedResume };
              break;
            }
          }

          // 1. Submit
          if (submitBtn) {
            if (!config.autoSubmit) {
              log(`[${lastStepLabel}] Paused before Submit (Auto-Submit OFF).`, "warn");
              if (isBatchMode) await closeAndDiscardEasyApplyModal(runId);
              return {
                status: "REVIEW_READY",
                issue_kind: "review_paused",
                step: lastStepLabel,
                reason: "Paused at Review/Submit step (Auto-Submit is turned off)",
                unanswered: Array.from(collectedUnanswered),
                validation_errors: lastErrMsgs,
                resume: attachedResume,
              };
            }
            log(`[${lastStepLabel}] Submitting application...`, "info");
            submitBtn.scrollIntoView({ behavior: "smooth", block: "center" });
            dispatchClickSequence(submitBtn);

            let confirmed = false;
            const clickTime = Date.now();
            while (Date.now() < clickTime + 5500 && !isCancelled(runId)) {
              if (!(await cancellableSleep(380, runId))) return { status: "ABORTED", reason: "Stopped by user" };
              const hasErr = queryAllDeep('.artdeco-inline-feedback--error, [aria-invalid="true"]', activeModal).some((e) => isVisible(e));
              if (!hasErr && checkLinkedInSubmitConfirmation()) {
                confirmed = true;
                break;
              }
            }
            if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };
            if (confirmed) {
              const dismissBtn = queryAllDeep('button[aria-label="Dismiss"], button[aria-label="Done"], button[data-test-modal-close-btn], button.artdeco-modal__confirm-dialog-btn, [role="dialog"] button, dialog button')
                .find((b) => isVisible(b) && (b.matches('[aria-label="Dismiss"], [aria-label="Close"], [data-test-modal-close-btn]') || /^(done|dismiss|close)$/i.test(clean(b.innerText))));
              if (dismissBtn) dismissBtn.click();
              return { status: "APPLIED", resume: attachedResume };
            }
            if (stuckRetries >= 2) {
              if (isBatchMode) await closeAndDiscardEasyApplyModal(runId);
              return {
                status: "COULDNT",
                issue_kind: "couldnt",
                step: lastStepLabel,
                reason: "Submit clicked but confirmation could not be verified",
                unanswered: Array.from(collectedUnanswered),
                validation_errors: lastErrMsgs,
                resume: attachedResume,
              };
            }
            continue;
          }

          // 2. Review
          if (reviewBtn) {
            if (stuckRetries >= 2) break;
            log(`[${lastStepLabel}] Clicking "Review"...`, "info");
            dispatchClickSequence(reviewBtn);
            if (!(await cancellableSleep(1100, runId))) return { status: "ABORTED", reason: "Stopped by user" };
            continue;
          }

          // 3. Next / Continue
          if (nextBtn) {
            if (stuckRetries >= 2) break;
            log(`[${lastStepLabel}] Clicking "${clean(nextBtn.innerText || "Next").slice(0, 24)}"...`, "info");
            dispatchClickSequence(nextBtn);
            if (!(await cancellableSleep(1100, runId))) return { status: "ABORTED", reason: "Stopped by user" };
            continue;
          }

          // 4. AI-suggested step button fallback
          if (stepRes.aiClickText && stuckRetries < 2) {
            const targetTxt = clean(stepRes.aiClickText).toLowerCase();
            const aiBtn = queryAllDeep('button, [role="button"], a[role="button"]', activeModal).find((b) => {
              if (!isVisible(b) || b.disabled || b.getAttribute("aria-disabled") === "true") return false;
              const txt = clean(b.innerText || b.getAttribute("aria-label") || "").toLowerCase();
              return txt && (txt === targetTxt || txt.includes(targetTxt));
            });
            if (aiBtn) {
              log(`[${lastStepLabel}] Clicking AI-suggested "${clean(aiBtn.innerText || stepRes.aiClickText).slice(0, 24)}"...`, "info");
              dispatchClickSequence(aiBtn);
              if (!(await cancellableSleep(1100, runId))) return { status: "ABORTED", reason: "Stopped by user" };
              continue;
            }
          }

          break;
        }
      } catch (modalErr) {
        if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };
        if (isBatchMode) await closeAndDiscardEasyApplyModal(runId).catch(() => {});
        return {
          status: "COULDNT",
          issue_kind: "couldnt",
          step: lastStepLabel,
          reason: `Easy Apply error on ${lastStepLabel}: ${modalErr?.message || modalErr}`,
          unanswered: Array.from(collectedUnanswered),
          validation_errors: lastErrMsgs,
          resume: attachedResume,
        };
      }

      if (isCancelled(runId)) return { status: "ABORTED", reason: "Stopped by user" };

      // Re-collect live visible errors & unanswered required labels right before closing
      const finalModal = findActiveEasyApplyContainer()?.el;
      if (finalModal) {
        const liveErrs = queryAllDeep('.artdeco-inline-feedback--error, [role="alert"]', finalModal)
          .filter((e) => isVisible(e))
          .map((e) => clean(e.innerText))
          .filter(Boolean);
        if (liveErrs.length) lastErrMsgs = liveErrs;

        const missingReqs = queryAllDeep('input[required], input[aria-required="true"], select[required], select[aria-required="true"], textarea[required], textarea[aria-required="true"]', finalModal)
          .filter((e) => isVisible(e) && !e.value)
          .map((e) => getLabelText(e))
          .filter(Boolean);
        for (const lbl of missingReqs) collectedUnanswered.add(lbl);
      }

      const unansweredArr = Array.from(collectedUnanswered);
      let reason = "";
      if (unansweredArr.length > 0 && lastErrMsgs.length > 0) {
        reason = `Blocked on ${lastStepLabel}: missing answer(s) for ${unansweredArr.slice(0, 3).join(", ")} | ${lastErrMsgs[0]}`;
      } else if (unansweredArr.length > 0) {
        reason = `Blocked on ${lastStepLabel}: unanswered required field(s) — ${unansweredArr.slice(0, 4).join(", ")}`;
      } else if (lastErrMsgs.length > 0) {
        reason = `Blocked on ${lastStepLabel}: ${lastErrMsgs.slice(0, 2).join(" | ")}`;
      } else {
        const stallScope = findActiveEasyApplyContainer()?.el || finalModal;
        const stallBtns = stallScope
          ? queryAllDeep("button, [role='button'], a[role='button']", stallScope)
              .filter((b) => isVisible(b))
              .map((b) => clean(b.innerText || b.getAttribute("aria-label") || ""))
              .filter(Boolean)
              .slice(0, 8)
          : [];
        const stallFields = stallScope ? queryAllDeep("input, select, textarea", stallScope).filter((e) => isVisible(e)).length : 0;
        const detail = stallBtns.length
          ? ` Visible buttons: ${stallBtns.join(" | ")} (${stallFields} field(s)).`
          : (stallScope ? ` No visible buttons in modal (${stallFields} field(s)).` : " Modal no longer present.");
        reason = `Easy Apply stalled on ${lastStepLabel} (Next/Submit button disabled or form unrecognised).${detail}`;
      }

      if (isBatchMode) {
        await closeAndDiscardEasyApplyModal(runId);
      }
      return {
        status: unansweredArr.length > 0 ? "NEEDS_YOU" : "COULDNT",
        issue_kind: unansweredArr.length > 0 ? "needs_you" : "couldnt",
        step: lastStepLabel,
        reason,
        unanswered: unansweredArr,
        validation_errors: lastErrMsgs,
        resume: attachedResume,
      };
    } finally {
      window.removeEventListener?.("beforeunload", onModalUnload);
      await clearPendingEasyApplyIfNeeded();
    }
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // Unified Single-Run Orchestrator (Search + Easy Apply + Report Sync)
  // ──────────────────────────────────────────────────────────────────────────────

  function dateFilterFor(value) {
    const raw = clean(value).toLowerCase();
    if (/^r\d+$/.test(raw)) return raw;
    const days = raw.match(/(\d+)\s*days?/);
    if (days) {
      const n = parseInt(days[1], 10);
      if (n <= 1) return "r86400";
      if (n <= 7) return "r604800";
      if (n <= 30) return "r2592000";
      return "";
    }
    if (/24\s*hours?|one\s*day|today/.test(raw)) return "r86400";
    if (/week|7\s*days?/.test(raw)) return "r604800";
    if (/month|30\s*days?/.test(raw)) return "r2592000";
    if (/any\s*time|all\s*time/.test(raw)) return "";
    return "r604800";
  }

  function buildSearchUrl(query, opts = {}) {
    const params = new URLSearchParams();
    params.set("keywords", String(query || "").trim());
    const location = clean(opts.location || "India");
    if (location) params.set("location", location);
    if (/^india$/i.test(location)) params.set("geoId", "102713980");
    const tf = dateFilterFor(opts.dateFilter || opts.dateRange);
    if (tf) params.set("f_TPR", tf);
    if (opts.easyApplyOnly) params.set("f_AL", "true");
    if (opts.entryLevelOnly) params.set("f_E", "1,2");
    params.set("sortBy", "DD");
    return `https://www.linkedin.com/jobs/search/?${params.toString()}`;
  }

  async function recordScanErrorToReport({ job, title, company, reason, stats, config, runId }) {
    const cleanTitle = clean(title || job?.title || "");
    const cleanCompany = clean(company || job?.company || "");
    const jobId = job?.jobId || "";
    if (!cleanTitle && !cleanCompany && !jobId) return;
    await safeSendMessage({
      type: "RECORD_EASY_APPLY_OUTCOME",
      payload: {
        jobId,
        job_id: job?.job_id || "",
        title: cleanTitle || "Role",
        company: cleanCompany || "Company",
        location: job?.location || "",
        work_mode: job?.work_mode || "",
        url: job?.url || (jobId ? `https://www.linkedin.com/jobs/view/${jobId}/` : window.location.href),
        posted: job?.posted || "",
        fetched_at: job?.fetched_at || nowIso(),
        description: job?.description || "",
        experience: config.filterExperience ? "0-1 yrs / Entry Level" : "",
        applied: false,
        status: "SCAN_ERROR",
        issue_kind: "scan_error",
        reason: clean(reason) || "Skipped automatically after an error during scan",
        dryRun: Boolean(config.dryRun),
      },
    });
  }

  async function processSingleJobCandidate({ job, config, userProfile, qaMemory, stats, externalBatch, isBatchMode, runId, runContext = null }) {
    const title = job.title || "Role";
    const company = job.company || "Company";
    const profileMatch = evaluateProfileMatch(title, job.topText || "", job.description || "");

    // 1. Optional Role Filter
    if (config.enableRoleFilter && config.targetRoles && config.targetRoles.trim()) {
      const roles = config.targetRoles.split(",").map((r) => r.trim().toLowerCase()).filter(Boolean);
      if (roles.length && !roles.some((r) => title.toLowerCase().includes(r))) {
        stats.skipped++;
        emitLog(`Skipped "${title}" at ${company} — outside target role filter`, "info", runId);
        return;
      }
    }

    // 2. Already Applied check (count before experience/responsibility gates)
    if (isAlreadyAppliedInRightPane()) {
      stats.alreadyApplied = (stats.alreadyApplied || 0) + 1;
      emitLog(`Already applied earlier: "${title}" at ${company}`, "info", runId);
      await safeSendMessage({
        type: "RECORD_EASY_APPLY_OUTCOME",
        payload: {
          jobId: job.jobId,
          job_id: job.job_id,
          title,
          company,
          location: job.location,
          url: job.url,
          applied: true,
          status: "APPLIED",
          matchedSkills: profileMatch.matchedSkills,
          matchScore: profileMatch.matchScore,
          specialMention: profileMatch.isSpecialMention,
          dryRun: Boolean(config.dryRun),
        },
      });
      return;
    }

    // 3. Easy Apply-only mode: skip external/unknown jobs before JD gates
    if (config.easyApplyOnly && job.apply_method !== "easy_apply") {
      stats.skipped++;
      emitLog(`Skipped (not Easy Apply): "${title}" at ${company}`, "info", runId);
      return;
    }

    // 3B. Experience Filter (0-1 yrs / Fresher only)
    if (config.filterExperience) {
      const expEval = evaluateJobExperience(title, job.topText || "", job.description || "");
      if (!expEval.eligible) {
        stats.skipped++;
        emitLog(`Skipped "${title}" at ${company} — ${expEval.reason}`, "warn", runId);
        return;
      }
    }

    // 3C. Optional Analyst responsibility gate (opt-in)
    if (config.requireAnalystResponsibilities === true) {
      const analystEval = evaluateAnalystResponsibilities(job.description || "");
      if (!analystEval.eligible) {
        if (analystEval.unknown) {
          if (job.apply_method === "easy_apply") {
            stats.review = (stats.review || 0) + 1;
            emitLog(`Needs review "${title}" at ${company} — ${analystEval.reason}`, "warn", runId);
            // Persist so "Needs Review" always maps to a saved, actionable card
            await safeSendMessage({
              type: "RECORD_EASY_APPLY_OUTCOME",
              payload: {
                jobId: job.jobId,
                job_id: job.job_id,
                title,
                company,
                location: job.location,
                url: job.url,
                description: job.description || "",
                applied: false,
                status: "NEEDS_YOU",
                issue_kind: "needs_review",
                reason: analystEval.reason,
                matchedSkills: profileMatch.matchedSkills,
                matchScore: profileMatch.matchScore,
                specialMention: profileMatch.isSpecialMention,
                dryRun: Boolean(config.dryRun) || Boolean(config.scanOnly),
              },
            });
          } else {
            stats.skipped++;
            emitLog(`Skipped "${title}" at ${company} — ${analystEval.reason}`, "info", runId);
          }
        } else {
          stats.skipped++;
          emitLog(`Skipped "${title}" at ${company} — ${analystEval.reason}`, "info", runId);
        }
        return;
      }
    }

    // 4. Easy Apply Branch
    if (job.apply_method === "easy_apply") {
      // Scan-only mode: record eligibility but never submit
      if (config.scanOnly) {
        stats.eligible = (stats.eligible || 0) + 1;
        emitLog(`Eligible (scan-only): "${title}" at ${company}`, "success", runId);
        await safeSendMessage({
          type: "RECORD_EASY_APPLY_OUTCOME",
          payload: {
            jobId: job.jobId, job_id: job.job_id, title, company,
            location: job.location, url: job.url,
            applied: false, status: "ELIGIBLE_SCAN_ONLY",
            matchedSkills: profileMatch.matchedSkills, matchScore: profileMatch.matchScore,
            specialMention: profileMatch.isSpecialMention, dryRun: true,
          },
        });
        return;
      }
      // Fast blacklist / training-scam pre-check (does NOT skip legitimate small startups)
      const checkRes = await safeSendMessage({ type: "CHECK_JOB", payload: { job: sanitizeJobForMessaging(job), fast: true } });
      if (isCancelled(runId)) return;
      if (checkRes?.ok && checkRes.data?.hard_reject) {
        stats.skipped++;
        const why = (checkRes.data.job?.reject_reasons || [])[0] || "Blacklisted / training trap";
        emitLog(`Skipped Easy Apply "${title}" at ${company} — ${why}`, "warn", runId);
        return;
      }
      stats.eligible = (stats.eligible || 0) + 1;

      const pendingEasyApplyPayload = {
        jobId: job.jobId || "",
        cardKey: runContext?.cardKey || (job.jobId ? `id:${job.jobId}` : ""),
        title,
        company,
        location: job.location || "",
        work_mode: job.work_mode || "",
        posted: job.posted || "",
        fetched_at: job.fetched_at || nowIso(),
        url: job.url || "",
        description: job.description || "",
        matchedSkills: profileMatch.matchedSkills,
        matchScore: profileMatch.matchScore,
        isSpecialMention: profileMatch.isSpecialMention,
        returnSearchUrl: runContext?.returnSearchUrl || "",
        startPageUrl: runContext?.startPageUrl || "",
      };

      let res;
      if (job.directFromCardNoPane && !findEasyApplyButton()) {
        res = {
          status: "NEEDS_YOU",
          issue_kind: "needs_you",
          reason: "Easy Apply card on jobs feed (no detail pane) — open job link to submit",
        };
      } else {
        try {
          res = await handleLinkedInEasyApplyModal(
            config,
            userProfile,
            qaMemory,
            title,
            company,
            (txt, lvl) => emitLog(txt, lvl, runId),
            isBatchMode,
            false,
            job.url,
            profileMatch.matchedSkills.join(", "),
            runId,
            {
              runSerial: runContext?.serial,
              pendingEasyApply: pendingEasyApplyPayload,
              onBeforeNavigateClick: runContext?.onBeforeNavigateClick,
              clearPendingOnFinish: Boolean(runContext),
            }
          );
        } catch (eaErr) {
          if (isBatchMode) await closeAndDiscardEasyApplyModal(runId).catch(() => {});
          if (runContext && !runContext.isUnloading?.()) {
            await safeSendMessage({
              type: "UPDATE_UNIFIED_RUN",
              serial: runContext.serial,
              patch: { pendingEasyApply: null },
            });
          }
          res = {
            status: "COULDNT",
            issue_kind: "couldnt",
            reason: `Easy Apply error: ${eaErr?.message || eaErr}`,
          };
        }
      }
      if (runContext && !runContext.isUnloading?.()) {
        await safeSendMessage({
          type: "UPDATE_UNIFIED_RUN",
          serial: runContext.serial,
          patch: { pendingEasyApply: null },
        });
      }
      if (res.status === "ABORTED" || isCancelled(runId)) return;

      if (res.status === "CLOSED_OR_EXPIRED") {
        stats.skipped++;
        emitLog(`Skipped "${title}" at ${company} — ${res.reason}`, "warn", runId);
        return;
      }

      if (res.status === "APPLIED") {
        stats.applied++;
        stats.newApplied = (stats.newApplied || 0) + 1;
        emitLog(`Applied via Easy Apply: "${title}" at ${company}`, "success", runId);
        await safeSendMessage({
          type: "RECORD_EASY_APPLY_OUTCOME",
          payload: {
            jobId: job.jobId,
            job_id: job.job_id,
            title,
            company,
            location: job.location,
            work_mode: job.work_mode,
            url: job.url,
            posted: job.posted,
            fetched_at: job.fetched_at,
            applied: true,
            status: "APPLIED",
            resume: res.resume || "",
            matchedSkills: profileMatch.matchedSkills,
            matchScore: profileMatch.matchScore,
            specialMention: profileMatch.isSpecialMention,
            dryRun: Boolean(config.dryRun),
          },
        });
      } else {
        stats.eaFailed++;
        emitLog(`Easy Apply issue saved to report: "${title}" at ${company} — ${res.reason}`, "warn", runId);
        await safeSendMessage({
          type: "RECORD_EASY_APPLY_OUTCOME",
          payload: {
            jobId: job.jobId,
            job_id: job.job_id,
            title,
            company,
            location: job.location,
            work_mode: job.work_mode,
            url: job.url,
            posted: job.posted,
            fetched_at: job.fetched_at,
            description: job.description,
            experience: config.filterExperience ? "0-1 yrs / Entry Level" : "",
            applied: false,
            status: res.status,
            issue_kind: res.issue_kind || "couldnt",
            step: res.step || "",
            reason: res.reason || "Easy Apply did not complete",
            unanswered: res.unanswered || [],
            validation_errors: res.validation_errors || [],
            resume: res.resume || "",
            matchedSkills: profileMatch.matchedSkills,
            matchScore: profileMatch.matchScore,
            specialMention: profileMatch.isSpecialMention,
            dryRun: Boolean(config.dryRun),
          },
        });
      }
      return;
    }

    // 5. Non-Easy-Apply (External / Unknown) -> Saved to LinkedIn Recommended Openings like earlier
    if (job.apply_method === "unknown") stats.unknown++;
    const cleanJob = sanitizeJobForMessaging(job);
    cleanJob.source = "linkedin_search";
    externalBatch.push(cleanJob);
    if (profileMatch.isSpecialMention) {
      emitLog(`External Top Match (${profileMatch.matchScore}%): "${title}" at ${company} -> queued for report`, "success", runId);
    } else {
      emitLog(`External Apply: "${title}" at ${company} -> queued for report`, "info", runId);
    }
  }

  async function flushExternalBatch(externalBatch, stats, dryRun, runId) {
    if (!externalBatch.length) return;
    const batch = externalBatch.splice(0, externalBatch.length);
    emitLog(`Syncing ${batch.length} external job(s) to report.html...`, "info", runId);
    const payload = {
      source: "linkedin_search",
      fetched_at: nowIso(),
      page_url: location.href,
      jobs: batch.map((j) => sanitizeJobForMessaging(j)),
      dry_run: Boolean(dryRun),
    };
    const res = await safeSendMessage({ type: "SYNC_JOBS", payload });
    if (res && res.ok && res.data) {
      const d = res.data;
      stats.savedExternal += Number(d.added || 0);
      stats.duplicates += Number(d.duplicates || 0);
      stats.rejected += Number(d.rejected || 0);
      emitLog(
        `Report updated: +${d.added || 0} saved, ${d.duplicates || 0} duplicate(s), ${d.rejected || 0} filtered.`,
        "success",
        runId
      );
    } else {
      emitLog(`External batch queued locally (${res?.error || "receiver offline"}).`, "warn", runId);
    }
  }

  async function recoverJobsPageUrl(runId = null, expectedListUrl = "") {
    if (isSupportedListingUrl(window.location.href, expectedListUrl) && !isSingleJobView()) return true;
    if (!isSingleJobView() && isLinkedInJobsUrl()) return true;
    try { window.history.back(); } catch (e) {}
    for (let t = 0; t < 1500 && !isCancelled(runId); t += 150) {
      if (isSupportedListingUrl(window.location.href, expectedListUrl) && !isSingleJobView()) return true;
      await cancellableSleep(150, runId);
    }
    return isSupportedListingUrl(window.location.href, expectedListUrl) && !isSingleJobView();
  }

  async function buildJobFromCardSnapshot(card, ref, fallbackUrl, runId = null) {
    const parsed = await parseDetail(null, card, false, ref?.fallback || null, runId);
    const id = parsed.jobId || ref?.id || "";
    const url = id ? `https://www.linkedin.com/jobs/view/${id}/` : (fallbackUrl || window.location.href);
    const title = clean(parsed.title || ref?.fallback?.title || "");
    const company = clean(parsed.company || ref?.fallback?.company || "");
    const job_id = await makeJobId(company, title, url);
    const easyApply = Boolean(ref?.easyApply || parsed.easy_apply);
    return {
      ...parsed,
      jobId: id,
      job_id,
      url,
      title: title.slice(0, 300),
      company: company.slice(0, 200),
      easy_apply: easyApply,
      apply_method: easyApply ? "easy_apply" : parsed.apply_method,
      apply_evidence: easyApply
        ? "Easy Apply badge on job card (saved directly from jobs page)"
        : (parsed.external_apply_url ? parsed.apply_evidence : "Saved directly from LinkedIn jobs page card"),
    };
  }

  async function runUnifiedPage(run) {
    const myRunId = beginRun();
    const config = run.config || {};
    const userProfile = run.userProfile || {};
    const qaMemory = run.qaMemory || [];
    const stats = {
      scanned: 0, skipped: 0, applied: 0, newApplied: 0, alreadyApplied: 0, eligible: 0, review: 0, eaFailed: 0, savedExternal: 0, duplicates: 0, rejected: 0, unknown: 0,
      ...(run.stats || {}),
    };
    const seenIds = new Set(Array.isArray(run.seenJobIds) ? run.seenJobIds : []);
    const externalBatch = [];
    const maxPerPage = Math.max(1, Math.min(200, Number(config.maxJobs) || 40));
    const delayMs = Math.max(800, Number(config.delayMs) || 2200);
    const currentQuery = run.queries?.[run.currentIndex] || "";
    const queryLabel = run.mode === "current_page"
      ? "Current Page"
      : `Query ${run.currentIndex + 1}/${run.queries.length}: "${currentQuery}"`;

    let pageProcessed = Number(run.queryProcessed || 0);
    let pageTurns = Number(run.pageTurns || 0);
    let singleViewHops = Number(run.singleViewHops || 0);
    let lastPaginatedFirstKey = "";
    let samePageRetries = 0;
    let unloading = false;
    const onBeforeUnload = () => { unloading = true; };
    window.addEventListener?.("beforeunload", onBeforeUnload, { once: true });

    const entryListingUrl = resolveListingUrl(run.returnSearchUrl, run.startPageUrl);
    const preservedStartUrl = resolveListingUrl(
      run.startPageUrl,
      !isSingleJobView() ? window.location.href : "",
      run.returnSearchUrl
    );

    const syncProgress = async (phase, currentText, extraPatch = {}) => {
      const updRes = await safeSendMessage({
        type: "UPDATE_UNIFIED_RUN",
        serial: run.serial,
        patch: {
          phase,
          current: currentText,
          stats,
          queryProcessed: pageProcessed,
          pageTurns,
          singleViewHops,
          seenJobIds: Array.from(seenIds).slice(-600),
          ...extraPatch,
        },
      });
      if (updRes && updRes.stopRequested) {
        cancelActiveRuns();
      }
    };

    const returnToListingUrl = async (targetBackUrl, reasonLog = "", extraPatch = {}) => {
      const cleanBackUrl = resolveListingUrl(targetBackUrl, entryListingUrl, preservedStartUrl);
      if (!cleanBackUrl || isCancelled(myRunId) || unloading) return false;
      await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
      singleViewHops++;
      if (singleViewHops > maxPerPage + 10) return false;
      if (reasonLog) emitLog(reasonLog, "info", myRunId);
      await syncProgress("scanning", `${queryLabel} — returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`, {
        returnSearchUrl: cleanBackUrl,
        startPageUrl: preservedStartUrl || cleanBackUrl,
        pendingSingleJobId: "",
        pendingSingleCardKey: "",
        pendingSingleFallback: null,
        ...extraPatch,
      });
      window.location.assign(cleanBackUrl);
      return true;
    };

    try {
      if (isSignInOrChallengePage()) {
        runPaused = true;
        await safeSendMessage({
          type: "UPDATE_UNIFIED_RUN",
          serial: run.serial,
          patch: { paused: true, phase: "paused", current: "LinkedIn sign-in/challenge detected — solve it and click Resume.", stats },
        });
        emitLog("Sign-in or security challenge detected. Solve it on LinkedIn, then click Resume.", "warn", myRunId);
        return;
      }

      const pendingEA = run.pendingEasyApply;
      const matchesPendingEA = Boolean(
        pendingEA && (
          /openSDUIApplyFlow|\/jobs\/apply\//i.test(window.location.href) ||
          (isSingleJobView() && pendingEA.jobId && currentPageJobId() === String(pendingEA.jobId)) ||
          findActiveEasyApplyContainer()
        )
      );
      if (matchesPendingEA) {
        const eaTitle = pendingEA.title || detailTitle(topCard(getDetailRoot())) || "Role";
        const eaCompany = pendingEA.company || detailCompany(topCard(getDetailRoot()), getDetailRoot()) || "Company";
        const eaUrl = pendingEA.url || window.location.href;
        const eaJobId = pendingEA.jobId || currentPageJobId() || "";
        const eaCardKey = pendingEA.cardKey || (eaJobId ? `id:${eaJobId}` : "");
        if (eaCardKey) seenIds.add(eaCardKey);
        if (eaJobId) seenIds.add(`id:${eaJobId}`);
        if (run.pendingSingleJobId) seenIds.add(`id:${run.pendingSingleJobId}`);
        if (run.pendingSingleCardKey) seenIds.add(run.pendingSingleCardKey);

        emitLog(`Resuming Easy Apply flow for "${eaTitle}" at ${eaCompany}...`, "info", myRunId);
        const eaWaitStart = Date.now();
        let eaContainer = findActiveEasyApplyContainer();
        while (!eaContainer && Date.now() - eaWaitStart < 7000 && !isCancelled(myRunId)) {
          if (!(await cancellableSleep(250, myRunId))) break;
          eaContainer = findActiveEasyApplyContainer();
        }

        let res;
        try {
          res = await handleLinkedInEasyApplyModal(
            config,
            userProfile,
            qaMemory,
            eaTitle,
            eaCompany,
            (txt, lvl) => emitLog(txt, lvl, myRunId),
            true,
            false,
            eaUrl,
            Array.isArray(pendingEA.matchedSkills) ? pendingEA.matchedSkills.join(", ") : "",
            myRunId,
            { alreadyOpened: true, runSerial: run.serial }
          );
        } catch (eaErr) {
          await closeAndDiscardEasyApplyModal(myRunId).catch(() => {});
          res = {
            status: "COULDNT",
            issue_kind: "couldnt",
            reason: `Easy Apply error: ${eaErr?.message || eaErr}`,
          };
        }

        if (res.status === "ABORTED" || isCancelled(myRunId)) {
          await syncProgress("cancelled", "Stopped by user", { pendingEasyApply: null });
          return;
        }

        if (res.status === "CLOSED_OR_EXPIRED") {
          stats.skipped++;
          emitLog(`Skipped "${eaTitle}" at ${eaCompany} — ${res.reason}`, "warn", myRunId);
        } else if (res.status === "APPLIED") {
          stats.applied++;
          stats.newApplied = (stats.newApplied || 0) + 1;
          emitLog(`Applied via Easy Apply: "${eaTitle}" at ${eaCompany}`, "success", myRunId);
          await safeSendMessage({
            type: "RECORD_EASY_APPLY_OUTCOME",
            payload: {
              jobId: eaJobId,
              job_id: pendingEA.job_id || "",
              title: eaTitle,
              company: eaCompany,
              location: pendingEA.location || "",
              work_mode: pendingEA.work_mode || "",
              url: eaUrl,
              posted: pendingEA.posted || "",
              fetched_at: pendingEA.fetched_at || nowIso(),
              applied: true,
              status: "APPLIED",
              resume: res.resume || "",
              matchedSkills: pendingEA.matchedSkills || [],
              matchScore: pendingEA.matchScore || 0,
              specialMention: Boolean(pendingEA.isSpecialMention),
              dryRun: Boolean(config.dryRun),
            },
          });
        } else {
          stats.eaFailed++;
          emitLog(`Easy Apply issue saved to report: "${eaTitle}" at ${eaCompany} — ${res.reason}`, "warn", myRunId);
          await safeSendMessage({
            type: "RECORD_EASY_APPLY_OUTCOME",
            payload: {
              jobId: eaJobId,
              job_id: pendingEA.job_id || "",
              title: eaTitle,
              company: eaCompany,
              location: pendingEA.location || "",
              work_mode: pendingEA.work_mode || "",
              url: eaUrl,
              posted: pendingEA.posted || "",
              fetched_at: pendingEA.fetched_at || nowIso(),
              description: pendingEA.description || "",
              experience: config.filterExperience ? "0-1 yrs / Entry Level" : "",
              applied: false,
              status: res.status,
              issue_kind: res.issue_kind || "couldnt",
              step: res.step || "",
              reason: res.reason || "Easy Apply did not complete",
              unanswered: res.unanswered || [],
              validation_errors: res.validation_errors || [],
              resume: res.resume || "",
              matchedSkills: pendingEA.matchedSkills || [],
              matchScore: pendingEA.matchScore || 0,
              specialMention: Boolean(pendingEA.isSpecialMention),
              dryRun: Boolean(config.dryRun),
            },
          });
        }

        const backTarget = resolveListingUrl(pendingEA.returnSearchUrl, pendingEA.startPageUrl, entryListingUrl, preservedStartUrl);
        await syncProgress("scanning", `${queryLabel} — completed Easy Apply for ${eaTitle}`, {
          pendingEasyApply: null,
          pendingSingleJobId: "",
          pendingSingleCardKey: "",
        });
        if (backTarget && (await returnToListingUrl(
          backTarget,
          `Completed Easy Apply for ${eaTitle} — returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`,
          { pendingEasyApply: null }
        ))) {
          return;
        }
        return;
      }

      // If auto_roles landed on a non-search LinkedIn page (e.g. /jobs/ home) without a returnSearchUrl, go to the search URL first
      if (run.mode === "auto_roles" && !isSearchPageUrl() && !(isSingleJobView() && entryListingUrl)) {
        const targetUrl = buildSearchUrl(currentQuery, config);
        await syncProgress("searching", `Navigating to ${queryLabel}...`, { returnSearchUrl: "", startPageUrl: targetUrl });
        window.location.assign(targetUrl);
        return;
      }

      dismissForeignModals();
      if (!isSingleJobView() && findActiveEasyApplyContainer()) {
        await closeAndDiscardEasyApplyModal(myRunId);
      }

      // Handle landing on a single /jobs/view/<id>/ page after a card click triggered navigation
      if (isSingleJobView() && entryListingUrl) {
        const curId = currentPageJobId() || run.pendingSingleJobId || `${Date.now()}`;
        const curKey = currentPageJobId()
          ? `id:${currentPageJobId()}`
          : (run.pendingSingleCardKey || `id:${curId}`);
        const alreadySeen = seenIds.has(curKey) ||
          (run.pendingSingleJobId && seenIds.has(`id:${run.pendingSingleJobId}`)) ||
          (run.pendingSingleCardKey && seenIds.has(run.pendingSingleCardKey));
        if (!alreadySeen && pageProcessed < maxPerPage) {
          seenIds.add(curKey);
          if (run.pendingSingleJobId) seenIds.add(`id:${run.pendingSingleJobId}`);
          if (run.pendingSingleCardKey) seenIds.add(run.pendingSingleCardKey);
          stats.scanned++;
          pageProcessed++;
          try {
            const detailRoot = await waitForSingleJobViewReady(7000, myRunId);
            const job = await parseDetail(detailRoot, null, true, run.pendingSingleFallback || null, myRunId);
            if (clean(job.title) || clean(job.company)) {
              await processSingleJobCandidate({
                job,
                config,
                userProfile,
                qaMemory,
                stats,
                externalBatch,
                isBatchMode: true,
                runId: myRunId,
                runContext: {
                  serial: run.serial,
                  cardKey: curKey,
                  returnSearchUrl: entryListingUrl,
                  startPageUrl: preservedStartUrl || entryListingUrl,
                  isUnloading: () => unloading,
                  onBeforeNavigateClick: (pendingPayload) => syncProgress("scanning", `${queryLabel} — opening Easy Apply...`, {
                    pendingEasyApply: pendingPayload,
                  }),
                },
              });
            }
          } catch (singleErr) {
            stats.skipped++;
            emitLog(`Skipped job ${curId} after error: ${singleErr?.message || singleErr}`, "warn", myRunId);
            await recordScanErrorToReport({
              job: { jobId: curId, url: window.location.href },
              title: detailTitle(topCard(getDetailRoot())) || "",
              company: "",
              reason: `Skipped after error: ${singleErr?.message || singleErr}`,
              stats,
              config,
              runId: myRunId,
            });
          }
          await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
        }
        if (await returnToListingUrl(
          entryListingUrl,
          `Processed job ${curId} — returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`
        )) {
          return;
        }
      }

      if (!run.returnSearchUrl) {
        emitLog(`Scanning ${queryLabel}...`, "info", myRunId);
      }
      let searchPageUrl = isSingleJobView() ? entryListingUrl : window.location.href;
      await syncProgress("loading", `${queryLabel} — loading cards...`, {
        returnSearchUrl: searchPageUrl && !isSingleJobViewUrl(searchPageUrl) ? searchPageUrl : "",
        startPageUrl: preservedStartUrl || (searchPageUrl && !isSingleJobViewUrl(searchPageUrl) ? searchPageUrl : ""),
      });

      while (pageProcessed < maxPerPage && !isCancelled(myRunId) && !unloading) {
        if (!(await waitWhilePaused(myRunId, () => syncProgress("paused", `Paused on ${queryLabel}`)))) break;

        if (isSingleJobView() && entryListingUrl) {
          if (await returnToListingUrl(entryListingUrl, `Moved to specific job page — returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`)) {
            return;
          }
        }
        if (!isSingleJobView() && isSupportedListingUrl(window.location.href, preservedStartUrl)) {
          searchPageUrl = window.location.href;
        }

        const cardsResult = await loadCards(
          maxPerPage - pageProcessed,
          myRunId,
          (ph, _cnt, txt) => syncProgress(ph, `${queryLabel} — ${txt}`),
          seenIds
        );
        const completionReason = cardsResult?.completionReason || "";
        if (isCancelled(myRunId) || unloading) break;
        if (!isSupportedListingUrl(window.location.href, preservedStartUrl) && !isSingleJobView()) {
          await recoverJobsPageUrl(myRunId, searchPageUrl);
        }

        // Log completion reason for diagnostics
        if (completionReason) {
          emitLog(`loadCards completed: ${completionReason}`, "info", myRunId);
        }

        if (!cardsResult.length) {
          if (pageProcessed === 0) emitLog(`No job cards found for ${queryLabel}.`, "warn", myRunId);
          break;
        }

        if (cardsResult.length === 1 && cardsResult[0].isSingleJob) {
          const curId = currentPageJobId() || `${Date.now()}`;
          if (!seenIds.has("id:" + curId)) {
            seenIds.add("id:" + curId);
            stats.scanned++;
            pageProcessed++;
            try {
              const detailRoot = await waitForSingleJobViewReady(5000, myRunId);
              const job = await parseDetail(detailRoot, null, true, null, myRunId);
              if (clean(job.title) || clean(job.company)) {
                await processSingleJobCandidate({ job, config, userProfile, qaMemory, stats, externalBatch, isBatchMode: true, runId: myRunId });
              } else {
                stats.skipped++;
                emitLog(`Skipped unreadable LinkedIn job (${curId}).`, "warn", myRunId);
              }
            } catch (singleErr) {
              stats.skipped++;
              emitLog(`Skipped job ${curId} after error: ${singleErr?.message || singleErr}`, "warn", myRunId);
              await recordScanErrorToReport({
                job: { jobId: curId, url: window.location.href },
                title: detailTitle(topCard(getDetailRoot())) || "",
                company: "",
                reason: `Skipped after error: ${singleErr?.message || singleErr}`,
                stats,
                config,
                runId: myRunId,
              });
            }
          }
          if (entryListingUrl && (await returnToListingUrl(entryListingUrl, `Returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`))) {
            return;
          }
          break;
        }

        let processedInPass = 0;
        let seenInPass = 0;
        emitLog(`Found ${cardsResult.length} job card(s) on page ${pageTurns + 1}.`, "info", myRunId);
        if (cardsResult.length <= 2 && !isSingleJobView()) {
          emitLog(`[DOM Diag] ${summarizeListDomDiag(cardsResult)}`, "warn", myRunId);
        }
        for (let i = 0; i < cardsResult.length && pageProcessed < maxPerPage && !isCancelled(myRunId) && !unloading; i++) {
          if (!(await waitWhilePaused(myRunId, () => syncProgress("paused", `Paused at card ${pageProcessed + 1}`)))) break;
          dismissForeignModals();

          if (isSingleJobView() || (!isSupportedListingUrl(window.location.href, preservedStartUrl) && !(await recoverJobsPageUrl(myRunId, searchPageUrl)))) {
            if (await returnToListingUrl(searchPageUrl, "Page moved off job list — returning to starting page...")) {
              return;
            }
            await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
            break;
          }

          const ref = cardsResult[i];
          const refKey = ref.id ? `id:${ref.id}` : ref.key;
          if (refKey && seenIds.has(refKey)) {
            seenInPass++;
            continue;
          }

          let card = null;
          let cardId = ref.id || "";
          let dedupeKey = refKey;
          let job = null;
          let countedThisCard = false;

          try {
            card = await restoreCard(ref, myRunId);
            if (isCancelled(myRunId) || unloading) break;
            if (isSingleJobView() || !isSupportedListingUrl(window.location.href, preservedStartUrl)) {
              if (await returnToListingUrl(searchPageUrl, "Page moved to specific job view — returning to starting page...")) {
                return;
              }
              break;
            }
            if (!card) {
              const snapshotTitle = clean(ref.fallback?.title || "");
              const snapshotCompany = clean(ref.fallback?.company || "");
              if (dedupeKey) seenIds.add(dedupeKey);
              if (snapshotTitle && !isUiNoiseTitle(snapshotTitle) && snapshotCompany && !ref.easyApply) {
                stats.scanned++;
                pageProcessed++;
                processedInPass++;
                const snapshotJob = await buildJobFromCardSnapshot(null, ref, searchPageUrl, myRunId);
                await processSingleJobCandidate({
                  job: { ...snapshotJob, directFromCardNoPane: true },
                  config,
                  userProfile,
                  qaMemory,
                  stats,
                  externalBatch,
                  isBatchMode: true,
                  runId: myRunId,
                });
                if (externalBatch.length >= 15) {
                  await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
                }
              } else if (ref.fallback?.title || ref.id) {
                stats.scanned++;
                pageProcessed++;
                stats.skipped++;
                const missTitle = snapshotTitle || "Job";
                const missCompany = snapshotCompany || "Company";
                emitLog(`Skipped "${missTitle}" at ${missCompany} — card disappeared while scrolling (logged to report)`, "warn", myRunId);
                await recordScanErrorToReport({
                  job: {
                    jobId: ref.id || "",
                    url: ref.id ? `https://www.linkedin.com/jobs/view/${ref.id}/` : searchPageUrl,
                    location: ref.fallback?.location || "",
                    posted: ref.fallback?.posted || "",
                  },
                  title: missTitle,
                  company: missCompany,
                  reason: "Job card could not be reopened in LinkedIn results list",
                  stats,
                  config,
                  runId: myRunId,
                });
              }
              continue;
            }

            cardId = getCardId(card) || ref.id;
            dedupeKey = cardId ? `id:${cardId}` : ref.key;
            if (dedupeKey && seenIds.has(dedupeKey)) {
              seenInPass++;
              continue;
            }

            await syncProgress("scanning", `${queryLabel} — reading ${pageProcessed + 1}/${maxPerPage}: ${ref.fallback?.title || "job"}`, {
              returnSearchUrl: searchPageUrl,
              startPageUrl: preservedStartUrl || searchPageUrl,
              pendingSingleJobId: cardId || "",
              pendingSingleCardKey: dedupeKey || "",
              pendingSingleFallback: ref.fallback || null,
            });

            if (!isSearchPageUrl() && !getDetailRoot()) {
              job = await buildJobFromCardSnapshot(card, ref, searchPageUrl, myRunId);
              job.directFromCardNoPane = true;
            } else {
              const prevTitle = clean(detailTitle(topCard(getDetailRoot())));
              for (let attempt = 0; attempt < 2 && !isCancelled(myRunId) && !unloading; attempt++) {
                let detail = { root: null, matched: false };
                try {
                  clickCard(card, attempt > 0);
                  if (unloading) break;
                  if (!isLinkedInHostUrl() || (!isSupportedListingUrl(window.location.href, preservedStartUrl) && !isSingleJobView())) {
                    if (!(await recoverJobsPageUrl(myRunId, searchPageUrl))) {
                      if (await returnToListingUrl(searchPageUrl, "Card click left LinkedIn Jobs — returning to jobs page...")) {
                        return;
                      }
                      return;
                    }
                    job = await buildJobFromCardSnapshot(visibleCardFor(ref) || card, ref, searchPageUrl, myRunId);
                    job.directFromCardNoPane = true;
                    break;
                  }
                  const waitMs = (attempt === 0 && !getDetailRoot() && !isSingleJobView()) ? 2500 : 7500;
                  detail = await waitForDetail(card, waitMs, myRunId, prevTitle);
                } catch (e) {
                  detail = { root: getDetailRoot(), matched: false };
                }
                if (isCancelled(myRunId) || unloading) break;
                if (isSingleJobView() && !detail.root) {
                  detail.root = await waitForSingleJobViewReady(5000, myRunId);
                  detail.matched = Boolean(detail.root);
                }
                try {
                  job = await parseDetail(detail.root, card, detail.matched, ref.fallback, myRunId);
                } catch (e) {
                  job = null;
                }
                const complete = Boolean(job && job.title && job.company && job.description && job.description.length >= 80 && (job.apply_method !== "unknown" || isAlreadyAppliedInRightPane()));
                if (complete || isSingleJobView()) break;
                if (!detail.root && !getDetailRoot()) {
                  if (cardId && (isSearchPageUrl() || isCompanyJobsUrl(searchPageUrl) || isSavedJobsUrl(searchPageUrl))) {
                    await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
                    await syncProgress("scanning", `${queryLabel} — opening job ${cardId}...`, {
                      returnSearchUrl: searchPageUrl,
                      startPageUrl: preservedStartUrl || searchPageUrl,
                      pendingSingleJobId: cardId,
                      pendingSingleCardKey: dedupeKey || "",
                      pendingSingleFallback: ref.fallback || null,
                    });
                    window.location.assign(`https://www.linkedin.com/jobs/view/${cardId}/`);
                    return;
                  }
                  job = await buildJobFromCardSnapshot(card, ref, searchPageUrl, myRunId);
                  job.directFromCardNoPane = true;
                  break;
                }
                if (attempt === 0) await cancellableSleep(rand(500, 900), myRunId);
              }
            }
            if (isCancelled(myRunId) || unloading) break;

            processedInPass++;
            pageProcessed++;
            stats.scanned++;
            countedThisCard = true;

            if (!job) {
              job = await buildJobFromCardSnapshot(card, ref, searchPageUrl, myRunId);
              if (!getDetailRoot()) job.directFromCardNoPane = true;
            }

            if (dedupeKey) seenIds.add(dedupeKey);
            if (cardId) seenIds.add(`id:${cardId}`);
            if (isUiNoiseTitle(job.title) || (!clean(job.title) && !clean(job.company))) {
              stats.skipped++;
              emitLog(`Skipped non-job card ${cardId || pageProcessed}.`, "info", myRunId);
            } else {
              await processSingleJobCandidate({
                job,
                config,
                userProfile,
                qaMemory,
                stats,
                externalBatch,
                isBatchMode: true,
                runId: myRunId,
                runContext: {
                  serial: run.serial,
                  cardKey: dedupeKey || (cardId ? `id:${cardId}` : ""),
                  returnSearchUrl: searchPageUrl,
                  startPageUrl: preservedStartUrl || searchPageUrl,
                  isUnloading: () => unloading,
                  onBeforeNavigateClick: (pendingPayload) => syncProgress("scanning", `${queryLabel} — opening Easy Apply...`, {
                    pendingEasyApply: pendingPayload,
                  }),
                },
              });
            }
            if (externalBatch.length >= 15) {
              await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
            }
            if (isSingleJobView() || !isSupportedListingUrl(window.location.href, preservedStartUrl)) {
              if (await returnToListingUrl(
                searchPageUrl,
                `Moved to specific job page — returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`
              )) {
                return;
              }
            }
            await syncProgress("scanning", `${queryLabel} — ${job.title || "job"} processed`, {
              pendingSingleJobId: "",
              pendingSingleCardKey: "",
              pendingSingleFallback: null,
            });
            if (!(await cancellableSleep(rand(Math.max(900, delayMs - 600), delayMs + 600), myRunId))) break;
          } catch (cardErr) {
            if (isCancelled(myRunId) || unloading) break;
            if (!countedThisCard) {
              processedInPass++;
              pageProcessed++;
              stats.scanned++;
            }
            if (dedupeKey) seenIds.add(dedupeKey);
            if (cardId) seenIds.add(`id:${cardId}`);
            await closeAndDiscardEasyApplyModal(myRunId).catch(() => {});
            stats.skipped++;
            const errTitle = clean(job?.title || ref.fallback?.title || "");
            const errCompany = clean(job?.company || ref.fallback?.company || "");
            const errMsg = clean(cardErr?.message || cardErr) || "Unexpected error while processing job";
            emitLog(`Skipped "${errTitle || "Job"}" at ${errCompany || "Company"} after error: ${errMsg}`, "warn", myRunId);
            await recordScanErrorToReport({
              job: job || {
                jobId: cardId,
                url: cardId ? `https://www.linkedin.com/jobs/view/${cardId}/` : searchPageUrl,
                location: ref.fallback?.location || "",
                posted: ref.fallback?.posted || "",
              },
              title: errTitle,
              company: errCompany,
              reason: `Skipped after error: ${errMsg}`,
              stats,
              config,
              runId: myRunId,
            });
            if (isSingleJobView() || !isSupportedListingUrl(window.location.href, preservedStartUrl)) {
              if (await returnToListingUrl(
                searchPageUrl,
                `Moved to specific job page — returning to ${run.mode === "current_page" ? "starting page" : "search results"}...`
              )) {
                return;
              }
            }
            await syncProgress("scanning", `${queryLabel} — skipped job after error`, {
              pendingSingleJobId: "",
              pendingSingleCardKey: "",
              pendingSingleFallback: null,
            });
          }
        }

        if (unloading) break;

        // Paginate across search pages when more jobs are requested
        if (pageProcessed < maxPerPage && !isCancelled(myRunId)) {
          const nextBtn = findNextPageButton();
          const prevFirstKey = cardsResult[0]?.key || "";
          const liveUnseen = collectCards().filter((c) => {
            const cid = getCardId(c);
            const k = cid ? `id:${cid}` : cardKey(c);
            return k && !seenIds.has(k);
          });
          if (liveUnseen.length > 0 && samePageRetries < 2) {
            samePageRetries++;
            emitLog(`Found ${liveUnseen.length} more job card(s) on page ${pageTurns + 1} — continuing before next page...`, "info", myRunId);
            continue;
          }
          if (cardsResult.length <= 1 && nextBtn && samePageRetries < 1) {
            samePageRetries++;
            if (!(await cancellableSleep(1000, myRunId))) break;
            continue;
          }
          if (nextBtn && pageTurns < 15 && (processedInPass > 0 || seenInPass > 0) && prevFirstKey !== lastPaginatedFirstKey) {
            lastPaginatedFirstKey = prevFirstKey;
            samePageRetries = 0;
            pageTurns++;
            emitLog(`Moving to page ${pageTurns + 1}...`, "info", myRunId);
            await syncProgress("loading", `${queryLabel} — page ${pageTurns + 1}`);
            nextBtn.scrollIntoView({ behavior: "smooth", block: "center" });
            dispatchClickSequence(nextBtn);
            if (!(await cancellableSleep(1200, myRunId))) break;
            const pageWaitStart = Date.now();
            while (Date.now() - pageWaitStart < 5000 && !isCancelled(myRunId)) {
              const nextCards = collectCards();
              if (nextCards.length && cardKey(nextCards[0]) !== prevFirstKey) break;
              if (!(await cancellableSleep(350, myRunId))) break;
            }
            continue;
          }
        }
        break;
      }

      if (unloading) return;

      // Always flush discovered external jobs for this page before moving or exiting
      await syncProgress("syncing", `Saving external jobs from ${queryLabel}...`);
      await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);

      if (isCancelled(myRunId)) {
        await safeSendMessage({
          type: "UPDATE_UNIFIED_RUN",
          serial: run.serial,
          patch: { running: false, paused: false, phase: "cancelled", finishedAt: nowIso(), current: "Stopped by user", stats, returnSearchUrl: "" },
        });
        return;
      }

      const nextIndex = (run.currentIndex || 0) + 1;
      if (run.mode === "auto_roles" && nextIndex < (run.queries?.length || 0)) {
        const nextQuery = run.queries[nextIndex];
        const nextUrl = buildSearchUrl(nextQuery, config);
        const upd = await safeSendMessage({
          type: "UPDATE_UNIFIED_RUN",
          serial: run.serial,
          patch: {
            currentIndex: nextIndex,
            queryProcessed: 0,
            pageTurns: 0,
            singleViewHops: 0,
            returnSearchUrl: "",
            startPageUrl: nextUrl,
            boundTabUrl: nextUrl,
            pendingSingleJobId: "",
            pendingSingleCardKey: "",
            pendingEasyApply: null,
            phase: "searching",
            current: `Navigating to query ${nextIndex + 1}/${run.queries.length}: ${nextQuery}`,
            stats,
            seenJobIds: Array.from(seenIds).slice(-600),
          },
        });
        if (!upd || upd.stopRequested || isCancelled(myRunId)) return;
        emitLog(`Moving to query ${nextIndex + 1}/${run.queries.length}: "${nextQuery}"...`, "info", myRunId);
        window.location.assign(nextUrl);
        return;
      }

      // All done!
      await safeSendMessage({
        type: "UPDATE_UNIFIED_RUN",
        serial: run.serial,
        patch: {
          running: false,
          paused: false,
          phase: "done",
          finishedAt: nowIso(),
          returnSearchUrl: "",
          pendingSingleJobId: "",
          current: `Completed — Scanned: ${stats.scanned}, Applied: ${stats.applied}, EA Issues: ${stats.eaFailed}, Skipped: ${stats.skipped}, External Saved: ${stats.savedExternal}`,
          stats,
        },
      });
      await safeSendMessage({ type: "FLUSH_PENDING_SYNCS" });
      emitLog(
        `Finished! Scanned: ${stats.scanned} | Applied: ${stats.applied} | Easy Apply Issues: ${stats.eaFailed} | External Saved: ${stats.savedExternal} | Skipped: ${stats.skipped}`,
        "success",
        myRunId
      );
    } catch (err) {
      await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId).catch(() => {});
      if (!isCancelled(myRunId)) {
        emitLog(`Run error: ${err.message}`, "error", myRunId);
        await safeSendMessage({
          type: "UPDATE_UNIFIED_RUN",
          serial: run.serial,
          patch: { running: false, phase: "error", error: err.message, finishedAt: nowIso(), stats, returnSearchUrl: "" },
        });
      }
    } finally {
      window.removeEventListener?.("beforeunload", onBeforeUnload);
      if (activeRunId === myRunId) activeRunId = 0;
    }
  }

  async function applyToCurrentJob(config, userProfile, qaMemory) {
    const myRunId = beginRun();
    const stats = { scanned: 0, skipped: 0, applied: 0, newApplied: 0, alreadyApplied: 0, eligible: 0, review: 0, eaFailed: 0, savedExternal: 0, duplicates: 0, rejected: 0, unknown: 0 };
    let outcome = "skipped";
    let title = "";
    let company = "";
    try {
      dismissForeignModals();
      const root = getDetailRoot();
      if (!root) {
        emitLog("Open a LinkedIn job detail view first.", "warn", myRunId);
        outcome = "no_detail";
        return;
      }
      const job = await parseDetail(root, null, true, null, myRunId);
      title = job?.title || "";
      company = job?.company || "";
      stats.scanned = 1;
      const externalBatch = [];
      await processSingleJobCandidate({
        job,
        config: { ...config, enableRoleFilter: false, requireAnalystResponsibilities: false },
        userProfile,
        qaMemory,
        stats,
        externalBatch,
        isBatchMode: false,
        runId: myRunId,
      });
      await flushExternalBatch(externalBatch, stats, config.dryRun, myRunId);
      if (stats.applied > 0 || stats.newApplied > 0) outcome = "applied";
      else if (stats.alreadyApplied > 0) outcome = "already_applied";
      else if (stats.eaFailed > 0) outcome = "issue";
      else if (stats.savedExternal > 0) outcome = "external_saved";
      else outcome = "skipped";
    } catch (err) {
      outcome = "error";
      if (!isCancelled(myRunId)) emitLog(`Error on current job: ${err.message}`, "error", myRunId);
    } finally {
      if (activeRunId === myRunId) activeRunId = 0;
      safeSendMessage({ type: "SINGLE_APPLY_FINISHED", stats, outcome, title, company });
    }
  }

  function summarizeListDomDiag(cards = null) {
    const listRoot = findListRoot();
    const rightRoot = getDetailRoot();
    const describeNode = (el) => {
      if (!el) return "none";
      const cls = String(el.className || "").trim().split(/\s+/).filter(Boolean).slice(0, 2).join(".");
      const dv = el.getAttribute?.("data-view-name") || el.getAttribute?.("data-testid") || "";
      const role = el.getAttribute?.("role") || "";
      return `${el.tagName}${cls ? "." + cls : ""}${dv ? `[${dv}]` : ""}${role ? `[role=${role}]` : ""}`;
    };
    const rectStr = (el) => {
      if (!el || !el.getBoundingClientRect) return "none";
      const r = el.getBoundingClientRect();
      return `${Math.round(r.left)},${Math.round(r.top)},${Math.round(r.width)}x${Math.round(r.height)}`;
    };
    const jobLinks = document.querySelectorAll("a[href*='/jobs/view/'], a[href*='currentJobId=']").length;
    const liCount = document.querySelectorAll("main li, .jobs-search-results-list li, [role='main'] li").length || document.querySelectorAll("li").length;
    const jobAttrCount = document.querySelectorAll("[data-job-id], [data-occludable-job-id], [data-job-posting-id], [data-entity-urn*='jobPosting'], [data-chameleon-result-urn*='jobPosting']").length;
    const dvJobCount = document.querySelectorAll("[data-view-name*='job'], [data-testid*='job']").length;
    const listChildren = listRoot ? (listRoot.children?.length || 0) : 0;
    const rawFirst = Array.isArray(cards) ? cards[0] : null;
    const first = rawFirst?.element || (rawFirst?.nodeType ? rawFirst : null) || collectCards()[0] || null;
    const parent = first ? first.parentElement : null;
    const grand = parent ? parent.parentElement : null;
    const parentCh = parent ? (parent.children?.length || 0) : 0;
    const grandCh = grand ? (grand.children?.length || 0) : 0;
    let sibVis = 0;
    let sibBox = 0;
    if (parent && parent.children) {
      for (const ch of parent.children) {
        if (!isVisible(ch)) continue;
        sibVis++;
        const r = ch.getBoundingClientRect();
        if (r.width >= 150 && r.height >= 40) sibBox++;
      }
    }
    return `win=${window.innerWidth}x${window.innerHeight} url=${location.pathname} list=${describeNode(listRoot)}(ch=${listChildren},${rectStr(listRoot)}) detail=${describeNode(rightRoot)}(${rectStr(rightRoot)}) raw={li:${liCount},jobLinks:${jobLinks},jobAttr:${jobAttrCount},dvJob:${dvJobCount}} card0=${describeNode(first)}(${rectStr(first)}) parent=${describeNode(parent)}(ch=${parentCh},vis=${sibVis},box=${sibBox}) grand=${describeNode(grand)}(ch=${grandCh})`;
  }

  function diagnosePage() {
    const listRoot = findListRoot();
    const rightRoot = getDetailRoot();
    const cards = collectCards();
    const eaBtn = findEasyApplyButton();
    const modalInfo = findActiveEasyApplyContainer();
    return {
      url: window.location.href,
      twoPane: window.innerWidth >= 700 && Boolean(listRoot),
      listRootFound: Boolean(listRoot),
      cardCount: cards.length,
      nextPageFound: Boolean(findNextPageButton()),
      rightPaneFound: Boolean(rightRoot),
      title: detailTitle(topCard(rightRoot)),
      easyApplyFound: Boolean(eaBtn),
      easyApplyBtnText: eaBtn ? clean(eaBtn.innerText || eaBtn.getAttribute("aria-label") || "").slice(0, 45) : "",
      modalOpen: Boolean(modalInfo),
      modalType: modalInfo ? modalInfo.type : "",
      modalFieldsCount: modalInfo ? queryAllDeep("input, select, textarea", modalInfo.el).length : 0,
      domSummary: summarizeListDomDiag(cards),
    };
  }

  // ──────────────────────────────────────────────────────────────────────────────
  // Message Listener & Tab-Owned Resume
  // ──────────────────────────────────────────────────────────────────────────────

  chrome.runtime.onMessage.addListener((request, _sender, sendResponse) => {
    if (!request || !request.type) return false;
    const isTopFrame = !window.top || window === window.top;

    if (!isTopFrame && request.type !== "EXECUTE_MODAL_IN_FRAME" && request.type !== "ABORT_UNIFIED_RUN") {
      return false;
    }

    if (request.type === "EXECUTE_UNIFIED_RUN") {
      const run = request.run;
      if (!run) { sendResponse({ ok: false, error: "Missing run state" }); return false; }
      safeSendMessage({ type: "UPDATE_UNIFIED_RUN", serial: run.serial, patch: { awaitingInitialMessage: false } });
      if (run.mode === "auto_roles" && (run.currentIndex || 0) === 0) {
        const firstUrl = buildSearchUrl(run.queries[0], run.config || {});
        if (window.location.href === firstUrl) {
          sendResponse({ ok: true, started: true });
          runUnifiedPage({ ...run, awaitingInitialMessage: false });
        } else {
          sendResponse({ ok: true, navigating: true });
          window.location.assign(firstUrl);
        }
        return false;
      }
      runUnifiedPage({ ...run, awaitingInitialMessage: false });
      sendResponse({ ok: true, started: true });
      return false;
    }

    if (request.type === "PAUSE_UNIFIED_RUN") {
      runPaused = true;
      sendResponse({ ok: true });
      return false;
    }

    if (request.type === "RESUME_UNIFIED_RUN") {
      runPaused = false;
      sendResponse({ ok: true });
      return false;
    }

    if (request.type === "ABORT_UNIFIED_RUN") {
      cancelActiveRuns();
      sendResponse({ ok: true, aborted: true });
      return false;
    }

    if (request.type === "EXECUTE_APPLY_CURRENT_JOB") {
      const p = request.payload || {};
      applyToCurrentJob(p.config || {}, p.userProfile || {}, p.qaMemory || []);
      sendResponse({ ok: true, started: true });
      return false;
    }

    if (request.type === "DIAGNOSE_LINKEDIN_PAGE") {
      sendResponse(diagnosePage());
      return false;
    }

    if (request.type === "EXECUTE_MODAL_IN_FRAME") {
      const p = request.payload || {};
      const myRunId = beginRun();
      handleLinkedInEasyApplyModal(
        p.config || {}, p.userProfile || {}, p.qaMemory || [],
        p.jobTitle || "", p.company || "",
        (txt, lvl) => emitLog(txt, lvl, myRunId),
        Boolean(p.isBatchMode), true, p.jobUrl || "", p.skills || "", myRunId
      )
        .then((res) => sendResponse(res))
        .catch((err) => sendResponse({ status: "COULDNT", reason: err.message }))
        .finally(() => { if (activeRunId === myRunId) activeRunId = 0; });
      return true;
    }

    return false;
  });

  // Only resume an in-progress run if background confirms THIS exact tab owns it
  const startOwnedRunIfReady = () => {
    if (window.top && window !== window.top) return;
    safeSendMessage({ type: "CHECK_UNIFIED_OWNERSHIP" }).then(async (res) => {
      if (res && res.ok && res.run && res.run.running && !res.run.stopRequested) {
        if (isSignInOrChallengePage()) {
          await safeSendMessage({
            type: "UPDATE_UNIFIED_RUN",
            serial: res.run.serial,
            patch: {
              paused: true,
              phase: "paused",
              current: "LinkedIn sign-in/challenge detected — solve it and click Resume.",
            },
          });
          emitLog("Sign-in or security challenge detected. Solve it on LinkedIn, then click Resume.", "warn");
          return;
        }
        if (!isSupportedListingUrl(location.href, res.run.startPageUrl, res.run.pendingEasyApply)) {
          const msg = `Unexpected redirect away from LinkedIn Jobs (${location.pathname || location.href}).`;
          emitLog(msg, "warn");
          await safeSendMessage({
            type: "UPDATE_UNIFIED_RUN",
            serial: res.run.serial,
            patch: {
              running: false,
              paused: false,
              phase: "error",
              error: msg,
              finishedAt: nowIso(),
              current: msg,
            },
          });
          return;
        }
        runUnifiedPage(res.run);
      }
    });
  };
  if (document.readyState === "loading" && !document.body) {
    document.addEventListener("DOMContentLoaded", startOwnedRunIfReady, { once: true });
  } else {
    startOwnedRunIfReady();
  }

  function isLinkedInJobsUrl() {
    return /^https:\/\/(?:[\w-]+\.)?linkedin\.com\/jobs\//i.test(location.href);
  }
})();
