"""Company careers pages, read directly every day.

The list is data/employers/company_portals.csv: one row per company with its
official careers portal, built by tools/find_careers_pages.py and
tools/build_company_portals.py. Each row says how the agent reads it:

  job feed       the careers portal runs on Workday, Greenhouse, Lever, Ashby
                 or SmartRecruiters; that feed is searched by its own
                 collector (see core/employers.apply_rotation), not here.
  careers page   this collector opens the careers page, and the "see all
                 openings" page it links to, and keeps every link that names
                 an analyst-type role and points at a posting, plus any
                 schema.org JobPosting the page publishes. For a handful of
                 relevant titles per company it opens the posting to read its
                 location and text, so scoring and the India check work.
                 For known JS-heavy ATS (Oracle, Taleo, SuccessFactors, iCIMS,
                 Darwinbox, Phenom, Keka, Zoho, Workable, Eightfold), the
                 collector uses Playwright to render the page and paginate.

What it cannot see: careers sites that draw their job list with JavaScript
after the page loads, or behind a search form (many Taleo, SuccessFactors,
iCIMS and Oracle sites). Those rows say so in the list, and their jobs reach
you only through the other sources.

Rules kept here: robots.txt is respected, LinkedIn and Naukri are refused by
the shared HTTP client, one request at a time per company. A job counts as
open while the company's own careers page lists it (enrichment/verify.py);
links that read like a page of many jobs stay "uncertain".
"""

from __future__ import annotations

import csv
import json
import logging
import re
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

from collectors.base import BlockedHostError, Collector, clip, is_no_fetch, looks_remote, strip_html
from core.models import Job
from core.runtime import fingerprint

try:
    from collectors.playwright_fetcher import fetch_js_careers_page, JS_ATS_PATTERNS
    PLAYWRIGHT_AVAILABLE = True
except Exception:
    PLAYWRIGHT_AVAILABLE = False

UA = "Mozilla/5.0 (compatible; jobhunt personal job search; reads public careers pages once a day)"
PAGE_H = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}

_log = logging.getLogger("jobhunt")

LLM_EXTRACT_SYSTEM = (
    "You extract individual job-posting links from a careers page. "
    "You may only use the anchors supplied. Never invent or rewrite a URL. "
    "Reply with JSON only."
)

LLM_EXTRACT_PROMPT = """Company: {company}
Page: {url}

Anchors on the page (title -> absolute URL):
{anchors}

Pick only anchors that are individual job postings for one of these role families:
{roles}

Reply as JSON with exactly this shape:
{{"jobs":[{{"title":"posting title","url":"exact URL from the list","location":""}}]}}

Rules:
- Copy each URL exactly from the anchor list. Do not construct URLs.
- Leave out navigation, login, search, privacy, "view all jobs" and generic careers links.
- At most {max_jobs} jobs. Prefer postings that match the role families.
"""

CAREER_TEXT = re.compile(r"(?i)^\s*(careers?|jobs?|join (us|our team)|work with us|working (at|with) us|"
                         r"life at|opportunities|current openings|open positions|we.?re hiring|career opportunities)\b")
OPENINGS_TEXT = re.compile(r"(?i)(view|see|search|browse|explore|current|all|open)\s+(all\s+)?"
                           r"(jobs|openings|positions|roles|opportunities|vacancies)")
# Category/count links ("Business Analyst ( 42 )", "Data Analyst Jobs for Freshers")
# are multi-job directory pages, not individual postings.
LISTING_LINK_TITLE = re.compile(r"(?i)\b(jobs|vacancies|openings)\b|\burgent(ly)? hiring\b|\(\s*\d+\s*\)\s*$")
LISTING_LINK_URL = re.compile(r"(?i)/[^/]*-jobs-(?:for|in)-[^/]+/?$")
# A job link names a role ("Business Analyst", "Associate Consultant") and points at a posting.
ROLE_TITLE = re.compile(r"(?i)\b(analyst|consultant|associate|trainee|graduate|specialist|intern|executive|"
                        r"analytics (lead|manager|engineer)|scientist)\b")
