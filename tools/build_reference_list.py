"""Build the reference company list the agent reads every run.

Usage (from the jobhunt folder), after import_company_sheets.py and find_company_feeds.py:

    .venv/Scripts/python.exe tools/build_reference_list.py

Writes to data/employers/:
  reference_companies.csv    every company from your sheets, ranked, one row each
  reference_companies.xlsx   the same, plus "Searched daily" and "Method" sheets
  reference_summary.json     counts

The agent searches every company here that has a confirmed public job feed,
every day, and uses the whole list to recognise employers in the report.
Companies already on the researched priority list keep their priority-list
entry; here they are only marked with their rank.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.employers import EmployerList  # noqa: E402

DIR = ROOT / "data" / "employers"
SHEET = DIR / "sheet_companies.json"
FEEDS = DIR / "feed_discovery.json"
PRIORITY = DIR / "priority_employers.csv"

FILE_LABEL = {
    "Indian_Tech_Job_Market_2026_Dashboard.xlsx": "Indian Tech Job Market 2026 (Naukri snapshot of 10 Jun 2025)",
    "Entry level job analysis).xlsx": "Entry level job analysis (Indeed, Naukri, Wellfound, Shine, Foundit and other listings)",
}

COLUMNS = [
    "Ref rank", "Company", "On priority list", "Agent feed", "Check every (days)", "Feed confirmed as",
    "India openings in feed at check", "Analyst-type India openings at check",
    "BA/DA/BI-type postings in sheets", "Entry-level postings of these", "All postings in sheets",
    "Roles seen", "Cities", "Posted pay for these roles (LPA)", "Posted entry-level pay (LPA)",
    "Company rating (Naukri snapshot)", "Seen in", "Recruitment agency", "Feed check", "Name variants", "Label",
]


def _pay(r: dict | None) -> str:
    if not r:
        return ""
    lo, hi = r["min"], r["max"]
    span = f"{lo:g}" if lo == hi else f"{lo:g} to {hi:g}"
    return f"{span} (median midpoint {r['median_mid']:g}, {r['n']} posting{'s' if r['n'] != 1 else ''})"


def _feed_value(f: dict) -> str:
    return f"{f['kind']}:{f['target']}"


def _best(found: list[dict]) -> dict | None:
    if not found:
        return None
    return max(found, key=lambda f: (f.get("india_relevant") or 0, f.get("india") or 0, f["kind"] != "smartrecruiters"))


def _check_text(c: dict, res: dict | None, wd_min: int) -> str:
    if c.get("priority_rank"):
        return "Researched on the priority list; its feed (if any) is listed there"
    if c.get("staffing"):
        return "Not checked: recruitment agency, hires for unnamed clients"
    if not res:
        return "Not checked yet"
    when = res.get("checked", "")
    if res.get("found"):
        return f"Confirmed on {when}: the feed names this company and lists India openings"
    bits = []
    if res.get("no_india"):
        names = ", ".join(f"{x['kind']} ({x['feed_name']})" for x in res["no_india"])
        bits.append(f"feed found but no India openings on {when}, so not searched: {names}")
    if res.get("partial"):
        bits.append("; ".join(res["partial"]))
    tried = ", ".join(res.get("tried") or [])
    if not bits:
        bits.append(f"no public feed found on {when} (tried {tried})")
    if "workday" not in (res.get("tried") or []):
        bits.append(f"Workday not tried (fewer than {wd_min} postings in the sheets)")
    return "; ".join(bits)[:400]


def build(wd_min: int = 2) -> dict:
    data = json.loads(SHEET.read_text(encoding="utf-8"))
    companies = data["companies"]
    feeds = json.loads(FEEDS.read_text(encoding="utf-8")) if FEEDS.exists() else {}
    priority = EmployerList.load(PRIORITY)

    rows = []
    for c in companies:
        res = feeds.get(c["key"])
        hit = priority.lookup(c["company"]) if c.get("priority_rank") else None
        best = None if hit else _best((res or {}).get("found") or [])
        roles = "; ".join(f"{r} ({n})" for r, n in c["roles"][:4])
        label_bits = [f"{c['target_postings']} BA/DA/BI-type posting{'s' if c['target_postings'] != 1 else ''} in your sheets"]
        if c["salary_target"]:
            r = c["salary_target"]
            label_bits.append(f"posted pay {r['min']:g} to {r['max']:g} LPA" if r["min"] != r["max"] else f"posted pay {r['min']:g} LPA")
        rows.append({
            "Company": c["company"],
            "On priority list": f"#{hit.rank} ({hit.tier})" if hit else "",
            "Agent feed": _feed_value(best) if best else "",
            "Check every (days)": 1 if best else "",
            "Feed confirmed as": best["feed_name"] if best else "",
            "India openings in feed at check": best.get("india") if best else "",
            "Analyst-type India openings at check": best.get("india_relevant") if best else "",
            "BA/DA/BI-type postings in sheets": c["target_postings"],
            "Entry-level postings of these": c["entry_target_postings"],
            "All postings in sheets": c["postings"],
            "Roles seen": roles,
            "Cities": ", ".join(c["cities"][:4]),
            "Posted pay for these roles (LPA)": _pay(c["salary_target"]),
            "Posted entry-level pay (LPA)": _pay(c["salary_entry"]),
            "Company rating (Naukri snapshot)": c["rating"] if c["rating"] is not None else "",
            "Seen in": " | ".join(FILE_LABEL.get(f, f) + f" ({n})" for f, n in c["files"].items()),
            "Recruitment agency": "Yes" if c.get("staffing") else "",
            "Feed check": _check_text(c, res, wd_min),
            "Name variants": "; ".join(v for v in c["variants"] if v != c["company"]),
            "Label": "; ".join(label_bits),
        })

    rows.sort(key=lambda r: (
        not r["Agent feed"], -int(r["BA/DA/BI-type postings in sheets"]), -int(r["Entry-level postings of these"]),
        -int(r["All postings in sheets"]), r["Company"].lower()))
    for i, r in enumerate(rows, 1):
        r["Ref rank"] = i
        for k, v in r.items():
            if isinstance(v, str):
                v = v.replace("–", "-").replace("—", "-")
                # Job titles sometimes name the site in text ("Naukri.com-Noida"); no site links are kept.
                r[k] = re.sub(r"(?i)\b(naukri|linkedin)\.com\b", r"\1", v)

    DIR.mkdir(parents=True, exist_ok=True)
    with (DIR / "reference_companies.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in COLUMNS})

    fed = [r for r in rows if r["Agent feed"]]
    kinds: dict[str, int] = {}
    for r in fed:
        k = r["Agent feed"].split(":", 1)[0]
        kinds[k] = kinds.get(k, 0) + 1
    summary = {
        "built": date.today().isoformat(),
        "sheets": [FILE_LABEL.get(x, x) for x in data["files"]],
        "rows_dropped_from_sheets": data.get("rejected_rows", {}),
        "companies": len(rows),
        "with_ba_da_bi_postings": sum(1 for r in rows if r["BA/DA/BI-type postings in sheets"]),
        "with_entry_level_postings": sum(1 for r in rows if r["Entry-level postings of these"]),
        "on_priority_list": sum(1 for r in rows if r["On priority list"]),
        "recruitment_agencies": sum(1 for r in rows if r["Recruitment agency"]),
        "feed_checked": sum(1 for c in companies if c["key"] in feeds),
        "searched_daily_via_feed": len(fed),
        "feeds_by_kind": kinds,
        "feed_found_but_no_india_openings": sum(1 for v in feeds.values() if v.get("no_india") and not v.get("found")),
    }
    (DIR / "reference_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    _xlsx(rows, fed, summary)
    return summary


def _sheet(wb, title, rows, cols):
    ws = wb.create_sheet(title)
    ws.append(cols)
    for r in rows:
        ws.append([r.get(c, "") for c in cols])
    head = PatternFill("solid", fgColor="1F3A5F")
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = head
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    widths = {"Company": 32, "Agent feed": 40, "Roles seen": 40, "Seen in": 40, "Feed check": 50, "Name variants": 30,
              "Posted pay for these roles (LPA)": 30, "Posted entry-level pay (LPA)": 30, "Cities": 28, "Label": 40}
    for i, c in enumerate(cols, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(c, 14)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    return ws


def _xlsx(rows, fed, summary):
    wb = Workbook()
    wb.remove(wb.active)
    _sheet(wb, "Searched daily", fed, COLUMNS[:-1])
    _sheet(wb, "All companies", rows, COLUMNS[:-1])
    ws = wb.create_sheet("Method")
    text = f"""Reference companies, built {summary['built']}

