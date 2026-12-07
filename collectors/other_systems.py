"""Other employer job systems, read directly through their public job lists.

Each entry in OTHER_FEEDS (and every company the daily list or your own links
map to one of these systems) is "Company=kind:target":

  oracle          Oracle Recruiting Cloud: public REST search per career site
                  oracle:https://{host}.oraclecloud.com/hcmUI/CandidateExperience/en/sites/{site}
  successfactors  SAP SuccessFactors career sites (newer job-search service,
                  or the classic /search/ page)        successfactors:https://careers.example.com
  phenom          Phenom career sites, searched with an India filter
                                                        phenom:https://careers.example.com/global/en
  icims           iCIMS job search page                 icims:https://careers-x.icims.com
  zoho            Zoho Recruit careers page             zoho:https://x.zohorecruit.in/jobs/Careers
  keka            Keka careers page                     keka:https://x.keka.com/careers/
  workable        Workable job board                    workable:slug
  bamboohr        BambooHR careers list                 bamboohr:subdomain
  breezy          Breezy HR job list                    breezy:subdomain
  jobvite         Jobvite job list                      jobvite:slug
  teamtailor      Teamtailor job feed (RSS)             teamtailor:subdomain or https://careers.example.com
  freshteam       Freshteam job widget                  freshteam:subdomain

All of these are the employer's own job system, so a posting listed here today
is reported as open (see enrichment/verify.py). Systems that are searched by
keyword (Oracle, SuccessFactors, Phenom, iCIMS) use the Workday search terms;
the rest list every opening and the normal filters keep the relevant ones.
Eightfold and Darwinbox were tested and refuse automated readers, so they are
not here. LinkedIn and Naukri are never opened.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from html import unescape
from urllib.parse import quote, urljoin, urlparse

import httpx

from collectors.base import Collector, clip, looks_remote, request, strip_html
from collectors.workday import split_named
from core.models import Job

UA = "Mozilla/5.0 (compatible; jobhunt personal job search; reads public job lists once a day)"
JSON_H = {"Accept": "application/json", "User-Agent": UA}
HTML_H = {"Accept": "text/html,application/xhtml+xml", "User-Agent": UA}
LABEL = {
    "oracle": "Oracle Recruiting", "successfactors": "SuccessFactors", "phenom": "Phenom", "icims": "iCIMS",
    "zoho": "Zoho Recruit", "keka": "Keka", "workable": "Workable", "bamboohr": "BambooHR", "breezy": "Breezy HR",
    "jobvite": "Jobvite", "teamtailor": "Teamtailor", "freshteam": "Freshteam",
}
INDIA = re.compile(r"(?i)\b(india|ind|bengaluru|bangalore|mumbai|pune|hyderabad|gurugram|gurgaon|noida|chennai|"
                   r"kolkata|ahmedabad|delhi|jaipur|kochi|coimbatore|chandigarh|indore|vadodara|nagpur|"
                   r"thiruvananthapuram|mohali|bhubaneswar|lucknow|vizag|visakhapatnam|mysore|mysuru)\b")
# Remote jobs abroad are kept too (the user's rule since 2026-10-24); the
# eligibility check later drops those limited to one country's residents.
REMOTE = re.compile(r"(?i)\b(remote|work from home|anywhere)\b")


def _india_or_remote(location: str) -> bool:
    return not location or bool(INDIA.search(location)) or bool(REMOTE.search(location))


DETAILS_PER_BOARD = 12
MAX_PAGES = 3
# Listings shorter than this carry little more than the title, so the
# experience asked cannot be read from them.
THIN_CHARS = 400
DETAIL_FILL_MAX = 300
# Where the job text starts on pages that publish no schema.org JobPosting.
_FOOTER = re.compile(r"(?i)\b(similar jobs|cookie settings|cookie policy|we use cookies|this website uses cookies|"
                     r"privacy policy|share this job|apply now similar)\b")
_TEXT_MARKERS = ('itemprop="description"', 'class="jobdescription"', "jv-job-detail-description",
                 'class="job-description"', 'id="job-description"', 'class="job-details"')


def parse_entry(entry: str) -> tuple[str, str, str]:
    """'Company=kind:target' -> (company, kind, target)."""
    name, feed = split_named(entry)
    if not name:
        name, sep, rest = entry.partition("=")
        feed = rest if sep and ":" not in name else entry
        name = name if sep and ":" not in name else ""
    kind, _, target = feed.partition(":")
    return name.strip(), kind.strip().lower(), target.strip()


def _date(value: str) -> str:
    """ISO date from the shapes these systems use; "" when unreadable."""
    v = (value or "").strip()
    if not v:
        return ""
    m = re.match(r"(\d{4}-\d{2}-\d{2})", v)
    if m:
        return m.group(1)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})$", v)  # SuccessFactors: M/D/YY
    if m:
        mo, d, y = (int(x) for x in m.groups())
        y = y + 2000 if y < 100 else y
        try:
            return datetime(y, mo, d).date().isoformat()
        except ValueError:
            return ""
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            return datetime.strptime(v, fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:80]


# -- full text for short listings ------------------------------------------------------

def needs_detail(job: Job) -> bool:
    return job.source == "other_systems" and len(job.description or "") < THIN_CHARS


def oracle_url_parts(url: str) -> tuple[str, str, str] | None:
    """Return (host, site, requisition_id) for an Oracle Recruiting Cloud job URL."""
    m = re.match(r"https?://([\w.-]+)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)/job/(\d+)", url or "", re.I)
    return m.groups() if m else None


def oracle_detail_info(client: httpx.Client, url: str) -> dict | None:
    """Fetch Oracle Recruiting Cloud requisition detail dict.

    Returns None if `url` is not an Oracle posting URL, `{}` if Oracle returned
    an empty `items` list (posting gone/closed), or the detail dict if active.
    Raises httpx.HTTPStatusError on HTTP errors (404, 5xx, etc.).
    """
    parts = oracle_url_parts(url)
    if not parts:
        return None
    host, site, jid = parts
    u = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all"
         f"&onlyData=true&finder=ById;Id=%22{jid}%22,siteNumber={site}")
    resp = client.get(u, headers=JSON_H, timeout=20.0)
    resp.raise_for_status()
    items = (resp.json() or {}).get("items") or []
    return items[0] if items and isinstance(items[0], dict) else {}


def _oracle_detail(client: httpx.Client, host: str, site: str, jid: str) -> str:
    d = oracle_detail_info(client, f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{jid}") or {}
    return strip_html(" ".join(str(d.get(k) or "") for k in (
        "ExternalDescriptionStr", "ExternalQualificationsStr", "ExternalResponsibilitiesStr")))


def extract_html_job_text(html: str, url: str) -> str:
    """Extract job description text from HTML using JSON-LD JobPosting,
    Zoho embedded data, or common ATS description containers."""
    from collectors.careers import _jsonld_postings

    best = max((p.get("description") or "" for p in _jsonld_postings(html, url)), key=len, default="")
    if len(best) >= THIN_CHARS:
        return best
    if "zohorecruit" in url:
        for m in re.finditer(r'<input type="hidden"[^>]*value="(\[\{.*?\}\])"', html, re.S):
            try:
                rows = json.loads(unescape(m.group(1)))
            except ValueError:
                continue
            for r in rows if isinstance(rows, list) else []:
                if isinstance(r, dict) and str(r.get("id") or "") in url and r.get("Job_Description"):
                    return strip_html(r["Job_Description"])
        # Job pages carry the opening as escaped script data (\x22 for quotes).
        m = re.search(r"\\x22Job_Description\\x22:\\x22(.*?)\\x22,\\x22", html, re.S)
        if m:
            raw = re.sub(r"\\+x([0-9a-fA-F]{2})", lambda x: chr(int(x.group(1), 16)), m.group(1))
            raw = re.sub(r"\\+n", " ", raw)
            raw = re.sub(r"\\+([/\-.\"'])", r"\1", raw)
            return strip_html(unescape(raw))
    for marker in _TEXT_MARKERS:
        i = html.find(marker)
        if i >= 0:
            return " ".join(strip_html(html[i:i + 40000].split(">", 1)[-1]).split())[:6000]
    return best


def _page_text(client: httpx.Client, url: str, cache=None) -> str:
    """Job text from the job's own page: its schema.org JobPosting, else the
    block the job system marks as the description. robots.txt is honoured."""
    from collectors.careers import allowed

    if not allowed(client, url, cache):
        return ""
    resp = client.get(url, headers=HTML_H)
    if resp.status_code != 200:
        return ""
    return extract_html_job_text(resp.text, url)


def detail_text(client: httpx.Client, url: str, cache=None) -> str:
    """Full job text for a listing from one of the systems above, from the
    system's detail API where it has one, else the job page."""
    m = re.match(r"https://([\w.-]+)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)/job/(\d+)", url)
    key = f"oracle:{m.group(1)}:{m.group(2)}:{m.group(3)}" if m else url
    if cache is not None:
        hit = cache.get("details", key)
        if hit is not None and len(hit.get("desc") or "") >= THIN_CHARS:
            return hit["desc"]
    if m:
        text = _oracle_detail(client, *m.groups())
    elif w := re.match(r"https://apply\.workable\.com/([\w-]+)/j/(\w+)", url):
        resp = client.get(f"https://apply.workable.com/api/v2/accounts/{w.group(1)}/jobs/{w.group(2)}", headers=JSON_H)
        d = resp.json() if resp.status_code == 200 else {}
        text = strip_html(" ".join(str(d.get(k) or "") for k in ("description", "requirements", "benefits")))
    elif b := re.match(r"https://([\w-]+)\.bamboohr\.com/careers/(\d+)", url):
        resp = client.get(f"https://{b.group(1)}.bamboohr.com/careers/{b.group(2)}/detail", headers=JSON_H)
        d = ((resp.json() or {}).get("result") or {}).get("jobOpening") or {} if resp.status_code == 200 else {}
        text = strip_html(str(d.get("description") or ""))
    else:
        text = _page_text(client, url, cache)
    text = " ".join(strip_html(unescape(text or "")).split())
    # Drop the site footer (cookie notices, similar jobs) that follows the job text.
    cut = _FOOTER.search(text, 300)
    if cut:
        text = text[:cut.start()].rstrip()
    if cache is not None and text:
        cache.put("details", key, {"desc": text[:6000]})
    return text


