"""Build the daily company list: company name + official careers portal.

Usage (from the jobhunt folder), after find_careers_pages.py:

    .venv/Scripts/python.exe tools/build_company_portals.py

Writes data/employers/company_portals.csv and .xlsx. The agent goes through
every row of this list on every run:

  job feed       the portal runs on Workday, Greenhouse, Lever, Ashby or
                 SmartRecruiters, so the agent reads that system directly
                 (exact titles, locations, dates, and it can verify openings)
  careers page   the agent opens the careers page and its "all openings" page
                 and keeps analyst-type job links
  not readable   no website or careers page was found, or robots.txt asks
                 automated readers to stay away; listed so you can check by hand

It also creates or updates data/employers/my_careers_links.xlsx: every "not
readable" company with an empty "Your careers link" column. Links you type
there are kept on every rebuild, and the agent reads them on its next run.
"""

from __future__ import annotations

import csv
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.employers import norm  # noqa: E402
from core.portals import KIND_LABEL, MY_LINK_COL, MY_LINKS_SHEET  # noqa: E402
from tools.find_careers_pages import watch_list  # noqa: E402

DIR = ROOT / "data" / "employers"
MY_LINKS = DIR / "my_careers_links.xlsx"
MY_COLUMNS = ["Company", MY_LINK_COL, "Why the agent cannot read it now", "Website found", "No. on daily list",
              "BA/DA/BI-type postings in sheets"]
FOUND = DIR / "careers_pages.json"
SHEET = DIR / "sheet_companies.json"

COLUMNS = ["No.", "Company", "Careers portal", "How the agent reads it", "Agent feed", "Official website",
           "Website found via", "Other job system seen", "Analyst-type jobs on page at check", "Sample jobs at check",
           "Priority rank", "BA/DA/BI-type postings in sheets", "Last checked", "Note"]


# Rows the automatic search got wrong, checked by hand on 2026-10-23. A
# portal of "" marks the row "not readable" so it lands in my_careers_links.xlsx.
CORRECTIONS = {
    "BDO India": ("https://www.bdo.in/en-gb/careers", "matched bdo.com (BDO USA) before; corrected to BDO India's own site"),
    "TMF Group": ("https://www.tmf-group.com/en/careers/", "matched Tata Capital's careers page before; corrected"),
    "Gallagher": ("", "careers.gallagher.com is Gallagher Group (New Zealand), and Arthur J. Gallagher's own "
                      "iCIMS board lists no India jobs; add the India careers link by hand if you want it"),
}


def _feed(f: dict | None) -> str:
    return f"{f['kind']}:{f['target']}" if f else ""


