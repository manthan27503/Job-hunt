"""Find the official careers page of each company on the daily watch list.

Usage (from the jobhunt folder):

    .venv/Scripts/python.exe tools/find_careers_pages.py [--top 2000] [--recheck] [--limit N]

The daily watch list is every priority employer plus the reference companies
with the most BA/DA/BI-type postings in your sheets, up to --top companies
(recruitment agencies excluded). For each company this:

1. finds the official website: the researched portal for priority employers,
   otherwise the "official website" recorded on Wikidata (a public database),
   otherwise a common address such as company.com, accepted only when the
   page itself carries the company's name;
2. finds the careers page from the homepage's Careers / Jobs link (or the
   usual /careers address);
3. looks at what the careers page uses. If it links to Workday, Greenhouse,
   Lever, Ashby or SmartRecruiters, that job feed is recorded and the agent
   reads it every day. Otherwise the agent reads the careers page itself
   every day and picks out analyst-type job links.

robots.txt is respected, LinkedIn and Naukri are never opened (the shared
HTTP client refuses them), and only public pages are read.
Results: data/employers/careers_pages.json (kept between runs).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from collectors.base import BlockedHostError, is_no_fetch, make_client  # noqa: E402
from core.employers import _plain, norm  # noqa: E402
from tools.find_company_feeds import (  # noqa: E402
    INDIA, JSON_H, RELEVANT, _post, ashby, greenhouse, lever, same_company, smartrecruiters,
)

DIR = ROOT / "data" / "employers"
SHEET = DIR / "sheet_companies.json"
PRIORITY = DIR / "priority_employers.csv"
OUT = DIR / "careers_pages.json"

from collectors.careers import (  # noqa: E402  (the daily collector reads pages the same way)
    CAREER_TEXT, OPENINGS_TEXT, PAGE_H, UA, job_links,
)
from collectors.careers import anchors as _anchors  # noqa: E402

CAREER_HREF = re.compile(r"(?i)(/careers?\b|/jobs?\b|/join-?us|/work-with-us|/opportunities|careers?\.|jobs\.)")
PARKED = re.compile(r"(?i)domain (is )?for sale|buy this domain|parked free|domain parking|this domain may be for sale|"
                    r"parked domain|domain has expired|coming soon|under construction")

ATS = [
    ("workday", re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)")),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:-api)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([\w-]+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([\w-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)")),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)")),
]
OTHER_ATS = {
    "darwinbox": "darwinbox.in", "keka": "keka.com/careers", "zoho recruit": "zohorecruit.",
    "successfactors": "successfactors.", "oracle recruiting": "oraclecloud.com", "icims": "icims.com",
    "taleo": "taleo.net", "freshteam": "freshteam.com", "workable": "workable.com", "recruitee": "recruitee.com",
    "breezy": "breezy.hr", "eightfold": "eightfold.ai", "turbohire": "turbohire.co", "phenom": "phenompeople.com",
    "jobvite": "jobvite.com", "bamboohr": "bamboohr.com", "teamtailor": "teamtailor.com", "superset": "joinsuperset.com",
}
SKIP_GH = {"embed", "v1", "boards", "jobs"}

_lock = threading.Lock()
_robots: dict[str, RobotFileParser | None] = {}


# -- watch list ----------------------------------------------------------------

def watch_list(top: int) -> list[dict]:
    """Priority employers first, then the sheet companies with most analyst-type postings."""
    out, seen = [], set()
    if PRIORITY.exists():
        from tools.employer_research import RECORDS
        by_name = {r["name"]: r for r in RECORDS}
        with PRIORITY.open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                rec = by_name.get(row["Company"], {})
                out.append({"company": row["Company"], "key": norm(row["Company"]), "priority_rank": int(row["Rank"]),
                            "website": rec.get("website", ""), "portal": rec.get("portal", ""),
                            "feed": row.get("Agent feed", "")})
                seen.add(norm(row["Company"]))
    companies = json.loads(SHEET.read_text(encoding="utf-8"))["companies"]
    for c in companies:
        if len(out) >= top:
            break
        if c.get("staffing") or c.get("priority_rank") or c["key"] in seen:
            continue
        out.append({"company": c["company"], "key": c["key"], "priority_rank": None, "website": "", "portal": "",
                    "feed": ""})
        seen.add(c["key"])
    return out[:top]


# -- small helpers ------------------------------------------------------------------

def _fetch(c: httpx.Client, url: str, timeout: float | None = None) -> httpx.Response | None:
    if not url or is_no_fetch(url):
        return None
    try:
        r = c.get(url, headers=PAGE_H, timeout=timeout) if timeout else c.get(url, headers=PAGE_H)
    except (httpx.HTTPError, BlockedHostError, ValueError):
        return None
    if is_no_fetch(str(r.url)):
        return None
    return r


def allowed(c: httpx.Client, url: str) -> bool:
    """robots.txt check, cached per host. An unreadable robots.txt allows."""
    p = urlparse(url)
    base = f"{p.scheme}://{p.netloc}"
    with _lock:
        rp = _robots.get(base, "missing")
    if rp == "missing":
        rp = RobotFileParser()
        try:
            r = c.get(base + "/robots.txt", headers={"User-Agent": UA}, timeout=8.0)
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except Exception:  # noqa: BLE001
            rp.parse([])
        with _lock:
            _robots[base] = rp
    return rp.can_fetch(UA, url) if rp else True


def _title(html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    site = re.search(r'<meta[^>]+property=["\']og:site_name["\'][^>]+content=["\']([^"\']+)', html, re.I)
    return unescape(" ".join(x.group(1).strip() for x in (m, site) if x))[:300]


INDIA_WORD = re.compile(r"(?i)\b(india|bengaluru|bangalore|mumbai|pune|hyderabad|gurugram|gurgaon|noida|chennai|"
                        r"kolkata|ahmedabad|new delhi)\b")
LEGAL = {"pvt", "ltd", "private", "limited", "inc", "llp", "plc", "co", "corp", "corporation", "the", "india"}


def _names_company(company: str, title: str, host: str, body: str = "") -> bool:
    words = norm(company).split() or _plain(company).split()
    if not words:
        return False
    t = set(_plain(title).split())
    full = [w for w in _plain(re.sub(r"\(.*?\)", " ", company)).split() if w not in LEGAL]
    if len(words) == 1 and len(full) > 1:
        # "Crescendo Global" or "Career Solutions": one word left after trimming is too
        # common to trust. Accept the whole name in the title, or the word in the title
        # on a site that is Indian or talks about India (these companies hire in India).
        if set(full) <= t:
            return True
        return words[0] in t and (host.endswith((".in", ".co.in")) or bool(INDIA_WORD.search(body)))
    if set(words) <= t or same_company(company, title):
        return True
    joined = "".join(words)
    return len(joined) >= 4 and joined in host.replace("-", "").replace(".", "") and words[0] in t


# -- step 1: official website ------------------------------------------------------

_wikidata_lock = threading.Lock()
_wikidata_off = False


def from_wikidata(c: httpx.Client, company: str) -> str:
    """Official website from Wikidata, one request at a time as its bot policy asks.
    Switched off for the rest of the run once Wikidata refuses (HTTP 403 or 429)."""
    global _wikidata_off
    if _wikidata_off:
        return ""
    with _wikidata_lock:
        return _from_wikidata(c, company)


def _from_wikidata(c: httpx.Client, company: str) -> str:
    global _wikidata_off
    if _wikidata_off:
        return ""
    try:
        time.sleep(1.0)
        r0 = c.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbsearchentities", "search": company, "language": "en", "type": "item", "limit": 5, "format": "json"},
            headers={"User-Agent": "jobhunt-personal/0.3 (personal job search tool, low volume) python-httpx"})
        if r0.status_code in (403, 429):
            _wikidata_off = True
            return ""
        ids = [x["id"] for x in (r0.json().get("search") or []) if same_company(company, x.get("label", ""))
               or same_company(company, " ".join(x.get("aliases") or []) if isinstance(x.get("aliases"), list) else "")]
        if not ids:
            return ""
        time.sleep(1.0)
        r = c.get("https://www.wikidata.org/w/api.php", params={
            "action": "wbgetentities", "ids": "|".join(ids[:5]), "props": "claims", "format": "json"},
            headers={"User-Agent": "jobhunt-personal/0.3 (personal job search tool, low volume) python-httpx"})
        ents = r.json().get("entities") or {}
        for i in ids:
            for claim in (ents.get(i, {}).get("claims", {}).get("P856") or []):
                url = (((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value")) or ""
                if url.startswith("http") and not is_no_fetch(url):
                    return url
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _online(c: httpx.Client) -> bool:
    for url in ("https://www.cloudflare.com/cdn-cgi/trace", "https://www.google.com/generate_204"):
        try:
            if c.get(url, timeout=6.0).status_code < 500:
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


SHIELD = re.compile(r"(?i)just a moment|attention required|access denied|request blocked|are you a robot|captcha")


def guess_site(c: httpx.Client, company: str) -> str:
    """Try common addresses. Accept a page that names the company, or a domain that
    is exactly the company's name (6+ letters) serving a real, unparked site.
    Returns "" or the URL; "shield:<url>" when the site blocks automated readers."""
    words = norm(company).split() or _plain(company).split()
    if not words:
        return ""
    bases = ["".join(words)]
    if len(words) > 1:
        bases.append("-".join(words))
    alias = re.search(r"\(([A-Za-z0-9&.\- ]{2,20})\)", company)
    if alias:
        a = re.sub(r"[^a-z0-9]", "", alias.group(1).lower())
        if len(a) >= 2:
            bases.append(a)
    shield = ""
    for b in dict.fromkeys(bases):
        for tld in (".com", ".in", ".co.in", ".ai", ".io"):
            for host in (f"www.{b}{tld}", f"{b}{tld}"):
                r = _fetch(c, f"https://{host}/", timeout=6.0)
                if r is None:
                    continue
                head = r.text[:20000]
                if r.status_code in (403, 503) and SHIELD.search(head):
                    shield = shield or f"https://{host}/"
                    break
                if r.status_code != 200 or PARKED.search(head) or len(head) < 500:
                    continue
                title = _title(r.text)
                if _names_company(company, title, urlparse(str(r.url)).netloc, r.text[:200000]):
                    return str(r.url)
                if alias and set(_plain(alias.group(1)).split()) <= set(_plain(title).split()):
                    return str(r.url)
                # The company's exact name as a live domain, when the page also carries its
                # first word or the domain is Indian (a same-named firm abroad is less likely).
                full = [w for w in _plain(re.sub(r"\(.*?\)", " ", company)).split() if w not in LEGAL]
                if (len(b.replace("-", "")) >= 6 and title and (not alias or b != a)
                        and not (len(words) == 1 and len(full) > 1) and tld in (".com", ".in", ".co.in")
                        and (words[0] in set(_plain(title).split()) or tld in (".in", ".co.in"))):
                    return str(r.url)
                break  # this host answered but is not the company; try the next ending
    return f"shield:{shield}" if shield else ""


# -- step 2 and 3: careers page and what it runs on ----------------------------------

def ats_links(text: str) -> list[tuple[str, str]]:
    found = []
    for kind, rx in ATS:
        for m in rx.finditer(text):
            if kind == "workday":
                found.append((kind, f"https://{m.group(1).lower()}.{m.group(2).lower()}.myworkdayjobs.com/{m.group(3)}"))
            else:
                slug = m.group(1)
                if kind == "greenhouse" and slug.lower() in SKIP_GH:
                    continue
                found.append((kind, slug))
    return list(dict.fromkeys(found))


def other_ats(text: str) -> list[str]:
    low = text.lower()
    return [k for k, v in OTHER_ATS.items() if v in low]


def careers_page(c: httpx.Client, site: str) -> tuple[str, str]:
    """(careers_url, html) from the homepage link, or the usual addresses."""
    r = _fetch(c, site)
    if r is not None and r.status_code == 200:
        best = None
        for href, text in _anchors(r.text, str(r.url)):
            # A short "Careers" / "Jobs" / "Join us" link, not "Job Scheduling".
            is_link = bool(CAREER_TEXT.match(text)) and len(text) <= 30 and not re.match(r"(?i)^\s*job\b", text)
            score = (2 if is_link else 0) + (1 if CAREER_HREF.search(href) else 0)
            if any(rx.search(href) for _, rx in ATS):
                score += 2
            if score >= 2 and (best is None or score > best[0]):
                best = (score, href)
        if best and allowed(c, best[1]):
            p = _fetch(c, best[1])
            if p is not None and p.status_code == 200:
                return str(p.url), p.text
    host = urlparse(site).netloc
    for url in (f"https://{host}/careers", f"https://{host}/careers/", f"https://{host}/jobs",
                f"https://careers.{host.removeprefix('www.')}/"):
        if not allowed(c, url):
            continue
        p = _fetch(c, url)
        if p is not None and p.status_code == 200 and re.search(r"(?i)career|job|opening|position|vacanc", p.text[:50000]):
            return str(p.url), p.text
    return "", ""


def confirm_workday(c: httpx.Client, url: str) -> dict | None:
    m = re.match(r"https://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/([\w-]+)", url)
    if not m:
        return None
    t, h, s = m.groups()
    api = f"https://{t}.{h}.myworkdayjobs.com/wday/cxs/{t}/{s}/jobs"
    r = _post(c, api, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
    if not r or r.status_code != 200:
        return None
    d = r.json() or {}
    ra = _post(c, api, {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "analyst"})
    da = ra.json() if ra and ra.status_code == 200 else {}
    posts = (d.get("jobPostings") or []) + (da.get("jobPostings") or [])
    india = {p.get("externalPath") for p in posts if INDIA.search(p.get("locationsText") or "")}
    rel = [p for p in da.get("jobPostings") or [] if INDIA.search(p.get("locationsText") or "")]
    return {"kind": "workday", "target": url, "feed_name": "", "jobs": d.get("total", 0), "india": len(india),
            "india_relevant": len(rel)}


def confirm_feed(c: httpx.Client, company: str, kind: str, target: str) -> dict | None:
    """A job system linked from the company's own careers page belongs to it, so
    no name match is needed; this only checks the feed answers."""
    if kind == "workday":
        return confirm_workday(c, target)
    fn = {"greenhouse": greenhouse, "lever": lever, "ashby": ashby, "smartrecruiters": smartrecruiters}[kind]
    # Pass the feed's own slug as the company name so the name check is a formality.
    res = fn(c, target, target)
    if res and "kind" in res:
        return res
    res = fn(c, company, target)
    return res if res and "kind" in res else None


def check(entry: dict) -> dict:
    company = entry["company"]
    out = {"company": company, "key": entry["key"], "priority_rank": entry["priority_rank"],
           "checked": date.today().isoformat(), "website": "", "website_source": "", "careers_url": "",
           "feed": None, "other_ats": [], "jobs_on_page": 0, "sample_jobs": [], "mode": "", "note": ""}
    with make_client(timeout=12.0) as c:
        c.headers.update({"User-Agent": UA})
        site, src = "", ""
        if entry.get("portal", "").startswith("http"):
            site, src = entry["portal"], "researched careers portal"
        elif entry.get("website", "").startswith("http"):
            site, src = entry["website"], "researched website"
        if not site:
            site, src = from_wikidata(c, company), "Wikidata official website"
        if not site:
            site, src = guess_site(c, company), "common address, page names the company"
        shielded = site.startswith("shield:")
        if shielded:
            site, src = site[7:], "common address (homepage shows a bot check)"
        if not site:
            if not _online(c):
                # The computer slept or lost its connection: say so, so --retry-missing tries again.
                out.update(mode="error", note="no internet connection during the check")
            else:
                out.update(mode="no website", note="official website not found")
            return out
        out.update(website=site, website_source=src)

        if src == "researched careers portal":
            p = _fetch(c, site)
            curl, html = (str(p.url), p.text) if p is not None and p.status_code == 200 else ("", "")
            if not curl:
                curl, html = careers_page(c, entry.get("website") or site)
        else:
            curl, html = careers_page(c, site)
        if not curl and not _online(c):
            out.update(mode="error", note="no internet connection during the check")
            return out
        if not curl:
            if shielded:
                out.update(mode="site blocks automated readers",
                           note="the site shows a bot check instead of its pages; check it by hand")
            else:
                out.update(mode="no careers page", note="no careers link or /careers page found")
            return out
        out["careers_url"] = curl

        links = ats_links(curl + " " + html)
        # One hop further when the careers page only links to a "see all openings" page.
        if not links:
            for href, text in _anchors(html, curl):
                if OPENINGS_TEXT.search(text) and allowed(c, href):
                    p = _fetch(c, href)
                    if p is not None and p.status_code == 200:
                        links = ats_links(str(p.url) + " " + p.text)
                        html2 = p.text
                        if not links and job_links(html2, str(p.url)):
                            curl, html = str(p.url), html2
                            out["careers_url"] = curl
                    break
        for kind, target in links:
            try:
                feed = confirm_feed(c, company, kind, target)
            except Exception:  # noqa: BLE001
                feed = None
            if feed:
                out.update(feed=feed, mode="feed")
                return out
        out["other_ats"] = other_ats(curl + " " + html)
        jobs = job_links(html, curl)
        out["jobs_on_page"] = len(jobs)
        out["sample_jobs"] = [j["title"] for j in jobs[:5]]
        if not allowed(c, curl):
            out.update(mode="blocked by robots.txt", note="the site asks robots not to read its careers page")
        elif len(re.sub(r"<[^>]+>", " ", html).split()) < 80 and not jobs:
            out.update(mode="page", note="page builds its job list with JavaScript; the agent may see nothing there")
        else:
            out.update(mode="page")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=2000)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--recheck", action="store_true")
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--retry-missing", action="store_true",
                    help="check again only the companies with no website, no careers page or an error")
    args = ap.parse_args()

    wl = watch_list(args.top)
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    missing = ("no website", "no careers page", "error", "")
    todo = [e for e in wl if args.recheck or e["key"] not in done
            or (args.retry_missing and done[e["key"]].get("mode", "") in missing)]
    if args.limit:
        todo = todo[: args.limit]
    print(f"watch list {len(wl)} companies; checking {len(todo)}", flush=True)
    started, n = time.time(), 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(check, e): e for e in todo}
        for f in as_completed(futs):
            e = futs[f]
            try:
                r = f.result()
            except Exception as exc:  # noqa: BLE001
                r = {"company": e["company"], "key": e["key"], "priority_rank": e["priority_rank"],
                     "checked": date.today().isoformat(), "mode": "error", "note": type(exc).__name__}
            with _lock:
                done[e["key"]] = r
                n += 1
                if n % 50 == 0:
                    OUT.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
                    print(f"... {n}/{len(todo)} done, {time.time() - started:.0f}s", flush=True)
            feed = r.get("feed") or {}
            print(f"[{n}] {r['company']}: {r.get('mode')} {feed.get('kind', '')}:{feed.get('target', '')} "
                  f"{r.get('careers_url', '')} jobs_on_page={r.get('jobs_on_page', 0)} {','.join(r.get('other_ats') or [])}",
                  flush=True)
    # keep only the current watch list order info
    OUT.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
    from collections import Counter
    print("modes:", Counter(v.get("mode") for v in done.values()))


if __name__ == "__main__":
    main()
