"""Careers links: which job system a link belongs to, and your own links.

feed_from_url() turns a careers or posting link into the agent's feed form,
"kind:target", for every job system the agent can read directly:

  workday, greenhouse, lever, ashby, smartrecruiters   (their own collectors)
  oracle, successfactors, phenom, icims, zoho, keka, workable, bamboohr,
  breezy, jobvite, teamtailor, freshteam               (collectors/other_systems.py)

A link it does not recognise is read as a plain careers page.

Your own links live in data/employers/my_careers_links.xlsx. Put a careers
link next to any company (or add a new row at the bottom) and the next run
reads it: through its job system when the link belongs to one, otherwise as
a careers page. LinkedIn and Naukri links are ignored, as everywhere else.
"""

from __future__ import annotations

import csv
import re
from pathlib import Path

from collectors.base import is_no_fetch
from core.employers import norm

OTHER_KINDS = ("oracle", "successfactors", "phenom", "icims", "zoho", "keka", "workable", "bamboohr",
               "breezy", "jobvite", "teamtailor", "freshteam")
KIND_LABEL = {
    "workday": "Workday", "greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby",
    "smartrecruiters": "SmartRecruiters", "oracle": "Oracle Recruiting", "successfactors": "SAP SuccessFactors",
    "phenom": "Phenom", "icims": "iCIMS", "zoho": "Zoho Recruit", "keka": "Keka", "workable": "Workable",
    "bamboohr": "BambooHR", "breezy": "Breezy HR", "jobvite": "Jobvite", "teamtailor": "Teamtailor",
    "freshteam": "Freshteam",
}

MY_LINKS_SHEET = "Your links"
MY_LINK_COL = "Your careers link"

_SKIP_SUB = {"www", "app", "api", "assets", "cdn", "static", "help", "support", "blog", "cookie-policy-scripts"}

_PATTERNS = [
    ("workday", re.compile(r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)", re.I)),
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:-api)?\.greenhouse\.io/(?:embed/job_board(?:/js)?\?for=|v1/boards/)?([\w-]+)", re.I)),
    ("lever", re.compile(r"jobs\.lever\.co/([\w-]+)", re.I)),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([\w.%-]+)", re.I)),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([\w-]+)", re.I)),
    ("oracle", re.compile(r"https?://([\w.-]+\.oraclecloud\.com)(?::443)?/hcmUI/CandidateExperience/[a-z]{2}(?:-[A-Za-z]{2})?/sites/([\w-]+)", re.I)),
    ("zoho", re.compile(r"https?://([\w-]+)\.zohorecruit\.(in|com|eu|com\.au)(?:/jobs/([\w-]+))?", re.I)),
    ("keka", re.compile(r"https?://([\w-]+)\.keka\.com/careers", re.I)),
    ("workable", re.compile(r"apply\.workable\.com/([\w-]+)", re.I)),
    ("icims", re.compile(r"https?://([\w-]+)\.icims\.com/jobs", re.I)),
    ("bamboohr", re.compile(r"https?://([\w-]+)\.bamboohr\.com/(?:careers|jobs)", re.I)),
    ("breezy", re.compile(r"https?://([\w-]+)\.breezy\.hr", re.I)),
    ("jobvite", re.compile(r"https?://jobs\.jobvite\.com/([\w-]+)", re.I)),
    ("teamtailor", re.compile(r"https?://([\w-]+)\.teamtailor\.com", re.I)),
    ("freshteam", re.compile(r"https?://([\w-]+)\.freshteam\.com", re.I)),
]
_SKIP_SLUG = {"embed", "v1", "boards", "jobs", "api", "j", "common", "careers", "static"}


def feed_from_text(text: str) -> list[str]:
    """Every job-system feed linked anywhere in a page or link, in order."""
    out: list[str] = []
    for kind, rx in _PATTERNS:
        for m in rx.finditer(text or ""):
            f = _feed(kind, m)
            if f and f not in out:
                out.append(f)
    return out


def feed_from_url(url: str) -> str:
    """'kind:target' for a link on a job system the agent reads, else ""."""
    found = feed_from_text(url)
    return found[0] if found else ""