Where the companies come from
  Your two spreadsheets: {'; '.join(summary['sheets'])}.
  Only the files on your computer were read. Their links (many point to LinkedIn or Naukri) were never opened.
  Rows dropped: {', '.join(f'{k} {v}' for k, v in summary['rows_dropped_from_sheets'].items())}.
  Anonymised employers ("Leading Client", "Fortune 500 MNC") cannot be searched, so they are left out.
  Spelling variants are merged ("Tata Consultancy Services(TCS)" and "TCS" are one company).

What the counts mean
  BA/DA/BI-type postings: postings in the sheets for business, data, BI, MIS, reporting, research,
  marketing, financial or operations analyst roles and analytics consultants. Engineer, developer,
  architect and data scientist postings count only in "All postings".
  Entry-level: the posting asked for 0 or 1 year minimum (first sheet) or "0-1" / "1-3" years (second sheet).
  Posted pay: only postings that showed a range, in lakh per year. These are listing figures from the
  snapshot dates, not offers, and not checked with the employer.
  The posting counts are from the snapshot dates. They are not current vacancies.

How the agent uses this list
  A company with a confirmed public job feed (Greenhouse, Lever, Ashby, SmartRecruiters or Workday)
  is searched every day ("Agent feed", "Check every (days)" = 1).
  A feed is confirmed only when the feed itself names the company AND lists at least one opening in
  India on the check date, so a same-named company abroad is never searched by mistake.
  Companies without a feed are still used: when their jobs arrive through Jooble or the GitHub job
  sheets, the report marks them as being on your reference list.
  Being on this list never changes a job's match score, verification or recommendation.

Totals
  Companies: {summary['companies']}
  With BA/DA/BI-type postings: {summary['with_ba_da_bi_postings']}
  With entry-level postings: {summary['with_entry_level_postings']}
  Already on the priority list: {summary['on_priority_list']}
  Recruitment agencies (not searched): {summary['recruitment_agencies']}
  Checked for a public feed: {summary['feed_checked']}
  Searched daily through a confirmed feed: {summary['searched_daily_via_feed']} {summary['feeds_by_kind']}
  Feed found but no India openings on the check date: {summary['feed_found_but_no_india_openings']}

Refresh
  .venv\\Scripts\\python.exe tools\\import_company_sheets.py <your xlsx files>
  .venv\\Scripts\\python.exe tools\\find_company_feeds.py --recheck
  .venv\\Scripts\\python.exe tools\\build_reference_list.py
"""
    for line in text.splitlines():
        ws.append([line])
    ws.column_dimensions["A"].width = 120
    wb.save(DIR / "reference_companies.xlsx")


if __name__ == "__main__":
    s = build()
    print(json.dumps(s, indent=1))