JOB_URL = re.compile(r"(?i)(/(job|jobs|position|positions|opening|openings|vacanc\w*|requisition|career-opportunit\w*|"
                     r"apply|careers?/[\w-]*\d{3,})\b|[?&](job|jobid|req|reqid|id|gh_jid|lever-origin)=)")
TARGET = re.compile(r"(?i)\b(business analyst|data analyst|analytics|business intelligence|\bbi\b|insights?|mis\b|"
                    r"reporting|strategy|consultant|research analyst|operations analyst|financial analyst|"
                    r"graduate|trainee|associate|analyst)\b")
# Detail budget per company. Can be overridden by priority rank.
DEFAULT_DETAILS_PER_COMPANY = 5
PRIORITY_DETAILS_PER_COMPANY = 20
MAX_PAGES_PER_COMPANY = 10
MAX_JOBS_PER_COMPANY = 100

_robots: dict[str, RobotFileParser] = {}

JS_ATS_KEYS = {
    "oracle recruiting", "taleo", "successfactors", "icims",
    "darwinbox", "phenom", "keka", "zoho recruit",
    "workable", "eightfold", "turbohire", "bamboohr", "freshteam",
    "jobvite", "breezy", "teamtailor",
}


def anchors(html: str, base: str) -> list[tuple[str, str]]:
    out = []
    for m in re.finditer(r"<a\b[^>]*?href\s*=\s*[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", html, re.S | re.I):
        href, text = m.group(1).strip(), re.sub(r"<[^>]+>", " ", m.group(2))
        text = " ".join(unescape(text).split())[:150]
        if href.lower().startswith(("mailto:", "tel:", "javascript:")):
            continue
        out.append((urljoin(base, href), text))
    return out


