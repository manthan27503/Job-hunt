"""Find careers pages on the daily company list that run on another job system.

Usage (from the jobhunt folder), after find_careers_pages.py:

    .venv/Scripts/python.exe tools/find_other_feeds.py [--recheck] [--limit N] [--workers 8]

For every company the agent reads as a plain careers page, this opens the
page once and looks for a job system the agent can read directly: Oracle
Recruiting, SuccessFactors, Phenom, iCIMS, Zoho Recruit, Keka, Workable,
BambooHR, Breezy, Jobvite, Teamtailor or Freshteam. A system linked from the
company's own careers page belongs to that company, so no name check is
needed; it is recorded only when its job list actually answers.

The result is written into data/employers/careers_pages.json ("feed"), so
tools/build_company_portals.py lists the company as "job feed". Those
companies are then read through their job system every run, which gives exact
titles, locations and dates instead of whatever the careers page shows.

robots.txt is respected for the careers page itself; LinkedIn and Naukri are
never opened. Re-running skips companies checked before unless --recheck.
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
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from collectors.base import make_client  # noqa: E402
from collectors.careers import OPENINGS_TEXT, anchors, allowed, fetch_page  # noqa: E402
from collectors.other_systems import INDIA, OtherSystemsCollector  # noqa: E402
from config import load_settings  # noqa: E402
from core.employers import OTHER_FEED_KINDS  # noqa: E402
from core.portals import feed_from_text  # noqa: E402

DIR = ROOT / "data" / "employers"
FOUND = DIR / "careers_pages.json"
RELEVANT = re.compile(r"(?i)analyst|analytics|business intelligence|insight|consultant|strategy|reporting|mis\b|"
                      r"research|graduate|trainee|associate")
ORACLE_SITE = re.compile(r"https?://([\w.-]+)(?::443)?/hcmUI/CandidateExperience/[a-z]{2}(?:-[A-Za-z]{2})?/sites/([\w-]+)", re.I)
LOCALE_PATH = re.compile(r"^/([a-z]{2,6})/([a-z]{2})(?:/|$)", re.I)

_lock = threading.Lock()


def candidates(url: str, html: str) -> list[str]:
    """Feeds on another job system this careers page points to, best first."""
    text = f"{url} {html}"
    out = [f for f in feed_from_text(text) if f.split(":", 1)[0] in OTHER_FEED_KINDS]
    p = urlparse(url)
    root = f"{p.scheme}://{p.netloc}"
    for m in ORACLE_SITE.finditer(text):  # Oracle career sites on the company's own domain
        f = f"oracle:https://{m.group(1).lower()}/hcmUI/CandidateExperience/en/sites/{m.group(2)}"
        if f not in out:
            out.append(f)
    m = re.search(r"(?i)/[a-z]{2}/sites/([\w-]+)", p.path)
    if m and "oraclecloud" not in p.netloc:
        out.append(f"oracle:{root}/hcmUI/CandidateExperience/en/sites/{m.group(1)}")
    low = html.lower()
    sf_site = "rmkcdn.successfactors.com" in low or "/services/recruiting/" in low
    if sf_site and "successfactors." not in p.netloc and "sapsf." not in p.netloc:
        out.append(f"successfactors:{root}")
    if "phenompeople.com" in low:
        lm = LOCALE_PATH.match(p.path or "/")
        out.append(f"phenom:{root}/{lm.group(1).lower()}/{lm.group(2).lower()}" if lm else f"phenom:{root}/global/en")
    if "teamtailor" in low and "teamtailor.com" not in p.netloc:
        out.append(f"teamtailor:{root}")
    return list(dict.fromkeys(out))


GENERIC = {"india", "global", "group", "services", "solutions", "technologies", "technology", "consulting",
           "limited", "private", "corporation", "company", "international", "systems", "software", "partners"}


def name_words(company: str) -> list[str]:
    from core.employers import _plain

    words = [w for w in _plain(re.sub(r"\(.*?\)", " ", company)).split() if len(w) >= 3 and w not in GENERIC]
    alias = re.search(r"\(([A-Za-z0-9&. -]{2,20})\)", company)
    if alias:
        words.append(re.sub(r"[^a-z0-9]", "", alias.group(1).lower()))
    return [w for w in words if len(w) >= 3]


PUBLIC_PAGE = {
    "workable": "https://apply.workable.com/{t}/", "bamboohr": "https://{t}.bamboohr.com/careers",
    "breezy": "https://{t}.breezy.hr/", "jobvite": "https://jobs.jobvite.com/{t}/jobs",
    "freshteam": "https://{t}.freshteam.com/jobs",
}


def board_title(client, feed: str) -> str:
    kind, _, target = feed.partition(":")
    url = target if target.startswith("http") else PUBLIC_PAGE.get(kind, "https://{t}.teamtailor.com/").format(t=target)
    try:
        r = client.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; jobhunt personal job search)"})
        m = re.search(r"<title[^>]*>(.*?)</title>", r.text, re.S | re.I)
        return " ".join(m.group(1).split())[:200] if m else ""
    except Exception:  # noqa: BLE001
        return ""


def belongs_to(company: str, feed: str, jobs, client=None) -> str:
    """Why this job system is the company's own, or "" when that is doubtful.

    A careers page sometimes points at a parent company's or a namesake's
    board (a sub-brand page on the parent's site, a same-named firm abroad).
    Accept when the board's address or page title carries the company's
    name, or when its job texts name the company."""
    words = name_words(company)
    if not words:
        return ""
    target = feed.split(":", 1)[1].lower()
    flat = re.sub(r"[^a-z0-9]", "", target)
    if any(w in flat for w in words if len(w) >= 4) or (words and words[0] in flat):
        return "board address carries the company name"
    if client is not None:
        title = board_title(client, feed).lower()
        if title and any(re.search(rf"\b{re.escape(w)}\b", title) for w in words[:2]):
            return f"board page is titled '{title[:60]}'"
    text = " ".join(f"{j.role} {j.description}" for j in jobs[:40]).lower()
    hits = sum(1 for w in words[:2] if re.search(rf"\b{re.escape(w)}\b", text))
    if hits:
        return "job descriptions name the company"
    return ""


def confirm(col: OtherSystemsCollector, client, company: str, feed: str) -> dict | None:
    kind, _, target = feed.partition(":")
    try:
        jobs = col.fetch_entry(client, f"{company}={feed}")
    except Exception:  # noqa: BLE001
        return None
    if not jobs:
        return None
    india = [j for j in jobs if INDIA.search(j.location or "") or not j.location]
    if not india:
        return None  # no India openings: likely a namesake abroad, and nothing to search for you
    why = belongs_to(company, feed, jobs, client)
    if not why:
        return None
    return {"kind": kind, "target": target, "feed_name": company, "jobs": len(jobs), "india": len(india),
            "india_relevant": sum(1 for j in india if RELEVANT.search(j.role)), "found_on": "careers page",
            "why_theirs": why}


def check(col: OtherSystemsCollector, entry: dict) -> dict:
    url = entry.get("careers_url") or ""
    out = {"other_checked": date.today().isoformat(), "other_candidates": []}
    with make_client(timeout=20.0) as c:
        if not allowed(c, url):
            return out
        page = fetch_page(c, url)
        if page is None:
            out["other_note"] = "careers page did not load"
            return out
        html, final = page.text, str(page.url)
        cands = candidates(final, html)
        if not cands:
            for href, text in anchors(html, final):
                if OPENINGS_TEXT.search(text) and allowed(c, href):
                    nxt = fetch_page(c, href)
                    if nxt is not None:
                        cands = candidates(str(nxt.url), nxt.text)
                    break
        out["other_candidates"] = cands
        best = None
        for feed in cands[:4]:
            res = confirm(col, c, entry["company"], feed)
            if res and (best is None or (res["india"], res["jobs"]) > (best["india"], best["jobs"])):
                best = res
        if best:
            out["feed"] = best
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--recheck", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--revalidate", action="store_true",
                    help="re-check only the boards found before, against the India and company-name rules")
    args = ap.parse_args()

    data = json.loads(FOUND.read_text(encoding="utf-8"))
    col = OtherSystemsCollector(load_settings())
    if args.revalidate:
        revalidate(col, data, args.workers)
        return
    todo = [(k, v) for k, v in data.items()
            if v.get("mode") == "page" and v.get("careers_url") and not v.get("feed")
            and (args.recheck or not v.get("other_checked"))]
    if args.limit:
        todo = todo[: args.limit]
    print(f"checking {len(todo)} careers pages for another job system", flush=True)
    started, n, hits = time.time(), 0, 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(check, col, v): k for k, v in todo}
        for f in as_completed(futs):
            k = futs[f]
            try:
                res = f.result()
            except Exception as exc:  # noqa: BLE001
                res = {"other_checked": date.today().isoformat(), "other_note": type(exc).__name__}
            with _lock:
                v = data[k]
                feed = res.pop("feed", None)
                v.update(res)
                if feed:
                    v["feed"] = feed
                    v["mode"] = "feed"
                    hits += 1
                n += 1
                if n % 25 == 0:
                    FOUND.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
                    print(f"... {n}/{len(todo)} checked, {hits} on another job system, {time.time() - started:.0f}s", flush=True)
            if feed:
                print(f"[{n}] {v['company']}: {feed['kind']} {feed['target']} jobs={feed['jobs']} india={feed['india']} "
                      f"relevant={feed['india_relevant']}", flush=True)
    FOUND.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"done: {n} careers pages checked, {hits} now read through their job system")


def revalidate(col: OtherSystemsCollector, data: dict, workers: int) -> None:
    items = [(k, v) for k, v in data.items() if (v.get("feed") or {}).get("found_on") == "careers page"]
    print(f"re-checking {len(items)} boards found on careers pages", flush=True)

    def one(kv):
        k, v = kv
        f = v["feed"]
        with make_client(timeout=20.0) as c:
            return k, confirm(col, c, v["company"], f"{f['kind']}:{f['target']}")

    kept = dropped = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for k, res in pool.map(one, items):
            v = data[k]
            if res:
                v["feed"] = res
                kept += 1
            else:
                old = v.pop("feed")
                v["mode"] = "page"
                v["other_note"] = (f"{old['kind']} board {old['target']} not used: no India openings, or it does not "
                                   f"look like this company's own board")
                dropped += 1
                print(f"dropped {v['company']}: {old['kind']} {old['target']}", flush=True)
    FOUND.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"done: {kept} kept, {dropped} dropped (read as careers pages again)")


if __name__ == "__main__":
    main()