def _feed(kind: str, m: re.Match) -> str:
    if kind == "workday":
        return f"workday:https://{m.group(1).lower()}.{m.group(2).lower()}.myworkdayjobs.com/{m.group(3)}"
    if kind == "oracle":
        return f"oracle:https://{m.group(1).lower()}/hcmUI/CandidateExperience/en/sites/{m.group(2)}"
    if kind == "zoho":
        sub, tld, page = m.group(1).lower(), m.group(2).lower(), m.group(3) or "Careers"
        return "" if sub in _SKIP_SUB else f"zoho:https://{sub}.zohorecruit.{tld}/jobs/{page}"
    if kind == "keka":
        sub = m.group(1).lower()
        return "" if sub in _SKIP_SUB else f"keka:https://{sub}.keka.com/careers/"
    if kind == "icims":
        sub = m.group(1).lower()
        return "" if sub in _SKIP_SUB else f"icims:https://{sub}.icims.com"
    if kind in ("bamboohr", "breezy", "teamtailor", "freshteam"):
        sub = m.group(1).lower()
        return "" if sub in _SKIP_SUB else f"{kind}:{sub}"
    slug = m.group(1)
    if slug.lower() in _SKIP_SLUG:
        return ""
    return f"{kind}:{slug if kind in ('smartrecruiters', 'ashby') else slug.lower()}"


# -- your own links ---------------------------------------------------------------------


def load_my_links(path) -> dict[str, dict]:
    """{normalised company: {"company", "url", "note"}} from my_careers_links.xlsx (or .csv)."""
    path = Path(path) if path else None
    if not path or not path.exists():
        return {}
    rows: list[dict] = []
    try:
        if path.suffix.lower() == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        else:
            from openpyxl import load_workbook

            wb = load_workbook(path, read_only=True, data_only=True)
            ws = wb[MY_LINKS_SHEET] if MY_LINKS_SHEET in wb.sheetnames else wb.worksheets[0]
            it = ws.iter_rows(values_only=True)
            head = [str(h or "").strip() for h in next(it, [])]
            for vals in it:
                rows.append({h: ("" if v is None else str(v).strip()) for h, v in zip(head, vals)})
            wb.close()
    except Exception:  # noqa: BLE001 - an open or damaged file must not stop a run
        return {}
    out: dict[str, dict] = {}
    for r in rows:
        company, url = (r.get("Company") or "").strip(), (r.get(MY_LINK_COL) or "").strip()
        if not company or not url:
            continue
        if not url.lower().startswith("http"):
            url = "https://" + url
        note = "LinkedIn and Naukri links are never opened; add the company's own careers link" if is_no_fetch(url) else ""
        out[norm(company) or company.lower()] = {"company": company, "url": url, "note": note}
    return out


_memo: dict = {}


def merged_portal_rows(settings) -> list[dict]:
    """The daily company list with your own links applied (and your extra companies added)."""
    from core.employers import load_portal_rows

    p1 = getattr(settings, "company_portals_file", None)
    p2 = getattr(settings, "my_careers_links_file", None)
    stamp = tuple((str(p), Path(p).stat().st_mtime if p and Path(p).exists() else 0) for p in (p1, p2))
    if _memo.get("stamp") == stamp:
        return [dict(r) for r in _memo["rows"]]
    rows = load_portal_rows(p1)
    mine = load_my_links(p2)
    by_key = {norm(r.get("Company", "")): r for r in rows}
    for k, link in mine.items():
        if link["note"]:
            continue
        r = by_key.get(k)
        if r is None:
            r = {"No.": str(len(rows) + 1), "Company": link["company"], "Official website": "",
                 "Priority rank": "", "Note": ""}
            rows.append(r)
            by_key[k] = r
        feed = feed_from_url(link["url"])
        r.update({"Careers portal": link["url"], "Agent feed": feed,
                  "How the agent reads it": "job feed" if feed else "careers page",
                  "Website found via": "your link (my_careers_links.xlsx)",
                  "Note": "careers link added by you"})
    _memo.update(stamp=stamp, rows=rows)
    return [dict(r) for r in rows]


def my_link_problems(settings) -> list[str]:
    mine = load_my_links(getattr(settings, "my_careers_links_file", None))
    return [f"{v['company']}: {v['note']}" for v in mine.values() if v["note"]]