def _jsonld_postings(html: str, base: str) -> list[dict]:
    out = []
    for m in re.finditer(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
        try:
            data = json.loads(m.group(1).strip())
        except Exception:  # noqa: BLE001
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for it in items:
            if isinstance(it, dict) and it.get("@type") == "JobPosting" and it.get("title"):
                out.append({"title": unescape(str(it["title"]))[:150], "url": urljoin(base, it.get("url") or base),
                            "location": _ld_location(it), "posted": str(it.get("datePosted") or ""),
                            "valid_through": str(it.get("validThrough") or ""),
                            "description": strip_html(str(it.get("description") or ""))})
    return out


def _openings_url(html: str, base: str) -> str | None:
    """First anchor on the page that names 'all openings / jobs / positions'."""
    for href, text in anchors(html, base):
        if OPENINGS_TEXT.search(text):
            return href
    return None


# Character class for both single and double quotes - defined once to avoid raw-string escaping issues
# Character class for both single and double quotes - defined once to avoid raw-string escaping issues
_QUOTE_CLASS = r"[\x27\x22]"


def _pagination_urls(html: str, base: str, current_url: str) -> list[str]:
    """Find all pagination URLs (Next, page numbers, Load More) on a page."""
    urls = []
    seen = set()
    
    # Pattern 1: "Next" link/button
    next_patterns = [
        r"<a[^>]+href=" + _QUOTE_CLASS + r"([^" + _QUOTE_CLASS + r"]+)" + _QUOTE_CLASS + r"[^>]*>\s*(?:next|>|>>|->)\s*</a>",
        r"<button[^>]+onclick=" + _QUOTE_CLASS + r"[^" + _QUOTE_CLASS + r"]*next[^" + _QUOTE_CLASS + r"]*" + _QUOTE_CLASS + r"[^>]*>\s*(?:next|>|>>|->)\s*</button>",
        r"<a[^>]+class=" + _QUOTE_CLASS + r"[^" + _QUOTE_CLASS + r"]*next[^" + _QUOTE_CLASS + r"]*" + _QUOTE_CLASS + r"[^>]*href=" + _QUOTE_CLASS + r"([^" + _QUOTE_CLASS + r"]+)" + _QUOTE_CLASS,
    ]
    for pattern in next_patterns:
        for m in re.finditer(pattern, html, re.I):
            href = m.group(1)
            abs_url = urljoin(current_url, href)
            if abs_url not in seen:
                seen.add(abs_url)
                urls.append(abs_url)
    
    # Pattern 2: Page number links (1, 2, 3, ...)
    page_patterns = [
        r"<a[^>]+href=" + _QUOTE_CLASS + r"([^" + _QUOTE_CLASS + r"]+)" + _QUOTE_CLASS + r"[^>]*>\s*(\d+)\s*</a>",
        r"<a[^>]+class=" + _QUOTE_CLASS + r"[^" + _QUOTE_CLASS + r"]*page[^" + _QUOTE_CLASS + r"]*" + _QUOTE_CLASS + r"[^>]*href=" + _QUOTE_CLASS + r"([^" + _QUOTE_CLASS + r"]+)" + _QUOTE_CLASS,
    ]
    for pattern in page_patterns:
        for m in re.finditer(pattern, html, re.I):
            href = m.group(1)
            abs_url = urljoin(current_url, href)
            if abs_url not in seen and abs_url != current_url:
                seen.add(abs_url)
                urls.append(abs_url)
    
    # Pattern 3: Load More / Show More (returns same page but with more content - handle via JS usually)
    # For static HTML, we can't easily handle "Load More" without JS
    # But we can detect if it's a simple link
    load_more_patterns = [
        r"<a[^>]+href=" + _QUOTE_CLASS + r"([^" + _QUOTE_CLASS + r"]+)" + _QUOTE_CLASS + r"[^>]*>\s*(?:load more|show more|view more)\s*</a>",
    ]
    for pattern in load_more_patterns:
        for m in re.finditer(pattern, html, re.I):
            href = m.group(1)
            abs_url = urljoin(current_url, href)
            if abs_url not in seen:
                seen.add(abs_url)
                urls.append(abs_url)
    
    # Filter out non-pagination URLs (like job links)
    filtered = []
    for u in urls:
        parsed = urlparse(u)
        # Skip if it looks like a job detail page
        if re.search(r"(job|requisition|position|vacanc|career)[-/]\d+", parsed.path, re.I):
            continue
        # Skip if it's the same page
        if u == current_url:
            continue
        filtered.append(u)
    
    return filtered[:MAX_PAGES_PER_COMPANY]

def _dedupe_job_postings(jobs: list[dict]) -> list[dict]:
    """Deduplicate parsed job postings by url|title, keeping the richest entry."""
    uniq: dict[str, dict] = {}
    for j in jobs:
        key = j["url"].split("#")[0] + "|" + j["title"].lower()
        cur = uniq.get(key)
        if cur is None:
            uniq[key] = j
            continue
        # Keep the entry with more filled-in fields (description/location/posted).
        cur_score = sum(bool(cur.get(k)) for k in ("description", "location", "posted"))
        new_score = sum(bool(j.get(k)) for k in ("description", "location", "posted"))
        if new_score > cur_score:
            uniq[key] = j
    return list(uniq.values())


def _ld_location(it: dict) -> str:
    locs = it.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    parts = []
    for loc in locs:
        addr = (loc or {}).get("address") or {} if isinstance(loc, dict) else {}
        if isinstance(addr, dict):
            country = addr.get("addressCountry")
            country = country.get("name") if isinstance(country, dict) else country
            parts.append(", ".join(str(x) for x in (addr.get("addressLocality"), addr.get("addressRegion"), country) if x))
    return "; ".join(p for p in parts if p)


def is_listing_link(title: str, url: str = "") -> bool:
    """True when an anchor looks like a category/search directory ('Data Analyst ( 42 )'
    or 'Data Analyst Jobs for Freshers') rather than a single job posting."""
    if LISTING_LINK_TITLE.search(title or ""):
        return True
    if url and LISTING_LINK_URL.search(urlparse(url).path or ""):
        return True
    return False


def job_links(html: str, base: str) -> list[dict]:
    """Analyst-type job links and schema.org JobPosting entries on a page."""
    out = _jsonld_postings(html, base)
    for href, text in anchors(html, base):
        if (6 <= len(text) <= 120 and ROLE_TITLE.search(text) and JOB_URL.search(href)
                and not CAREER_TEXT.match(text) and not OPENINGS_TEXT.search(text)
                and not is_listing_link(text, href) and not is_no_fetch(href)):
            out.append({"title": text, "url": href, "location": "", "posted": "", "description": ""})
    uniq: dict[str, dict] = {}
    for j in out:
        uniq.setdefault(j["url"].split("#")[0] + "|" + j["title"].lower(), j)
    return list(uniq.values())


def allowed(client: httpx.Client, url: str, cache=None) -> bool:
    """robots.txt check, cached per host (and for a week on disk when a run
    cache is given). An unreadable robots.txt allows."""
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    rp = _robots.get(base)
    if rp is None:
        rp = RobotFileParser()
        hit = cache.get("robots", base) if cache is not None else None
        if hit is not None:
            rp.parse((hit.get("text") or "").splitlines())
        else:
            text = ""
            try:
                r = client.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=8.0)
                text = r.text[:200000] if r.status_code == 200 else ""
            except Exception:  # noqa: BLE001
                text = None
            rp.parse((text or "").splitlines())
            if cache is not None and text is not None:
                cache.put("robots", base, {"text": text})
        _robots[base] = rp
    return rp.can_fetch(UA, url)