def fill_thin_descriptions(jobs: list[Job], client: httpx.Client, cache=None,
                           limit: int = DETAIL_FILL_MAX, workers: int = 6) -> list[Job]:
    """Replace short listings' text with the full job text. Returns the jobs
    that changed, so the caller can score them again."""
    from concurrent.futures import ThreadPoolExecutor

    todo = [j for j in jobs if needs_detail(j)][:limit]

    def one(job: Job) -> bool:
        try:
            text = detail_text(client, unescape(job.job_url), cache)
        except Exception:  # noqa: BLE001 - a missing description only leaves the job as it was
            return False
        if len(text) <= len(job.description or "") + 50:
            return False
        job.description = clip(f"{job.role}. {job.location}. {text}")
        job.touch()
        return True

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        changed = list(pool.map(one, todo))
    return [j for j, ok in zip(todo, changed) if ok]


class OtherSystemsCollector(Collector):
    name = "other_systems"

    @property
    def feeds(self) -> list[str]:
        return list(getattr(self.settings, "other_feeds", []) or [])

    @property
    def terms(self) -> list[str]:
        return getattr(self.settings, "workday_terms", None) or ["analyst", "analytics", "consultant", "business intelligence"]

    def targets(self) -> list[str]:
        return self.feeds

    def not_configured(self) -> str:
        return "" if self.feeds else ""

    def probe_one(self, client: httpx.Client, target: str) -> tuple[int, str]:
        jobs = self.fetch_entry(client, target)
        return len(jobs), "ok" if jobs else "reachable but no openings listed"

    def fetch(self, client: httpx.Client) -> list[Job]:
        jobs, errors = self.each_target(self.feeds, lambda e: self.fetch_entry(client, e), workers=6,
                                        label=lambda e: parse_entry(e)[0] or e[:50])
        self.last_warnings = errors
        # Keyword searches are capped, so a missing posting does not prove it closed.
        self.last_complete = False
        if errors and not jobs and self.feeds:
            raise RuntimeError("all other job systems failed: " + ", ".join(errors[:5]))
        uniq: dict[str, Job] = {}
        for j in jobs:
            uniq.setdefault(j.job_id, j)
        return list(uniq.values())

    # -- one board ---------------------------------------------------------------------

    def fetch_entry(self, client: httpx.Client, entry: str) -> list[Job]:
        company, kind, target = parse_entry(entry)
        fn = getattr(self, f"_{kind}", None)
        if fn is None or not target:
            raise ValueError(f"unknown job system '{kind}'")
        raw = fn(client, target)
        company = company or urlparse(target if "//" in target else "https://" + target).netloc or target
        out = []
        for r in raw:
            title = unescape(" ".join((r.get("title") or "").split()))
            if not title or not r.get("url"):
                continue
            loc = unescape(" ".join((r.get("location") or "").split()))
            desc = strip_html(unescape(r.get("description") or ""))
            out.append(Job(
                company=company,
                role=title,
                source=self.name,
                job_url=r["url"],
                description=clip(f"{title}. {loc}. {desc}".strip()),
                location=loc,
                remote=bool(r.get("remote")) or looks_remote(loc, title),
                posted_at=r.get("posted", ""),
                posted_verified=bool(r.get("posted")),
                req_id=str(r.get("req") or ""),
                original_source=f"{company} job system ({LABEL.get(kind, kind)})",
            ))
        return out

    def _cached_detail(self, key: str, fetch) -> str:
        cache = self.runtime.cache if self.runtime is not None else None
        if cache is not None:
            hit = cache.get("details", key)
            if hit is not None:
                return hit.get("desc", "")
        try:
            text = fetch() or ""
        except Exception:  # noqa: BLE001 - a missing description only lowers the score
            text = ""
        if cache is not None and text:
            cache.put("details", key, {"desc": text[:6000]})
        return text

    # -- Oracle Recruiting Cloud ---------------------------------------------------------

    def _oracle(self, client: httpx.Client, target: str) -> list[dict]:
        m = re.match(r"https://([\w.-]+)/hcmUI/CandidateExperience/[\w-]+/sites/([\w-]+)", target)
        if not m:
            raise ValueError("not an Oracle career-site link")
        host, site = m.groups()
        api = f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
        seen: dict[str, dict] = {}
        for term in self.terms:
            for page in range(MAX_PAGES):
                finder = (f"findReqs;siteNumber={site},limit=25,offset={page * 25},"
                          f"keyword=%22{quote(term)}%22,sortBy=POSTING_DATES_DESC")
                resp = request(client, "GET", f"{api}?onlyData=true&expand=requisitionList.secondaryLocations&finder={finder}",
                               headers=JSON_H)
                items = (resp.json() or {}).get("items") or []
                reqs = (items[0].get("requisitionList") if items else None) or []
                for r in reqs:
                    locs = [r.get("PrimaryLocation") or ""] + [s.get("Name") or "" for s in r.get("secondaryLocations") or []]
                    india = r.get("PrimaryLocationCountry") == "IN" or any(INDIA.search(x) for x in locs)
                    if india or "remote" in (r.get("WorkplaceType") or "").lower() or any(REMOTE.search(x) for x in locs):
                        seen.setdefault(str(r.get("Id")), r)
                if len(reqs) < 25:
                    break
        out = []
        for n, (jid, r) in enumerate(seen.items()):
            desc = " ".join(x for x in (r.get("ShortDescriptionStr"), r.get("ExternalQualificationsStr"),
                                        r.get("ExternalResponsibilitiesStr")) if x)
            if n < DETAILS_PER_BOARD:
                def detail(jid=jid):
                    u = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?expand=all"
                         f"&onlyData=true&finder=ById;Id=%22{jid}%22,siteNumber={site}")
                    it = (client.get(u, headers=JSON_H).json() or {}).get("items") or [{}]
                    d = it[0]
                    return strip_html(" ".join(str(d.get(k) or "") for k in (
                        "ExternalDescriptionStr", "ExternalQualificationsStr", "ExternalResponsibilitiesStr")))
                desc = self._cached_detail(f"oracle:{host}:{site}:{jid}", detail) or desc
            locs = [r.get("PrimaryLocation") or ""] + [s.get("Name") or "" for s in r.get("secondaryLocations") or []]
            out.append({"title": r.get("Title"), "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{jid}",
                        "location": "; ".join(x for x in locs if x), "posted": _date(r.get("PostedDate") or ""),
                        "description": desc, "req": jid, "remote": "remote" in (r.get("WorkplaceType") or "").lower()})
        return out

    # -- SAP SuccessFactors career sites -------------------------------------------------

    def _successfactors(self, client: httpx.Client, target: str) -> list[dict]:
        base = target.rstrip("/")
        out = self._sf_service(client, base)
        if out is None:
            out = self._sf_classic(client, base)
        return out

    def _sf_service(self, client: httpx.Client, base: str) -> list[dict] | None:
        """Newer career sites answer a JSON job search; None when this site does not."""
        seen: dict[str, dict] = {}
        for term in self.terms:
            for location in ("India", ""):
                got = 0
                for page in range(MAX_PAGES):
                    body = {"locale": "en_US", "pageNumber": page, "sortBy": "", "keywords": term, "location": location,
                            "facetFilters": {}, "brand": "", "skills": [], "categoryId": 0, "alertId": "", "rcmCandidateId": ""}
                    try:
                        resp = client.post(f"{base}/services/recruiting/v1/jobs", json=body,
                                           headers={**JSON_H, "Content-Type": "application/json"})
                    except httpx.HTTPError:
                        if not seen and term == self.terms[0]:
                            raise
                        break
                    if resp.status_code != 200 or "json" not in resp.headers.get("content-type", ""):
                        return None if not seen and term == self.terms[0] else list(seen.values())
                    data = resp.json() or {}
                    rows = data.get("jobSearchResult") or []
                    for x in rows:
                        r = x.get("response") or {}
                        locs = r.get("jobLocationShort") or []
                        country = r.get("jobLocationCountry") or []
                        loc = "; ".join(re.sub(r"<[^>]+>", "", s).strip(" ,") for s in locs)
                        if not (any("india" in c.lower() for c in country) or INDIA.search(loc) or REMOTE.search(loc)):
                            continue
                        jid = str(r.get("id") or "")
                        url_title = r.get("unifiedUrlTitle") or r.get("urlTitle") or _slug(r.get("unifiedStandardTitle", ""))
                        seen.setdefault(jid, {"title": r.get("unifiedStandardTitle") or r.get("urlTitle"),
                                              "url": f"{base}/job/{url_title}/{jid}-en_US",
                                              "location": loc, "posted": _date(r.get("unifiedStandardStart") or ""),
                                              "req": jid})
                    got += len(rows)
                    if len(rows) < 10:
                        break
                if got:
                    break  # the India-filtered search worked; no need for the unfiltered one
        return list(seen.values())

    def _sf_classic(self, client: httpx.Client, base: str) -> list[dict]:
        seen: dict[str, dict] = {}
        for term in self.terms:
            resp = client.get(f"{base}/search/", params={"q": term, "locationsearch": "India"}, headers=HTML_H)
            if resp.status_code != 200:
                resp.raise_for_status()
            text = resp.text
            # The location follows each title link in the same result row.
            for m in re.finditer(r'<a[^>]+href="(/[^"]*job/[^"]+/\d{5,}/?)"[^>]*>(.*?)</a>', text, re.S):
                url = urljoin(base + "/", unescape(m.group(1)))
                lm = re.search(r'class="jobLocation"[^>]*>\s*([^<]*?\S)\s*<', text[m.end(): m.end() + 3000])
                loc = lm.group(1) if lm else ""
                row = seen.setdefault(url, {"title": re.sub(r"<[^>]+>", " ", m.group(2)), "url": url, "location": loc})
                row["location"] = row["location"] or loc
        return [r for r in seen.values() if _india_or_remote(r["location"])]

    # -- Phenom ------------------------------------------------------------------------------

    def _phenom(self, client: httpx.Client, target: str) -> list[dict]:
        p = urlparse(target)
        root = f"{p.scheme}://{p.netloc}"
        parts = [s for s in p.path.split("/") if s]
        country, lang = (parts + ["global", "en"])[:2] if len(parts) >= 2 else ("global", "en")
        base = f"{root}/{country}/{lang}"
        page = client.get(f"{base}/search-results", params={"keywords": self.terms[0]}, headers=HTML_H)
        page.raise_for_status()
        m = re.search(r'"refNum":"(\w+)"', page.text)
        ref = m.group(1) if m else ""
        seen: dict[str, dict] = {}
        for term in self.terms:
            body = {"lang": f"{lang}_{country}", "deviceType": "desktop", "country": country, "pageName": "search-results",
                    "ddoKey": "refineSearch", "sortBy": "", "subsearch": "", "from": 0, "jobs": True, "counts": True,
                    "all_fields": ["country"], "size": 50, "clearAll": False, "jdsource": "facets",
                    "isSliderEnable": False, "keywords": term, "global": True,
                    "selected_fields": {"country": ["India"]}, "locationData": {}, "refNum": ref}
            resp = client.post(f"{root}/widgets", json=body, headers={**JSON_H, "Content-Type": "application/json"})
            if resp.status_code != 200:
                resp.raise_for_status()
            data = ((resp.json() or {}).get("refineSearch") or {}).get("data") or {}
            for j in data.get("jobs") or []:
                jid = str(j.get("jobId") or j.get("reqId") or "")
                if not jid:
                    continue
                loc = "; ".join(j.get("multi_location") or []) or j.get("cityStateCountry") or j.get("country") or ""
                seen.setdefault(jid, {"title": j.get("title"), "url": f"{base}/job/{jid}/{_slug(j.get('title', ''))}",
                                      "location": loc, "posted": _date(j.get("postedDate") or ""),
                                      "description": j.get("descriptionTeaser") or "", "req": j.get("reqId") or jid,
                                      "remote": "remote" in str(j.get("remote") or "").lower()})
        return list(seen.values())

    # -- iCIMS -------------------------------------------------------------------------------

    def _icims(self, client: httpx.Client, target: str) -> list[dict]:
        base = target.rstrip("/")
        seen: dict[str, dict] = {}
        for term in self.terms:
            resp = client.get(f"{base}/jobs/search", params={"ss": 1, "searchKeyword": term, "in_iframe": 1}, headers=HTML_H)
            if resp.status_code != 200:
                resp.raise_for_status()
            # One card per job: the location sits above the title link.
            for card in resp.text.split('class="iCIMS_JobCardItem"')[1:]:
                m = re.search(r'<a href="(https://[\w.-]+\.icims\.com/jobs/(\d+)/[^"?]+/job)[^"]*"[^>]*title="([^"]*)"', card)
                if not m:
                    continue
                url, jid, title = m.group(1), m.group(2), unescape(m.group(3))
                title = re.sub(r"^\s*\d+\s*-\s*", "", title)
                lm = re.search(r'field-label">\s*(?:Job )?Locations?\s*</span>\s*<span[^>]*>\s*([^<]+)', card)
                loc = lm.group(1).strip() if lm else ""
                # "IN-HR-Gurgaon" -> "Gurgaon, HR, India"
                parts = loc.split("-")
                if len(parts) >= 3 and len(parts[0]) == 2:
                    loc = ", ".join(x for x in ["-".join(parts[2:]), parts[1], "India" if parts[0] == "IN" else parts[0]] if x)
                seen.setdefault(jid, {"title": title, "url": url, "location": loc, "req": jid})
        return [r for r in seen.values() if _india_or_remote(r["location"])]

    # -- Zoho Recruit --------------------------------------------------------------------------

    def _zoho(self, client: httpx.Client, target: str) -> list[dict]:
        resp = client.get(target, headers=HTML_H)
        resp.raise_for_status()
        rows: list = []
        for m in re.finditer(r'<input type="hidden"[^>]*value="(\[\{.*?\}\])"', resp.text, re.S):
            try:
                arr = json.loads(unescape(m.group(1)))
            except ValueError:
                continue
            if arr and isinstance(arr[0], dict) and ("Posting_Title" in arr[0] or "Job_Opening_Name" in arr[0]):
                rows = arr
                break
        out = []
        base = str(resp.url).split("?")[0].rstrip("/")
        for r in rows:
            if r.get("Publish") is False:
                continue
            title = r.get("Posting_Title") or r.get("Job_Opening_Name") or ""
            loc = ", ".join(str(x) for x in (r.get("City"), r.get("State"), r.get("Country")) if x)
            out.append({"title": title, "url": f"{base}/{r.get('id')}/{_slug(title)}?source=CareerSite",
                        "location": loc, "posted": _date(str(r.get("Date_Opened") or "")),
                        "description": r.get("Job_Description") or "", "remote": bool(r.get("Remote_Job")),
                        "req": r.get("Job_Opening_ID") or r.get("id")})
        return out

    # -- Keka ----------------------------------------------------------------------------------

    def _keka(self, client: httpx.Client, target: str) -> list[dict]:
        root = f"https://{urlparse(target).netloc}"
        page = client.get(f"{root}/careers/", headers=HTML_H)
        page.raise_for_status()
        m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", page.text)
        if not m:
            return []
        resp = request(client, "GET", f"{root}/careers/api/embedjobs/default/active/{m.group(0)}", headers=JSON_H)
        out = []
        for r in resp.json() or []:
            locs = r.get("jobLocations") or []
            if isinstance(locs, str):
                try:
                    locs = json.loads(locs.replace("'", '"'))
                except ValueError:
                    locs = []
            loc = "; ".join(", ".join(str(x) for x in (d.get("city"), d.get("state"), d.get("countryName") or d.get("country"))
                                      if x) or str(d.get("name") or "") for d in locs if isinstance(d, dict))
            out.append({"title": r.get("title"), "url": f"{root}/careers/jobdetails/{r.get('id')}", "location": loc,
                        "posted": _date(r.get("publishedOn") or ""), "description": r.get("description") or "",
                        "req": r.get("jobNumber") or r.get("id")})
        return out

    # -- Workable, BambooHR, Breezy, Jobvite, Teamtailor, Freshteam -------------------------

    def _workable(self, client: httpx.Client, slug: str) -> list[dict]:
        api = f"https://apply.workable.com/api/v3/accounts/{slug}/jobs"
        body: dict = {"query": "", "location": [], "department": [], "worktype": [], "remote": []}
        out = []
        for _ in range(5):
            resp = request(client, "POST", api, json=body, headers={**JSON_H, "Content-Type": "application/json"})
            data = resp.json() or {}
            for r in data.get("results") or []:
                locs = r.get("locations") or [r.get("location") or {}]
                loc = "; ".join(", ".join(x for x in (d.get("city"), d.get("region"), d.get("country")) if x) for d in locs)
                out.append({"title": r.get("title"), "url": f"https://apply.workable.com/{slug}/j/{r.get('shortcode')}/",
                            "location": loc, "posted": _date(r.get("published") or ""), "remote": r.get("remote"),
                            "req": r.get("shortcode")})
            if not data.get("nextPage"):
                break
            body = {**body, "token": data["nextPage"]}
        return out

    def _bamboohr(self, client: httpx.Client, sub: str) -> list[dict]:
        resp = request(client, "GET", f"https://{sub}.bamboohr.com/careers/list", headers=JSON_H)
        out = []
        for r in (resp.json() or {}).get("result") or []:
            loc = r.get("location") or {}
            ats = r.get("atsLocation") or {}
            where = ", ".join(str(x) for x in (loc.get("city"), loc.get("state"), ats.get("country")) if x)
            out.append({"title": r.get("jobOpeningName"), "url": f"https://{sub}.bamboohr.com/careers/{r.get('id')}",
                        "location": where, "remote": bool(r.get("isRemote")), "req": r.get("id")})
        return out

    def _breezy(self, client: httpx.Client, sub: str) -> list[dict]:
        resp = request(client, "GET", f"https://{sub}.breezy.hr/json", headers=JSON_H)
        out = []
        for r in resp.json() or []:
            loc = r.get("location") or {}
            where = loc.get("name") or ((loc.get("country") or {}).get("name") or "")
            out.append({"title": r.get("name"), "url": r.get("url"), "location": where,
                        "posted": _date(r.get("published_date") or ""), "remote": bool(loc.get("is_remote")),
                        "req": r.get("id")})
        return out

    def _jobvite(self, client: httpx.Client, slug: str) -> list[dict]:
        resp = client.get(f"https://jobs.jobvite.com/{slug}/jobs", headers=HTML_H)
        resp.raise_for_status()
        out = []
        for m in re.finditer(r'<td class="jv-job-list-name">\s*<a href="(/[^"]+/job/\w+)"[^>]*>(.*?)</a>\s*</td>\s*'
                             r'<td class="jv-job-list-location">(.*?)</td>', resp.text, re.S):
            out.append({"title": re.sub(r"<[^>]+>", " ", m.group(2)), "url": f"https://jobs.jobvite.com{m.group(1)}",
                        "location": " ".join(re.sub(r"<[^>]+>", " ", m.group(3)).split())})
        return out

    def _teamtailor(self, client: httpx.Client, target: str) -> list[dict]:
        base = target.rstrip("/") if target.startswith("http") else f"https://{target}.teamtailor.com"
        resp = client.get(f"{base}/jobs.rss", headers=HTML_H)
        resp.raise_for_status()
        out = []
        for item in re.findall(r"<item>(.*?)</item>", resp.text, re.S):
            def tag(name, item=item):
                m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", item, re.S)
                return unescape(re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1))).strip() if m else ""
            loc = ", ".join(x for x in (tag("tt:city"), tag("tt:country")) if x)
            out.append({"title": tag("title"), "url": tag("link"), "location": loc, "posted": _date(tag("pubDate")),
                        "description": tag("description"), "remote": "remote" in tag("remote_status").lower()})
        return out

    def _freshteam(self, client: httpx.Client, sub: str) -> list[dict]:
        resp = request(client, "GET", f"https://{sub}.freshteam.com/hire/widgets/jobs.json", headers=JSON_H)
        data = resp.json() or {}
        branches = {b.get("id"): b for b in data.get("branches") or [] if isinstance(b, dict)}
        out = []
        for r in data.get("jobs") or []:
            b = branches.get(r.get("branch_id")) or {}
            loc = ", ".join(str(x) for x in (b.get("city"), b.get("state"), b.get("country_code") or b.get("country")) if x)
            out.append({"title": r.get("title"), "url": f"https://{sub}.freshteam.com/jobs/{r.get('id')}", "location": loc,
                        "posted": _date(r.get("created_at") or ""), "description": r.get("description") or "",
                        "remote": bool(r.get("remote")), "req": r.get("id")})
        return out
