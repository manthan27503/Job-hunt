"""Read job-market spreadsheets you downloaded and list the companies in them.

Usage (from the jobhunt folder):

    .venv/Scripts/python.exe tools/import_company_sheets.py "C:/Users/asus/Downloads/Indian_Tech_Job_Market_2026_Dashboard.xlsx" "C:/Users/asus/Downloads/Entry level job analysis).xlsx"

Writes data/employers/sheet_companies.json: one entry per real company, with
how many postings it had in the sheets, which analyst-type roles, where, the
salary ranges that were posted (only where the posting showed one), and which
file it came from.

Only your local files are read. Nothing is fetched here, and links in the
sheets (many point to LinkedIn or Naukri) are never opened or copied.

Rows are dropped when the company is anonymised ("Leading Client", "Fortune
500 MNC"), is a scraping artefact, is a job title, or is your current
employer. Recruitment agencies are kept but flagged, because the vacancy is
at an unnamed client.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.employers import EmployerList, norm  # noqa: E402

OUT = ROOT / "data" / "employers" / "sheet_companies.json"
PRIORITY = ROOT / "data" / "employers" / "priority_employers.csv"

ANON = re.compile(
    r"(?i)\b(leading|reputed|renowned|top rated|fortune (india )?500|client|clients|hiring for|confidential|"
    r"mnc|organi[sz]ation|b2b|big ?4|well known|our company|one of the|cmm level|cmmi ?5|a large|"
    r"service based|product based|it major|it giant|global giant|startup in)\b"
)
JUNK = re.compile(r"(?i)skip to main content|profile booster|resume writing|view all|^n/?a$|^not available$|^-+$|^\d+$")
# A job title typed into the company column ("Data Analyst (Contract)", "Google BigQuery Expert").
TITLE_LIKE = re.compile(
    r"(?i)\b(analyst|developer|engineer|architect|scientist|specialist|freelancer?|intern|executive|"
    r"manager|consultant|lead|m/f/d)\b"
)
# Placeholders such as "IT Company" or "Software Services".
GENERIC = re.compile(
    r"(?i)^(an? |the )?(it|ites|bpo|kpo|software|tech|technology|analytics|data|fintech|edtech|saas|"
    r"product|consulting|finance|financial|healthcare|e-?commerce|manufacturing|insurance|banking)"
    r"( (services?|solutions?|company|companies|firm|industry|sector|organisation|organization|startup))*$"
)
STAFFING = re.compile(
    r"(?i)\b(staffing|recruit\w*|placements?|manpower|hr (services|solutions|consultants?|consulting)|"
    r"talent (corner|solutions|acquisition|toppers|socio|leads|monitor|smart|drive)|executive search|"
    r"headhunt\w*|hiring\w*|iit ?jobs|careernet|job ?seeker|career (services|patronage))\b"
)
BLOCKED = re.compile(r"(?i)predis")

# Roles the agent looks for. Data scientist and engineer postings still count
# as a sign the company hires in data, but not as a target role.
TARGET_A = {"Data Analyst", "Business Analyst"}
TARGET_TITLE = re.compile(
    r"(?i)\b(business analyst|data analyst|analytics|analyst|business intelligence|\bbi\b|insights?|mis\b|"
    r"reporting|decision scien\w+|data visuali[sz]ation|strategy|consultant)\b"
)
NOT_TARGET = re.compile(r"(?i)\b(engineer|developer|architect|scientist|devops|sre|etl)\b")


def _rows(path: Path, sheet: str):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if sheet not in wb.sheetnames:
        return
    it = wb[sheet].iter_rows(values_only=True)
    head = next(it, None)
    if not head:
        return
    for r in it:
        yield dict(zip(head, r))


def _min_years(text) -> float | None:
    if text is None:
        return None
    s = str(text)
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*(?:-|to|\+)", s)
    if m:
        return float(m.group(1))
    m = re.match(r"\s*(\d+(?:\.\d+)?)\s*$", s)
    return float(m.group(1)) if m else None


def _lpa(v, rupees: bool) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x <= 0:
        return None
    x = x / 100000 if rupees else x
    return round(x, 2) if 0.5 <= x <= 200 else None


def _clean(name) -> str:
    s = re.sub(r"\s+", " ", str(name or "")).strip(" .,-")
    return s


class Acc:
    def __init__(self):
        self.names = Counter()
        self.total = 0
        self.target = 0
        self.entry_target = 0
        self.roles = Counter()
        self.cities = Counter()
        self.sal = []          # (lo, hi) of target-role postings that showed pay
        self.sal_entry = []    # same, entry level only
        self.rating = []
        self.files = Counter()
        self.portals = Counter()


def collect(paths: list[Path]) -> dict[str, Acc]:
    acc: dict[str, Acc] = defaultdict(Acc)
    for path in paths:
        label = path.name
        # Layout 1: "Raw Data" sheet (naukri.com snapshot dashboard)
        for r in _rows(path, "Raw Data"):
            name = _clean(r.get("company_name"))
            if not name:
                continue
            title = _clean(r.get("job_title"))
            role_cat = r.get("role_category") or ""
            target = role_cat in TARGET_A or (bool(TARGET_TITLE.search(title)) and not NOT_TARGET.search(title))
            mn = _min_years(r.get("experience_raw"))
            entry = mn is not None and mn <= 1
            lo, hi = _lpa(r.get("salary_min_lpa"), False), _lpa(r.get("salary_max_lpa"), False)
            city = _clean(r.get("city"))
            yield_row(acc, name, title, target, entry, lo, hi, city, r.get("company_rating"), label, "Naukri snapshot")
        # Layout 2: "Fact_Table" sheet (entry-level job analysis)
        for r in _rows(path, "Fact_Table"):
            name = _clean(r.get("Company_Name"))
            if not name:
                continue
            title = _clean(r.get("Job_Title"))
            target = bool(title) and bool(TARGET_TITLE.search(title)) and not NOT_TARGET.search(title)
            exp = str(r.get("Min. Experience Required") or "")
            entry = exp in ("0-1", "1-3")
            lo = _lpa(r.get("Salary _offered_min"), True)
            hi = _lpa(r.get("Salary_offered_max"), True)
            loc = _clean(r.get("Job Location"))
            city = loc.split(",")[0].strip() if loc else ""
            yield_row(acc, name, title, target, entry, lo, hi, city, None, label, _clean(r.get("Source_Portal")) or "unknown portal")
    return acc


def yield_row(acc, name, title, target, entry, lo, hi, city, rating, label, portal):
    a = acc[name]
    a.names[name] += 1
    a.total += 1
    a.files[label] += 1
    a.portals[portal] += 1
    if city and city.lower() not in ("not available", "remote", "india"):
        a.cities[city.title() if city.isupper() else city] += 1
    if isinstance(rating, (int, float)) and 0 < rating <= 5:
        a.rating.append(float(rating))
    if target:
        a.target += 1
        if title:
            a.roles[title.title() if title.isupper() else title] += 1
        if lo and hi and hi >= lo:
            a.sal.append((lo, hi))
            if entry:
                a.sal_entry.append((lo, hi))
        if entry:
            a.entry_target += 1


def reject_reason(name: str, titles_seen: set[str]) -> str:
    if BLOCKED.search(name):
        return "your current employer"
    if len(name) > 70 or JUNK.search(name):
        return "not a company name"
    if name.lower() in titles_seen or TITLE_LIKE.search(name):
        return "a job title, not a company"
    if GENERIC.match(name):
        return "not a company name"
    if ANON.search(name):
        return "anonymised"
    return ""


def _range(pairs):
    if not pairs:
        return None
    mids = [(lo + hi) / 2 for lo, hi in pairs]
    return {
        "n": len(pairs),
        "min": round(min(lo for lo, _ in pairs), 1),
        "max": round(max(hi for _, hi in pairs), 1),
        "median_mid": round(statistics.median(mids), 1),
    }


def main(argv: list[str]) -> None:
    paths = [Path(p) for p in argv]
    for p in paths:
        if not p.exists():
            raise SystemExit(f"not found: {p}")
    titles_seen = set()
    for p in paths:
        for r in _rows(p, "Raw Data"):
            titles_seen.add(_clean(r.get("job_title")).lower())
        for r in _rows(p, "Fact_Table"):
            titles_seen.add(_clean(r.get("Job_Title")).lower())
    titles_seen.discard("")

    raw = collect(paths)
    priority = EmployerList.load(PRIORITY)

    # Merge spelling variants: first onto the researched list, then by normalised name.
    merged: dict[str, dict] = {}
    rejected = Counter()
    for name, a in raw.items():
        why = reject_reason(name, titles_seen)
        if why:
            rejected[why] += a.total
            continue
        hit = priority.lookup(name)
        key = f"P:{hit.name}" if hit else norm(name)
        if not key:
            rejected["not a company name"] += a.total
            continue
        m = merged.setdefault(key, {"acc": Acc(), "priority": hit})
        b = m["acc"]
        b.names.update(a.names)
        b.total += a.total
        b.target += a.target
        b.entry_target += a.entry_target
        b.roles.update(a.roles)
        b.cities.update(a.cities)
        b.sal += a.sal
        b.sal_entry += a.sal_entry
        b.rating += a.rating
        b.files.update(a.files)
        b.portals.update(a.portals)

    out = []
    for key, m in merged.items():
        b, hit = m["acc"], m["priority"]
        display = hit.name if hit else b.names.most_common(1)[0][0]
        if display.isupper() and len(display) > 5:
            display = display.title()
        out.append({
            "company": display,
            "key": norm(display),
            "variants": [n for n, _ in b.names.most_common(6)],
            "priority_rank": hit.rank if hit else None,
            "priority_feed": hit.feed if hit else "",
            "postings": b.total,
            "target_postings": b.target,
            "entry_target_postings": b.entry_target,
            "roles": b.roles.most_common(6),
            "cities": [c for c, _ in b.cities.most_common(4)],
            "salary_target": _range(b.sal),
            "salary_entry": _range(b.sal_entry),
            "rating": round(statistics.median(b.rating), 1) if b.rating else None,
            "files": dict(b.files),
            "portals": dict(b.portals),
            "staffing": bool(STAFFING.search(display)) and not hit,
        })
    out.sort(key=lambda r: (-r["target_postings"], -r["postings"], r["company"].lower()))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"files": [p.name for p in paths], "rejected_rows": dict(rejected), "companies": out},
                              indent=1, ensure_ascii=False), encoding="utf-8")
    with_target = [r for r in out if r["target_postings"]]
    print(f"companies kept: {len(out)} (with BA/DA/BI-type postings: {len(with_target)}, "
          f"already on the priority list: {sum(1 for r in out if r['priority_rank'])}, "
          f"recruitment agencies flagged: {sum(1 for r in out if r['staffing'])})")
    print("rows dropped:", dict(rejected))
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main(sys.argv[1:])
