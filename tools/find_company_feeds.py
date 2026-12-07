"""Find which companies from your sheets publish their jobs through a public feed.

Usage (from the jobhunt folder):

    .venv/Scripts/python.exe tools/find_company_feeds.py [--workday-min-postings 2] [--limit N] [--recheck]

Reads data/employers/sheet_companies.json (made by import_company_sheets.py)
and, for each company, tries the public job APIs the agent can read:
Greenhouse, Lever, Ashby, SmartRecruiters and Workday. A feed is recorded
only when the feed itself names the company: the Greenhouse board name, the
Lever or Ashby page title, the SmartRecruiters company name, or the hiring
organisation on a Workday posting. A slug that answers for some other
company is rejected, so "bajaj" can never be filed under Bajaj Finance
because Bajaj Auto answered.

Results go to data/employers/feed_discovery.json and are kept between runs,
so an interrupted run resumes where it stopped. Only public endpoints are
called, a few at a time; nothing is submitted anywhere.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.employers import _plain, norm  # noqa: E402

SHEET = ROOT / "data" / "employers" / "sheet_companies.json"
OUT = ROOT / "data" / "employers" / "feed_discovery.json"

UA = {"User-Agent": "Mozilla/5.0 (personal job search; public job feeds only)"}
JSON_H = {**UA, "Accept": "application/json", "Content-Type": "application/json"}
INDIA = re.compile(r"(?i)india|bengaluru|bangalore|mumbai|pune|hyderabad|gurgaon|gurugram|noida|delhi|chennai|"
                   r"kolkata|ahmedabad|\bIND\b|jaipur|coimbatore|kochi|trivandrum|thiruvananthapuram|mohali|indore|"
                   r"vadodara|chandigarh|nagpur|bhubaneswar|mysore|mysuru|vizag|visakhapatnam")
RELEVANT = re.compile(r"(?i)analyst|analytics|business intelligence|insight|consultant|strategy|reporting|mis\b|"
                      r"graduate|trainee|associate")

WD_HOSTS = ["wd1", "wd5", "wd3", "wd103", "wd12", "wd10", "wd108", "wd2", "wd501"]
WD_SITES = ["External", "Careers", "careers", "External_Careers", "ExternalCareers", "ExternalCareerSite",
            "External_Career_Site", "Search", "jobs", "GlobalCareers", "Global", "EXT", "External_Site"]
WD_BODY = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
GENERIC_WORDS = {"tech", "info", "data", "digital", "smart", "first", "next", "new", "best", "global", "india", "indian",
                 "united", "national", "international", "royal", "star", "prime", "the", "and", "of", "it", "my", "one",
                 "blue", "green", "red", "sun", "sky", "go", "true", "net", "web", "cloud", "ai", "pro", "max", "super"}

_lock = threading.Lock()


# Words a feed may add to a company's name without it becoming a different company:
# countries, legal forms and entity codes ("US: Mastercard International Incor").
NEUTRAL = {
    "us", "usa", "uk", "canada", "singapore", "australia", "germany", "france", "japan", "china", "ireland",
    "netherlands", "mexico", "brazil", "philippines", "poland", "spain", "italy", "switzerland", "hong", "kong",
    "malaysia", "uae", "dubai", "emea", "apac", "americas", "north", "america", "europe", "asia", "pacific",
    "international", "intl", "incorporated", "incor", "inc", "llc", "lp", "gmbh", "ag", "sa", "bv", "nv", "srl",
    "spa", "kk", "pte", "sdn", "bhd", "pty", "holdings", "holding", "worldwide", "enterprises", "operations",
    "centre", "center", "delivery", "shared", "business", "gcc", "gds", "careers", "jobs", "pharmaceuticals",
    "pharma", "healthcare", "financial", "capital", "consulting", "digital", "labs", "and",
}


def _extra_ok(words: set[str]) -> bool:
    return all(w in NEUTRAL or any(ch.isdigit() for ch in w) or len(w) == 1 for w in words)


def same_company(company: str, board_name: str) -> bool:
    """True when the name a feed reports is this company, not a namesake.

    "Apex Eye" is not "Apex Group", and "Prudential (Cambodia) Life Assurance"
    is not the Prudential in your sheet, so both are rejected."""
    c, b = set(norm(company).split()), set(norm(board_name).split())
    if not c or not b:
        return False
    if c == b or "".join(sorted(c)) == "".join(sorted(b)):
        return True
    if "".join(norm(company).split()) == "".join(norm(board_name).split()):
        return True  # "MakeMyTrip" and "Make My Trip"
    if c < b:
        return _extra_ok(b - c)
    if b < c:
        return _extra_ok(c - b)
    return False


def slugs(company: str) -> list[str]:
    words = norm(company).split() or _plain(company).split()
    if not words:
        return []
    out = ["".join(words)]
    if len(words) > 1:
        out.append("-".join(words))
        first = words[0]
        if len(first) >= 4 and first not in GENERIC_WORDS:
            out.append(first)
    full = "".join(_plain(company).split())
    if full and full not in out and len(full) <= 40:
        out.append(full)
    return [s for s in dict.fromkeys(out) if 2 <= len(s) <= 40]


def _get(c: httpx.Client, url: str, **kw):
    for attempt in range(3):
        try:
            r = c.get(url, **kw)
        except httpx.HTTPError:
            time.sleep(1 + attempt)
            continue
        if r.status_code == 429:
            time.sleep(5 * (attempt + 1))
            continue
        return r
    return None


def _post(c: httpx.Client, url: str, body: dict):
    for attempt in range(3):
        try:
            r = c.post(url, json=body, headers=JSON_H)
        except httpx.HTTPError:
            time.sleep(1 + attempt)
            continue
        if r.status_code == 429:
            time.sleep(5 * (attempt + 1))
            continue
        return r
    return None


# -- one function per system: returns a finding dict or None --------------------

def greenhouse(c, company, slug):
    r = _get(c, f"https://boards-api.greenhouse.io/v1/boards/{slug}", headers=UA)
    if not r or r.status_code != 200:
        return None
    name = (r.json() or {}).get("name") or ""
    if not same_company(company, name):
        return {"rejected": f"greenhouse:{slug} belongs to '{name}'"}
    j = _get(c, f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", headers=UA)
    jobs = (j.json() or {}).get("jobs") or [] if j and j.status_code == 200 else []
    ind = [x for x in jobs if INDIA.search(((x.get("location") or {}).get("name")) or "")]
    return {"kind": "greenhouse", "target": slug, "feed_name": name, "jobs": len(jobs), "india": len(ind),
            "india_relevant": sum(1 for x in ind if RELEVANT.search(x.get("title") or ""))}


def lever(c, company, slug):
    r = _get(c, f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"}, headers=UA)
    if not r or r.status_code != 200:
        return None
    page = _get(c, f"https://jobs.lever.co/{slug}", headers=UA, follow_redirects=True)
    m = re.search(r"<title>(.*?)</title>", page.text if page else "", re.S)
    name = (m.group(1).strip() if m else "")
    if not same_company(company, name):
        return {"rejected": f"lever:{slug} belongs to '{name}'"}
    jobs = r.json() if isinstance(r.json(), list) else []

    def loc(x):
        cat = x.get("categories") or {}
        return " ".join([cat.get("location") or "", *(cat.get("allLocations") or []), x.get("country") or ""])
    ind = [x for x in jobs if INDIA.search(loc(x))]
    return {"kind": "lever", "target": slug, "feed_name": name, "jobs": len(jobs), "india": len(ind),
            "india_relevant": sum(1 for x in ind if RELEVANT.search(x.get("text") or ""))}


def ashby(c, company, slug):
    r = _get(c, f"https://api.ashbyhq.com/posting-api/job-board/{slug}", headers=UA)
    if not r or r.status_code != 200:
        return None
    page = _get(c, f"https://jobs.ashbyhq.com/{slug}", headers=UA, follow_redirects=True)
    text = page.text if page else ""
    m = re.search(r'"organization"\s*:\s*\{[^{}]*?"name"\s*:\s*"([^"]+)"', text) or re.search(r"<title>(.*?)</title>", text, re.S)
    name = (m.group(1).strip() if m else "")
    name = re.sub(r"\s*Jobs\s*$", "", name)
    if not same_company(company, name):
        return {"rejected": f"ashby:{slug} belongs to '{name}'"}
    jobs = (r.json() or {}).get("jobs") or []
    ind = [x for x in jobs if INDIA.search((x.get("location") or "") + " " + json.dumps(x.get("secondaryLocations") or []))]
    return {"kind": "ashby", "target": slug, "feed_name": name, "jobs": len(jobs), "india": len(ind),
            "india_relevant": sum(1 for x in ind if RELEVANT.search(x.get("title") or ""))}


def smartrecruiters(c, company, slug):
    r = _get(c, f"https://api.smartrecruiters.com/v1/companies/{slug}/postings", params={"limit": 1}, headers=UA)
    if not r or r.status_code != 200:
        return None
    d = r.json() or {}
    if not d.get("totalFound"):
        return None  # every identifier answers; an empty one cannot be confirmed
    co = ((d.get("content") or [{}])[0].get("company") or {})
    name, ident = co.get("name") or "", co.get("identifier") or slug
    if not same_company(company, name):
        return {"rejected": f"smartrecruiters:{slug} belongs to '{name}'"}
    ri = _get(c, f"https://api.smartrecruiters.com/v1/companies/{ident}/postings",
              params={"limit": 100, "country": "in"}, headers=UA)
    di = ri.json() if ri and ri.status_code == 200 else {}
    rel = sum(1 for x in di.get("content") or [] if RELEVANT.search(x.get("name") or ""))
    return {"kind": "smartrecruiters", "target": ident, "feed_name": name, "jobs": d.get("totalFound", 0),
            "india": di.get("totalFound", 0), "india_relevant": rel}


def workday(c, company, tenant):
    host = None
    for h in WD_HOSTS:
        r = _post(c, f"https://{tenant}.{h}.myworkdayjobs.com/wday/cxs/{tenant}/zzNoSite/jobs", WD_BODY)
        if r is None:
            continue
        if r.status_code != 422:
            host = h
            break
    if not host:
        return None
    sites = WD_SITES + [tenant, tenant.capitalize(), tenant.upper(), f"{tenant}careers", f"{tenant.capitalize()}Careers",
                        f"{tenant.capitalize()}_Careers", f"{tenant.capitalize()}_External"]
    for s in dict.fromkeys(sites):
        api = f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{s}/jobs"
        r = _post(c, api, WD_BODY)
        if not r or r.status_code != 200:
            continue
        d = r.json() or {}
        posts = d.get("jobPostings") or []
        if not posts:
            return {"rejected": f"workday:{tenant}.{host}/{s} has no postings to confirm the company"}
        det = _get(c, f"https://{tenant}.{host}.myworkdayjobs.com/wday/cxs/{tenant}/{s}{posts[0].get('externalPath', '')}",
                   headers=JSON_H)
        org = ((det.json() or {}).get("hiringOrganization") or {}).get("name", "") if det and det.status_code == 200 else ""
        if not same_company(company, org):
            return {"rejected": f"workday:{tenant}.{host}/{s} hires as '{org}'"}
        ra = _post(c, api, {**WD_BODY, "searchText": "analyst"})
        da = ra.json() if ra and ra.status_code == 200 else {}
        rel = [p for p in da.get("jobPostings") or [] if INDIA.search(p.get("locationsText") or "")]
        india = {p.get("externalPath") for p in posts + (da.get("jobPostings") or [])
                 if INDIA.search(p.get("locationsText") or "")}
        if not india:
            ri = _post(c, api, {**WD_BODY, "searchText": "India"})
            di = ri.json() if ri and ri.status_code == 200 else {}
            india = {p.get("externalPath") for p in di.get("jobPostings") or [] if INDIA.search(p.get("locationsText") or "")}
        return {"kind": "workday", "target": f"https://{tenant}.{host}.myworkdayjobs.com/{s}", "feed_name": org,
                "jobs": d.get("total", 0), "india": len(india), "india_relevant": len(rel)}
    return {"partial": f"workday tenant {tenant}.{host} exists but its site name was not guessed"}


def check(entry: dict, do_workday: bool) -> dict:
    company = entry["company"]
    res = {"company": company, "checked": date.today().isoformat(), "found": [], "no_india": [], "rejected": [],
           "partial": [], "tried": []}
    with httpx.Client(timeout=15.0) as c:
        cands = slugs(company)
        kinds = [("greenhouse", greenhouse), ("lever", lever), ("ashby", ashby), ("smartrecruiters", smartrecruiters)]
        if do_workday:
            kinds.append(("workday", workday))
        for kind, fn in kinds:
            res["tried"].append(kind)
            tried = cands if kind != "workday" else [s for s in cands if "-" not in s][:2]
            for slug in tried:
                try:
                    out = fn(c, company, slug)
                except Exception as exc:  # noqa: BLE001
                    out = {"rejected": f"{kind}:{slug} error {type(exc).__name__}"}
                if not out:
                    continue
                if "kind" in out:
                    # A same-named company abroad has no India openings; a feed
                    # counts only once it lists at least one job in India.
                    if out.get("india"):
                        res["found"].append(out)
                        break
                    res["no_india"].append(out)
                    continue
                if "rejected" in out:
                    res["rejected"].append(out["rejected"])
                if "partial" in out:
                    res["partial"].append(out["partial"])
    return res


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workday-min-postings", type=int, default=2,
                    help="only guess Workday sites for companies with at least this many postings in the sheets")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--recheck", action="store_true")
    ap.add_argument("--workers", type=int, default=24)
    args = ap.parse_args()

    companies = json.loads(SHEET.read_text(encoding="utf-8"))["companies"]
    done = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    todo = []
    for e in companies:
        if e.get("priority_rank") or e.get("staffing"):
            continue  # researched separately / recruitment agencies have no feed of their own
        key = e["key"] or norm(e["company"])
        wd = e["postings"] >= args.workday_min_postings
        prev = done.get(key)
        if prev and not args.recheck and ("workday" in prev.get("tried", []) or not wd):
            continue
        todo.append((key, e, wd))
    if args.limit:
        todo = todo[: args.limit]
    print(f"checking {len(todo)} companies ({sum(1 for t in todo if t[2])} with Workday guesses)", flush=True)

    started, n = time.time(), 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(check, e, wd): key for key, e, wd in todo}
        for f in as_completed(futs):
            key = futs[f]
            try:
                r = f.result()
            except Exception as exc:  # noqa: BLE001
                print("failed", key, exc, flush=True)
                continue
            with _lock:
                done[key] = r
                n += 1
                if r["found"]:
                    print(f"[{n}/{len(todo)}] {r['company']}: " + ", ".join(
                        f"{x['kind']}:{x['target']} ({x['feed_name']}, India {x['india']}, relevant {x['india_relevant']})"
                        for x in r["found"]), flush=True)
                if n % 100 == 0:
                    OUT.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
                    print(f"... {n}/{len(todo)} done, {time.time() - started:.0f}s", flush=True)
    OUT.write_text(json.dumps(done, indent=1, ensure_ascii=False), encoding="utf-8")
    found = sum(1 for r in done.values() if r["found"])
    print(f"done: {len(done)} companies checked, {found} with a confirmed public feed. Wrote {OUT}")


if __name__ == "__main__":
    main()