def build(top: int = 2000) -> dict:
    found = json.loads(FOUND.read_text(encoding="utf-8")) if FOUND.exists() else {}
    sheet = {c["key"]: c for c in json.loads(SHEET.read_text(encoding="utf-8"))["companies"]}
    rows = []
    for i, e in enumerate(watch_list(top), 1):
        r = found.get(e["key"], {})
        mode = r.get("mode", "")
        feed = _feed(r.get("feed"))
        # A researched priority-list feed counts too.
        if not feed and e.get("feed") and not e["feed"].startswith("amazon"):
            feed = e["feed"]
        if feed:
            how = "job feed"
        elif mode == "page":
            how = "careers page"
        elif mode == "blocked by robots.txt":
            how = "not readable (robots.txt)"
        elif mode in ("no website", "no careers page"):
            how = f"not readable ({mode})"
        elif not r:
            how = "not checked yet"
        else:
            how = f"not readable ({mode or 'error'})"
        portal = r.get("careers_url") or ""
        if how == "job feed" and not portal and feed:
            target = feed.split(":", 1)[1]
            portal = target if target.startswith("http") else ""
        rows.append({
            "No.": i,
            "Company": e["company"],
            "Careers portal": portal,
            "How the agent reads it": how,
            "Agent feed": feed,
            "Official website": r.get("website", ""),
            "Website found via": r.get("website_source", ""),
            "Other job system seen": (KIND_LABEL.get(feed.split(":", 1)[0], "") + " (read directly)"
                                      if feed and feed.split(":", 1)[0] not in ("workday", "greenhouse", "lever", "ashby", "smartrecruiters")
                                      else ", ".join(r.get("other_ats") or [])),
            "Analyst-type jobs on page at check": r.get("jobs_on_page", "") if how == "careers page" else "",
            "Sample jobs at check": "; ".join(r.get("sample_jobs") or [])[:300] if how == "careers page" else "",
            "Priority rank": e["priority_rank"] or "",
            "BA/DA/BI-type postings in sheets": (sheet.get(e["key"]) or {}).get("target_postings", ""),
            "Last checked": r.get("checked", ""),
            "Note": r.get("note", ""),
        })
        fix = CORRECTIONS.get(e["company"])
        if fix:
            portal, why = fix
            rows[-1].update({"Careers portal": portal, "Agent feed": "",
                             "How the agent reads it": "careers page" if portal else "not readable (website doubtful)",
                             "Official website": portal.split("/en")[0] if portal else "",
                             "Website found via": "corrected by hand", "Other job system seen": "",
                             "Analyst-type jobs on page at check": "", "Sample jobs at check": "", "Note": why})

    # Text copied from websites can carry long dashes; the files use plain hyphens.
    for r in rows:
        for k, v in r.items():
            if isinstance(v, str):
                r[k] = v.replace("–", "-").replace("—", "-")
    DIR.mkdir(parents=True, exist_ok=True)
    with (DIR / "company_portals.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)

    how = Counter(r["How the agent reads it"] for r in rows)
    summary = {
        "built": date.today().isoformat(),
        "companies": len(rows),
        "read_daily": how["job feed"] + how["careers page"],
        "by_method": dict(how),
        "feeds_by_kind": dict(Counter(r["Agent feed"].split(":", 1)[0] for r in rows if r["Agent feed"])),
        "careers_pages_showing_analyst_jobs_at_check": sum(1 for r in rows if r["Analyst-type jobs on page at check"]),
        "other_job_systems": dict(Counter(x.strip() for r in rows for x in r["Other job system seen"].split(",")
                                          if x.strip() and "read directly" not in x)),
    }
    (DIR / "company_portals_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")

    wb = Workbook()
    ws = wb.active
    ws.title = "Company portals"
    ws.append(COLUMNS)
    for r in rows:
        ws.append([r[c] for c in COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    widths = {"Company": 32, "Careers portal": 55, "How the agent reads it": 24, "Agent feed": 45,
              "Official website": 35, "Sample jobs at check": 50, "Note": 40, "Other job system seen": 22}
    for i, c in enumerate(COLUMNS, 1):
        ws.column_dimensions[get_column_letter(i)].width = widths.get(c, 13)
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    m = wb.create_sheet("Method")
    for line in f"""Daily company list, built {summary['built']}

{summary['companies']} companies: all {sum(1 for r in rows if r['Priority rank'])} priority employers, then the companies
from your job-market sheets with the most BA/DA/BI-type postings (recruitment agencies left out).

How the official careers portal was found
  Priority employers: the careers portal recorded during the research.
  Others: the official website listed on Wikidata, otherwise a common address (company.com, .in, .co.in)
  accepted only when the page itself names the company; then the Careers / Jobs link on the homepage,
  or the usual /careers address. robots.txt is respected; LinkedIn and Naukri are never opened.

How the agent reads each row, every run
  job feed: {how['job feed']} companies. The portal runs on a job system the agent reads directly (Workday,
    Greenhouse, Lever, Ashby, SmartRecruiters, Oracle Recruiting, SuccessFactors, Phenom, iCIMS, Zoho Recruit,
    Keka, Workable, BambooHR, Breezy, Jobvite, Teamtailor or Freshteam), so titles, locations and dates come
    straight from the employer and each opening can be verified.
    By system: {summary['feeds_by_kind']}
  careers page: {how['careers page']} companies. The agent opens the careers page and its "all openings" page and
    keeps links that name an analyst-type role. Pages that build their job list with JavaScript, or hide it behind
    a search form, may show nothing; their jobs reach you only through the other sources.
  not readable: {sum(v for k, v in how.items() if k.startswith('not'))} companies (no website or careers page found, the
    site shows a bot check, or robots.txt asks automated readers to stay away). Bot checks are never bypassed.
    Add a careers link for any of them in my_careers_links.xlsx and the next run reads it.

Other job systems seen on careers pages that the agent cannot read (they refuse automated readers or need a
login, e.g. Eightfold, Darwinbox, Taleo, TurboHire): {summary['other_job_systems']}

Refresh (monthly is enough)
  .\\jobhunt.bat refresh-companies
""".splitlines():
        m.append([line])
    m.column_dimensions["A"].width = 120
    wb.save(DIR / "company_portals.xlsx")
    summary["my_links"] = write_my_links(rows)
    (DIR / "company_portals_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def write_my_links(rows: list[dict]) -> str:
    """Create or refresh my_careers_links.xlsx, keeping every link already typed in."""
    from core.portals import load_my_links

    kept = {}
    if MY_LINKS.exists():
        try:
            from openpyxl import load_workbook

            wb0 = load_workbook(MY_LINKS, read_only=True, data_only=True)
            ws0 = wb0[MY_LINKS_SHEET] if MY_LINKS_SHEET in wb0.sheetnames else wb0.worksheets[0]
            it = ws0.iter_rows(values_only=True)
            head = [str(h or "") for h in next(it, [])]
            for vals in it:
                rec = {h: ("" if v is None else str(v)) for h, v in zip(head, vals)}
                if rec.get("Company"):
                    kept[norm(rec["Company"])] = rec
            wb0.close()
        except Exception as exc:  # noqa: BLE001
            return f"not updated: could not read the existing file ({type(exc).__name__}); close it in Excel and rebuild"
    linked = {k for k, v in kept.items() if v.get(MY_LINK_COL)}
    out = []
    seen = set()
    for r in rows:
        k = norm(r["Company"])
        if not r["How the agent reads it"].startswith("not") and k not in linked:
            continue
        prev = kept.get(k, {})
        out.append({"Company": r["Company"], MY_LINK_COL: prev.get(MY_LINK_COL, ""),
                    "Why the agent cannot read it now": r["How the agent reads it"].replace("not readable (", "").rstrip(")")
                    if r["How the agent reads it"].startswith("not") else "read through your link",
                    "Website found": r["Official website"], "No. on daily list": r["No."],
                    "BA/DA/BI-type postings in sheets": r["BA/DA/BI-type postings in sheets"]})
        seen.add(k)
    # Companies you added yourself at the bottom stay, with their links.
    for k, rec in kept.items():
        if k not in seen and rec.get(MY_LINK_COL):
            out.append({c: rec.get(c, "") for c in MY_COLUMNS} | {"Why the agent cannot read it now": "added by you"})
    wb = Workbook()
    ws = wb.active
    ws.title = MY_LINKS_SHEET
    ws.append(MY_COLUMNS)
    for r in out:
        ws.append([r.get(c, "") for c in MY_COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F3A5F")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    ws["B1"].fill = PatternFill("solid", fgColor="137333")
    for col, w in zip("ABCDEF", (36, 60, 30, 40, 12, 14)):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "C2"
    ws.auto_filter.ref = ws.dimensions
    help_ws = wb.create_sheet("How to use")
    for line in [
        "Your careers links",
        "",
        "These companies are on the daily list, but the agent could not find or read their careers page by itself.",
        f"Paste a careers link into the green column '{MY_LINK_COL}' for any company you care about, save, and close the file.",
        "The next run reads it: through the company's job system when the link belongs to one (Workday, Greenhouse, Lever,",
        "Ashby, SmartRecruiters, Oracle, SuccessFactors, Phenom, iCIMS, Zoho Recruit, Keka, Workable, BambooHR, Breezy,",
        "Jobvite, Teamtailor, Freshteam), otherwise by opening the page and picking out analyst-type job links.",
        "",
        "You can also add new companies in empty rows at the bottom: company name in column A, link in column B.",
        "LinkedIn and Naukri links are ignored (the agent never opens those sites).",
        "Your links are kept every time the list is rebuilt. Check they were picked up with: .\\jobhunt.bat doctor",
    ]:
        help_ws.append([line])
    help_ws.column_dimensions["A"].width = 120
    try:
        wb.save(MY_LINKS)
    except PermissionError:
        return "not updated: the file is open in Excel; close it and rebuild"
    n = len(load_my_links(MY_LINKS))
    return f"{len(out)} companies listed, {n} with your link"


if __name__ == "__main__":
    print(json.dumps(build(), indent=1))