def fetch_page(client: httpx.Client, url: str, raise_network: bool = False, headers: dict | None = None) -> httpx.Response | None:
    """The page when it answers 200 (or 304 when conditional headers were sent).
    With raise_network, a dropped connection raises so the run can wait for it."""
    if not url or is_no_fetch(url):
        return None
    try:
        r = client.get(url, headers={**PAGE_H, **(headers or {})})
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.NetworkError):
        if raise_network:
            raise
        return None
    except (httpx.HTTPError, BlockedHostError, ValueError):
        return None
    if is_no_fetch(str(r.url)) or r.status_code not in (200, 304):
        return None
    return r


def load_portals(path: Path | None) -> list[dict]:
    if not path or not Path(path).exists():
        return []
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


class CareersPagesCollector(Collector):
    name = "careers_pages"

    def __init__(self, settings):
        super().__init__(settings)
        # Set by the Engine to the run's shared LLM client (None in tests).
        self.llm = None
        self._llm_extract_calls = 0

    @property
    def rows(self) -> list[dict]:
        # The daily company list plus the careers links you added yourself
        # (data/employers/my_careers_links.xlsx).
        from core.portals import merged_portal_rows

        rows = merged_portal_rows(self.settings)
        return [r for r in rows if r.get("How the agent reads it") == "careers page" and r.get("Careers portal")]

    def not_configured(self) -> str:
        path = getattr(self.settings, "company_portals_file", None)
        if not path or not Path(path).exists():
            return f"no company portal list at {path}; build it with tools/build_company_portals.py"
        return ""

    def targets(self) -> list[str]:
        return [f"{r['Company']}={r['Careers portal']}" for r in self.rows]

    def probe_one(self, client: httpx.Client, target: str) -> tuple[int, str]:
        company, _, url = target.partition("=")
        jobs, note = self.fetch_company(client, company, url)
        return len(jobs), note or "ok"

    def fetch_company(self, client: httpx.Client, company: str, url: str) -> tuple[list[Job], str]:
        cache = self.runtime.cache if self.runtime is not None else None
        live = self.runtime is not None
        
        # Find the row for this company to get priority rank and ATS info
        row = self._get_company_row(company)
        priority_rank = self._parse_priority_rank(row.get("Priority rank", ""))
        other_ats = self._parse_other_ats(row.get("Other job system seen", ""))
        
        # Determine detail budget based on priority
        detail_budget = PRIORITY_DETAILS_PER_COMPANY if priority_rank and priority_rank <= 50 else DEFAULT_DETAILS_PER_COMPANY
        
        # Check if this is a known JS-heavy ATS that needs Playwright
        needs_js = self._needs_playwright(url, other_ats, row.get("How the agent reads it", ""))
        
        if needs_js and PLAYWRIGHT_AVAILABLE and live:
            # Use Playwright for JS-rendered career pages
            try:
                _log.info(f"{company}: using Playwright for JS-rendered ATS ({', '.join(other_ats)})")
                js_jobs = fetch_js_careers_page(
                    url, company,
                    max_pages=MAX_PAGES_PER_COMPANY,
                    max_jobs=MAX_JOBS_PER_COMPANY,
                    detail_limit=detail_budget,
                )
                if js_jobs:
                    # Filter for target roles
                    relevant = [j for j in js_jobs if TARGET.search(j.get("title", ""))]
                    if relevant:
                        fp = fingerprint([f"{j['url']}|{j['title']}" for j in relevant])
                        self._remember(cache, url, None, fp, relevant, "", [])
                        return self._jobs(company, url, relevant), f"playwright: {len(relevant)} jobs"
            except Exception as e:
                _log.warning(f"{company}: Playwright fetch failed, falling back to static: {e}")
                # Fall through to static fetch
        
        # Static HTML fetch (original logic)
        if not allowed(client, url, cache):
            return [], "robots.txt asks not to read this page"
        prev = cache.get("pages", url) if cache is not None else None
        cond = {}
        if prev and prev.get("etag"):
            cond["If-None-Match"] = prev["etag"]
        if prev and prev.get("modified"):
            cond["If-Modified-Since"] = prev["modified"]
        page = fetch_page(client, url, raise_network=live, headers=cond)
        if page is None:
            return [], "careers page did not load"
        openings: list[dict] = []
        if page.status_code == 304 and prev:
            # The landing page itself is unchanged: reuse its cached postings,
            # but still revalidate the openings link below (a separate page with
            # its own cache key) - a 304 for /careers must not skip /openings.
            # The openings URL was cached when the landing page was last read,
            # since a 304 response carries no body to parse it from.
            landing = prev.get("jobs") or []
            openings_url = prev.get("openings_url") or ""
        else:
            landing = job_links(page.text, str(page.url))
            openings_url = _openings_url(page.text, str(page.url))
        if openings_url and urlparse(openings_url).netloc and allowed(client, openings_url, cache):
            oprev = cache.get("pages", openings_url) if cache is not None else None
            ocond = {}
            if oprev and oprev.get("etag"):
                ocond["If-None-Match"] = oprev["etag"]
            if oprev and oprev.get("modified"):
                ocond["If-Modified-Since"] = oprev["modified"]
            opage = fetch_page(client, openings_url, raise_network=live, headers=ocond)
            if opage is not None and opage.status_code == 200:
                openings = job_links(opage.text, str(opage.url))
                ofp = fingerprint([f"{j['url']}|{j['title']}" for j in openings])
                if cache is not None:
                    cache.put("pages", openings_url, {"fp": ofp,
                                                     "etag": opage.headers.get("etag", ""),
                                                     "modified": opage.headers.get("last-modified", ""),
                                                     "jobs": openings})
            elif opage is not None and opage.status_code == 304 and oprev:
                openings = oprev.get("jobs") or []

        combined = _dedupe_job_postings(landing + openings)
        relevant = [j for j in combined if TARGET.search(j["title"])]

        # The static and JSON-LD readers miss pages that render links with an
        # unusual template. As a bounded fallback, ask the fast model to pick
        # posting anchors from the page, then keep only URLs that really exist
        # in the HTML. An invented link can never enter the record.
        if not relevant and live:
            relevant = self._llm_extract(page.text, company, str(page.url), cache)
            if relevant:
                _log.info("%s: LLM found %s posting link(s) in the page anchors",
                          company, len(relevant))

        fp = fingerprint([f"{j['url']}|{j['title']}" for j in relevant])

        # Same set of posting URLs and titles as last time: keep cached detail
        # fields, but never let a cached value overwrite a fresh one.
        if prev and prev.get("fp") == fp:
            cached = {cj["url"]: cj for cj in (prev.get("jobs") or [])}
            for j in relevant:
                cj = cached.get(j["url"])
                if cj:
                    j["description"] = j["description"] or cj.get("description", "")
                    j["location"] = j["location"] or cj.get("location", "")
                    j["posted"] = j["posted"] or cj.get("posted", "")
        details = 0
        for j in relevant:
            if j["description"]:
                continue
            hit = cache.get("details", j["url"]) if cache is not None else None
            if hit is not None:
                j["description"] = j["description"] or hit.get("desc", "")
                j["location"] = j["location"] or hit.get("loc", "")
                j["posted"] = j["posted"] or hit.get("posted", "")
                continue
            if details < detail_budget and allowed(client, j["url"], cache):
                det = fetch_page(client, j["url"], raise_network=live)
                details += 1
                if det is not None and det.status_code == 200:
                    ld = _jsonld_postings(det.text, str(det.url))
                    if ld:
                        j["description"] = ld[0]["description"] or j["description"]
                        j["location"] = ld[0]["location"] or j["location"]
                        j["posted"] = j["posted"] or ld[0]["posted"]
                    if not j["description"]:
                        j["description"] = strip_html(det.text)[:4000]
                    if cache is not None:
                        cache.put("details", j["url"], {"desc": j["description"][:6000], "loc": j["location"],
                                                        "posted": j["posted"]})
        self._remember(cache, url, page, fp, relevant, openings_url, landing)
        return self._jobs(company, url, relevant), ""

    def _get_company_row(self, company: str) -> dict:
        """Find the portal row for a company."""
        for r in self.rows:
            if r.get("Company", "").lower() == company.lower():
                return r
        return {}

    def _parse_priority_rank(self, rank_str: str) -> int | None:
        """Parse priority rank from string."""
        if not rank_str:
            return None
        try:
            return int(rank_str.strip())
        except ValueError:
            return None

    def _parse_other_ats(self, ats_str: str) -> list[str]:
        """Parse comma-separated ATS list."""
        if not ats_str:
            return []
        return [ats.strip().lower() for ats in ats_str.split(",") if ats.strip()]

    def _llm_extract(self, html: str, company: str, base: str, cache) -> list[dict]:
        """Bounded LLM fallback: pick posting anchors, verify each URL exists."""
        llm = getattr(self, "llm", None)
        if llm is None or not llm.available():
            return []
        budget = int(getattr(self.settings, "careers_llm_extract_max", 10) or 0)
        if budget <= 0 or self._llm_extract_calls >= budget:
            return []

        page_fp = fingerprint([html[:30000]])
        if cache is not None:
            cached = cache.get("llm_extract", base)
            if cached and cached.get("fp") == page_fp:
                return self._verified_llm_jobs(cached.get("jobs") or [], anchors(html, base))

        anchor_rows = anchors(html, base)[:250]
        if not anchor_rows:
            return []
        roles = ", ".join((self.settings.profile.target_roles or [])[:12]) or "analyst roles"
        listing = "\n".join(f"- {title[:100]} -> {url}" for url, title in anchor_rows)
        prompt = LLM_EXTRACT_PROMPT.format(
            company=company,
            url=base,
            anchors=listing[:16000],
            roles=roles,
            max_jobs=20,
        )
        self._llm_extract_calls += 1
        data = llm.generate_json(
            prompt,
            system=LLM_EXTRACT_SYSTEM,
            task="fast",
            prompt_version="careers_extract.v1",
        )
        items = data.get("jobs") if isinstance(data, dict) else None
        jobs = self._verified_llm_jobs(items or [], anchor_rows)
        if cache is not None and jobs:
            cache.put("llm_extract", base, {"fp": page_fp, "jobs": jobs})
        return jobs

    @staticmethod
    def _verified_llm_jobs(items: list, anchor_rows: list[tuple[str, str]]) -> list[dict]:
        """Keep only jobs whose URL is an actual anchor on the page."""
        allowed = {url: title for url, title in anchor_rows}
        out: list[dict] = []
        seen: set[str] = set()
        for item in items[:40]:
            if not isinstance(item, dict):
                continue
            raw_url = str(item.get("url") or "").strip()
            if not raw_url:
                continue
            url = raw_url.split("#", 1)[0]
            if url not in allowed or url in seen:
                continue
            title = " ".join(str(item.get("title") or allowed[url] or "").split())[:200]
            if not title or not TARGET.search(title):
                continue
            seen.add(url)
            out.append({
                "title": title,
                "url": url,
                "location": " ".join(str(item.get("location") or "").split())[:120],
                "description": "",
                "posted": "",
            })
        return out[:20]

    def _needs_playwright(self, url: str, other_ats: list[str], read_mode: str) -> bool:
        """Determine if this page needs Playwright for JS rendering."""
        # Check if any known JS ATS is detected
        for ats in other_ats:
            if ats in JS_ATS_KEYS:
                return True
        # Check URL patterns
        url_lower = url.lower()
        js_patterns = [
            "myworkdayjobs.com", "taleo.net", "successfactors.com", 
            "icims.com", "darwinbox", "phenom", "keka.com", 
            "zohorecruit", "workable.com", "eightfold", "bamboohr",
            "freshteam", "jobvite", "breezy", "teamtailor"
        ]
        for pattern in js_patterns:
            if pattern in url_lower:
                return True
        # If read_mode indicates JS
        if "javascript" in read_mode.lower():
            return True
        return False

    @staticmethod
    def _remember(cache, url: str, page, fp: str, relevant: list[dict],
                  openings_url: str = "", landing_jobs: list[dict] | None = None) -> None:
        if cache is None:
            return
        # "jobs" holds the landing-page postings only. Openings-page postings are
        # cached separately under their own URL so a 304 for /careers never
        # re-states a stale /openings list as today's postings.
        # When page is None (e.g., Playwright success path), store empty headers.
        etag = page.headers.get("etag", "") if page is not None else ""
        modified = page.headers.get("last-modified", "") if page is not None else ""
        cache.put("pages", url, {"fp": fp, "etag": etag,
                                 "modified": modified,
                                 "openings_url": openings_url,
                                 "jobs": [{k: (v[:6000] if isinstance(v, str) else v) for k, v in j.items()}
                                          for j in (landing_jobs or [])]})  # noqa: E501

    def _jobs(self, company: str, url: str, relevant: list[dict]) -> list[Job]:
        jobs: list[Job] = []
        for j in relevant:
            desc, loc = j.get("description", ""), j.get("location", "")
            jobs.append(Job(
                company=company,
                role=j["title"],
                source=self.name,
                job_url=j["url"],
                description=clip(f"{j['title']}. {loc}. {desc}".strip()),
                location=loc,
                remote=looks_remote(loc, j["title"]),
                posted_at=j.get("posted", ""),
                posted_verified=False,
                original_source=f"{company} careers page ({urlparse(url).netloc})",
            ))
        return jobs

    def fetch(self, client: httpx.Client) -> list[Job]:
        rows = self.rows
        targets = [f"{r['Company']}={r['Careers portal']}" for r in rows]

        def one(target: str):
            company, _, url = target.partition("=")
            return self.fetch_company(client, company, url)

        # Keep HTTP work parallel, but Playwright itself is bounded inside
        # fetch_js_careers_page so Chromium processes cannot exhaust the host.
        jobs, warnings = self.each_target(targets, one, workers=8, label=lambda t: t.partition("=")[0])
        if self.runtime is not None:
            self.runtime.save()  # keep the page cache even if a later stage fails
        # Too many to list one by one in the report; keep a count.
        self.last_warnings = [f"{len(warnings)} of {len(rows)} careers pages could not be read today "
                              f"(details: .\\jobhunt.bat health)"] if warnings else []
        # A careers page that shows nothing today does not prove a job closed.
        self.last_complete = False
        return jobs
