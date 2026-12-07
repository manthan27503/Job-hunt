"""Build the priority employer list from tools/employer_research.py.

Reads:
  tools/employer_research.py                 the research records
  data/employers/feed_check_<date>.json      public job-feed checks (Workday, Greenhouse, ...)
  data/employers/portal_check_<date>.json    careers page checks (HTTP status)
  data/jobs.csv                              the agent's own history (read only)

Writes (data/employers/):
  priority_employers.csv    every employer, ranked, all columns
  top100.csv, top200.csv    the two views asked for
  priority_employers.xlsx   the same, plus the scoring method and sources
  research_sources.csv      every source used
  summary.json              counts for reports

Scoring (100 points), kept separate from the job-fit score the agent gives
each vacancy:
  entry-level hiring evidence 25, compensation evidence 25, role relevance 20,
  recruitment accessibility 10, graduate eligibility 10, career development 10.
Unknown evidence scores low and lowers confidence; it is never filled in.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools.employer_research import CHECKED, RECORDS, TIER1_GIANTS  # noqa: E402

_unknown_giants = TIER1_GIANTS - {r["name"] for r in RECORDS}
assert not _unknown_giants, f"TIER1_GIANTS names not in RECORDS: {_unknown_giants}"

OUT = ROOT / "data" / "employers"
FEEDS = OUT / f"feed_check_{CHECKED}.json"
PORTALS = OUT / f"portal_check_{CHECKED}.json"
JOBS = ROOT / "data" / "jobs.csv"

INDIA = re.compile(r"india|bengaluru|bangalore|mumbai|pune|hyderabad|gurgaon|gurugram|noida|delhi|chennai|kolkata|"
                   r"ahmedabad|\bIND\b|jaipur|coimbatore|kochi|mohali|indore|vadodara", re.I)
# Homepage answered but no careers page was found there.
HOMEPAGE_ONLY = {"Fragma Data Systems", "Namasys Analytics", "Polestar Analytics"}

HIRING_PTS = {"Strong": 25, "Moderate": 16, "Limited": 8, "Unknown": 0}
ELIG_PTS = {"Yes": 10, "Partly": 6, "Unknown": 3, "Unlikely": 1}
BASIS_MULT = {"F": 1.0, "O": 0.9, "FE": 0.85, "E": 0.8, "B": 0.7, "T": 0.6, "X": 0.5}
BASIS_LABEL = {"F": "fresher, reported salaries", "FE": "fresher estimate or small sample", "E": "early-career range incl. freshers",
               "O": "self-reported offers", "T": "technology-track offers", "B": "third-party guide", "X": "all levels, weak for freshers"}

COLUMNS = [
    "Rank", "Company", "Tier", "Industry", "Employer type", "Official website", "Verified official career portal",
    "Authorized ATS or application portal", "Relevant target roles", "Evidence of entry-level hiring",
    "Hiring-frequency classification", "Compensation evidence and salary range", "Salary source and verification date",
    "India locations", "Graduate eligibility", "Employer priority score", "Evidence confidence", "Sources used",
    "Last career-portal check", "Last relevant vacancy found", "Notes and unresolved uncertainties",
    # extra columns used by the agent and for transparency
    "Tier reason", "List status", "Current vacancy status", "Score breakdown", "Agent feed", "Check every (days)", "Aliases",
]


def norm(name: str) -> str:
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)", " ", s)
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\b(inc|ltd|limited|private|pvt|llp|plc|co|corp|corporation|company|the|india|global|services|"
               r"solutions|software|systems|technologies|technology|group|bank|n a)\b", " ", s)
    return " ".join(s.split())


def comp_points(sal) -> tuple[float, str]:
    if not sal:
        return 0.0, "unknown"
    mid = (sal["lo"] + sal["hi"]) / 2
    if mid >= 15:
        base = 25
    elif mid >= 12:
        base = 22
    elif mid >= 10:
        base = 19
    elif mid >= 8:
        base = 15
    elif mid >= 6:
        base = 11
    elif mid >= 4:
        base = 7
    else:
        base = 3
    return round(base * BASIS_MULT[sal["basis"]], 1), f"mid {mid:.1f} LPA x {BASIS_MULT[sal['basis']]}"


def load_feeds() -> dict[str, dict]:
    if not FEEDS.exists():
        return {}
    data = json.loads(FEEDS.read_text(encoding="utf-8-sig"))
    best: dict[str, dict] = {}
    for item in data:
        for r in item.get("results") or []:
            if r.get("kind") == "page":
                continue
            prev = best.get(item["company"])
            if r.get("ok") or prev is None:
                if prev is None or r.get("ok"):
                    best[item["company"]] = r
    return best


def load_page_checks() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if FEEDS.exists():
        for item in json.loads(FEEDS.read_text(encoding="utf-8-sig")):
            for r in item.get("results") or []:
                if r.get("kind") == "page" and r.get("ok"):
                    out[item["company"]] = {"status": r.get("status"), "final": r.get("final_url")}
    if PORTALS.exists():
        for name, url, code, final in json.loads(PORTALS.read_text(encoding="utf-8-sig")):
            if code == "feed":  # checked through its job feed instead
                continue
            prev = out.get(name)
            if prev and prev.get("status") == 200:
                continue
            out[name] = {"status": code, "final": final}
    return out


def feed_summary(r: dict | None) -> tuple[str, int]:
    """Readable result of the feed check and a count of India analyst-type openings."""
    if not r:
        return "", 0
    if not r.get("ok"):
        return f"feed did not answer ({r.get('error', '').split(' ')[0]} {r.get('error', '').split(' ')[1] if len((r.get('error') or '').split(' ')) > 1 else ''})".strip(), 0
    k = r["kind"]
    if k == "workday":
        if r.get("total_analyst_india_query") is None:
            return r.get("note") or "feed answered; India count unknown", 0
        n = r.get("total_analyst_india_query") or 0
        return f"{n} results for 'analyst India' on the employer's Workday site", n
    if k in ("greenhouse", "lever", "ashby"):
        return f"{r.get('india', 0)} India openings, {r.get('india_relevant', 0)} analyst/associate/consultant titles", r.get("india_relevant", 0)
    if k == "smartrecruiters":
        return f"{r.get('total_india', 0)} India openings, {r.get('india_relevant_first100', 0)} analyst-type titles in the first 100", r.get("india_relevant_first100", 0)
    if k == "amazon":
        return f"{r.get('hits_business_analyst_india', 0)} 'business analyst' results in India on amazon.jobs", r.get("hits_business_analyst_india", 0) or 0
    return "", 0


def load_history(records) -> dict[str, dict]:
    """Per employer: listings in the agent's history, verified-open relevant ones, latest relevant one."""
    keys = {}
    for rec in records:
        for n in [rec["name"], *rec["aliases"]]:
            keys[norm(n)] = rec["name"]
    out: dict[str, dict] = defaultdict(lambda: {"count": 0, "sheets": 0, "open": [], "latest": None})
    if not JOBS.exists():
        return out
    with JOBS.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            name = keys.get(norm(row.get("company", "")))
            if not name:
                continue
            if not INDIA.search(row.get("location") or ""):
                continue
            h = out[name]
            h["count"] += 1
            if row.get("source") == "github_sheets":
                h["sheets"] += 1
            try:
                rel = int(float(row.get("role_relevance") or 0))
            except ValueError:
                rel = 0
            if rel < 50:
                continue
            when = (row.get("posted_at") or row.get("first_seen") or "")[:10]
            item = (when, row.get("role", ""), row.get("location", ""), row.get("verification", ""), row.get("job_url", ""))
            if row.get("verification") == "open":
                h["open"].append(item)
            if h["latest"] is None or item[0] > h["latest"][0]:
                h["latest"] = item
    return out


def feed_label(feed: str) -> str:
    if not feed:
        return "None found (employer's own careers site)"
    kind, _, target = feed.partition(":")
    names = {"workday": "Workday", "greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby",
             "smartrecruiters": "SmartRecruiters", "amazon": "amazon.jobs"}
    if kind == "workday":
        return f"Workday: {target}"
    if kind == "amazon":
        return "amazon.jobs (public search)"
    url = {"greenhouse": "https://job-boards.greenhouse.io/", "lever": "https://jobs.lever.co/",
           "ashby": "https://jobs.ashbyhq.com/", "smartrecruiters": "https://jobs.smartrecruiters.com/"}[kind] + target
    return f"{names[kind]}: {url}"


def build():
    feeds = load_feeds()
    pages = load_page_checks()
    history = load_history(RECORDS)
    rows = []
    for rec in RECORDS:
        name = rec["name"]
        fr = feeds.get(rec["probe"]) if rec["feed"] else None
        feed_ok = bool(fr and fr.get("ok"))
        page = pages.get(rec["probe"]) or pages.get(name) or {}
        status = page.get("status")
        page_ok = status in (200, 202) and name not in HOMEPAGE_ONLY
        verified_portal = feed_ok or page_ok
        if feed_ok:
            portal_check = f"{CHECKED}: job feed answered"
        elif status:
            reason = {403: "site blocks automated checks", 404: "page not found", 406: "site blocks automated checks"}.get(status, "")
            portal_check = f"{CHECKED}: HTTP {status}" + (f" ({reason})" if reason else "") + (" (homepage only, no careers page found)" if name in HOMEPAGE_ONLY else "")
        elif fr and not fr.get("ok"):
            portal_check = f"{CHECKED}: feed did not answer"
        else:
            portal_check = f"{CHECKED}: {page.get('status') or 'no answer'}"
        if verified_portal:
            portal_col = rec["portal"]
        else:
            portal_col = f"Not verified: {rec['portal']}"

        h = history.get(name, {"count": 0, "sheets": 0, "open": [], "latest": None})
        feed_text, feed_n = feed_summary(fr)

        # ---- score
        hire = HIRING_PTS[rec["hiring"]]
        comp, comp_note = comp_points(rec["sal"])
        rel = rec["rel"]
        access = 10 if feed_ok else 6 if page_ok else 2
        elig = ELIG_PTS[rec["elig"]]
        dev = rec["dev"]
        score = round(hire + comp + rel + access + elig + dev)

        known = sum([
            rec["hiring"] != "Unknown",
            bool(rec["sal"]) and rec["sal"]["basis"] in ("F", "FE", "O", "E"),
            verified_portal,
            feed_ok or h["count"] > 0,
            rec["elig"] != "Unknown",
        ])
        confidence = "High" if known >= 4 else "Medium" if known >= 2 else "Low"
        shortlisted = verified_portal and rec["hiring"] in ("Strong", "Moderate")

        if h["open"]:
            latest_open = max(h["open"])
            vacancy = f"Verified open by the agent: {latest_open[1]} ({latest_open[2]}), {latest_open[0]}"
        elif feed_ok and feed_n:
            vacancy = f"Openings listed on the employer's feed ({feed_text}); not checked for fit"
        elif feed_ok:
            vacancy = f"No India analyst-type openings on the feed ({CHECKED})"
        else:
            vacancy = "Not checked (no public feed); check the careers page"
        if h["latest"]:
            w, role, loc, ver, _url = h["latest"]
            last_vac = f"{w or 'date unknown'}: {role} ({loc}){' [verified open]' if ver == 'open' else ''}"
        elif feed_ok and feed_n:
            last_vac = f"{CHECKED}: listed on the employer's feed ({feed_text})"
        else:
            last_vac = "None found"

        sal = rec["sal"]
        giant = name in TIER1_GIANTS
        if sal:
            sal_col = f"{sal['lo']:g}-{sal['hi']:g} LPA ({BASIS_LABEL[sal['basis']]}). {sal['text']}"
            sal_src = f"{sal['src']}; data date {sal['date']}; checked {CHECKED}"
        elif giant:
            sal_col = ("Not disclosed: entry-level pay for these roles is not published. Not scored (0 of 25); "
                       "the employer is in Tier 1 for its size, not for its pay")
            sal_src = "None published"
        else:
            sal_col = "Unknown: no reliable salary evidence found"
            sal_src = "None"

        # the history count is added from data/jobs.csv below, so drop hand-typed copies of it
        evidence = re.sub(r";?\s*\d+ [A-Za-z ]*?listings? in agent history( \([^)]*\))?", "", rec["hiring_ev"]).strip("; ")
        if h["count"]:
            evidence += f". Agent history: {h['count']} India listings ({h['sheets']} from GitHub job sheets)"
        notes = rec["notes"]
        if rec["elig_ev"]:
            notes = (notes + " " if notes else "") + f"Eligibility: {rec['elig_ev']}."
        if not rec["sal"]:
            notes = (notes + " " if notes else "") + ("Salary not disclosed." if giant else "Salary unknown.")
        if rec["dev"] > 3 and rec["dev_ev"]:
            notes = (notes + " " if notes else "") + f"Development: {rec['dev_ev']}."

        # how often the agent should read this employer's feed
        every = ""
        # Tier 1: large employers (named in TIER1_GIANTS) and any employer scoring 60+.
        if giant or score >= 60:
            tier = 1
            tier_reason = ("large employer, kept in Tier 1 even where pay is not published" if giant
                           else "employer score of 60 or more")
        elif shortlisted or score >= 45:
            tier = 2
            tier_reason = "verified shortlist" if shortlisted else "score of 45 or more, awaiting verification"
        else:
            tier = 3
            tier_reason = "limited evidence so far"

        # how often the agent reads this employer's feed: every day, for every tier
        # (amazon.jobs has no collector yet, so it is listed but not searched)
        if rec["feed"] and feed_ok and not rec["feed"].startswith("amazon"):
            every = 1

        sources = list(dict.fromkeys(([sal["src"].split(" ", 1)[-1]] if sal and "http" in sal["src"] else []) + rec["sources"]))
        rows.append({
            "Company": name, "Tier": f"Tier {tier}", "Tier reason": tier_reason, "Industry": rec["industry"], "Employer type": rec["etype"], "Official website": rec["website"],
            "Verified official career portal": portal_col, "Authorized ATS or application portal": feed_label(rec["feed"]) if feed_ok or not rec["feed"] else f"{feed_label(rec['feed'])} (did not answer on {CHECKED})",
            "Relevant target roles": rec["roles"], "Evidence of entry-level hiring": evidence,
            "Hiring-frequency classification": rec["hiring"], "Compensation evidence and salary range": sal_col,
            "Salary source and verification date": sal_src, "India locations": rec["locations"],
            "Graduate eligibility": rec["elig"], "Employer priority score": score, "Evidence confidence": confidence,
            "Sources used": " | ".join(sources) if sources else "See evidence column",
            "Last career-portal check": portal_check, "Last relevant vacancy found": last_vac,
            "Notes and unresolved uncertainties": notes or "",
            "List status": "Verified shortlist" if shortlisted else "Awaiting verification",
            "Current vacancy status": vacancy,
            "Score breakdown": f"hiring {hire} + pay {comp} ({comp_note}) + roles {rel} + access {access} + eligibility {elig} + development {dev}",
            "Agent feed": rec["feed"] if feed_ok else "", "Check every (days)": every,
            "Aliases": "; ".join(rec["aliases"]),
        })

    conf_rank = {"High": 0, "Medium": 1, "Low": 2}
    rows.sort(key=lambda r: (r["Tier"], r["List status"] != "Verified shortlist", -r["Employer priority score"],
                             conf_rank[r["Evidence confidence"]], r["Company"]))
    for i, r in enumerate(rows, 1):
        r["Rank"] = i
    return rows


def write(rows):
    OUT.mkdir(parents=True, exist_ok=True)

    def dump(path, subset):
        with path.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            for r in subset:
                w.writerow(r)

    dump(OUT / "priority_employers.csv", rows)
    dump(OUT / "top100.csv", rows[:100])
    dump(OUT / "top200.csv", rows[:200])

    src_rows = []
    for rec in RECORDS:
        if rec["sal"]:
            src_rows.append({"company": rec["name"], "kind": "salary", "source": rec["sal"]["src"], "data_date": rec["sal"]["date"], "checked": CHECKED})
        for s in rec["sources"]:
            src_rows.append({"company": rec["name"], "kind": "hiring evidence", "source": s, "data_date": "", "checked": CHECKED})
        if rec["feed"]:
            src_rows.append({"company": rec["name"], "kind": "job feed check", "source": feed_label(rec["feed"]), "data_date": CHECKED, "checked": CHECKED})
    for s, what in DISCOVERY_SOURCES:
        src_rows.append({"company": "(discovery)", "kind": what, "source": s, "data_date": "", "checked": CHECKED})
    with (OUT / "research_sources.csv").open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["company", "kind", "source", "data_date", "checked"])
        w.writeheader()
        w.writerows(src_rows)

    verified = [r for r in rows if r["List status"] == "Verified shortlist"]
    summary = {
        "checked": CHECKED,
        "employers": len(rows),
        "verified_shortlist": len(verified),
        "tier1": sum(r["Tier"] == "Tier 1" for r in rows),
        "tier1_pay_not_disclosed": sum(r["Tier"] == "Tier 1" and r["Compensation evidence and salary range"].startswith("Not disclosed") for r in rows),
        "tier2": sum(r["Tier"] == "Tier 2" for r in rows),
        "tier3": sum(r["Tier"] == "Tier 3" for r in rows),
        "awaiting_verification": len(rows) - len(verified),
        "career_portals_verified": sum(not r["Verified official career portal"].startswith("Not verified") for r in rows),
        "with_public_feed": sum(bool(r["Agent feed"]) for r in rows),
        "graduate_hiring_evidence": sum(r["Hiring-frequency classification"] in ("Strong", "Moderate") for r in rows),
        "hiring_strong": sum(r["Hiring-frequency classification"] == "Strong" for r in rows),
        "hiring_moderate": sum(r["Hiring-frequency classification"] == "Moderate" for r in rows),
        "hiring_limited": sum(r["Hiring-frequency classification"] == "Limited" for r in rows),
        "hiring_unknown": sum(r["Hiring-frequency classification"] == "Unknown" for r in rows),
        "useful_salary_evidence": sum(not r["Compensation evidence and salary range"].startswith(("Unknown", "Not disclosed")) and "weak for freshers" not in r["Compensation evidence and salary range"] for r in rows),
        "any_salary_evidence": sum(not r["Compensation evidence and salary range"].startswith(("Unknown", "Not disclosed")) for r in rows),
        "salary_10_lpa_or_more": sum(1 for rec in RECORDS if rec["sal"] and rec["sal"]["basis"] != "X" and (rec["sal"]["lo"] + rec["sal"]["hi"]) / 2 >= 10),
        "daily_feeds": sum(r["Check every (days)"] == 1 for r in rows),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")

    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font
    except ImportError:
        return summary
    wb = Workbook()
    for title, subset in (("Top 100", rows[:100]), ("Top 200", rows[:200])):
        ws = wb.active if title == "Top 100" else wb.create_sheet(title)
        ws.title = title
        ws.append(COLUMNS)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in subset:
            ws.append([r[c] for c in COLUMNS])
        ws.freeze_panes = "C2"
        widths = {"A": 6, "B": 30, "C": 8, "F": 28, "G": 40, "H": 40, "I": 40, "J": 60, "L": 60, "M": 50, "T": 50, "U": 60, "V": 40, "X": 60, "Y": 60}
        for col, wdt in widths.items():
            ws.column_dimensions[col].width = wdt
        for row in ws.iter_rows(min_row=2):
            for c in row:
                c.alignment = Alignment(wrap_text=False, vertical="top")
    ws = wb.create_sheet("Scoring method")
    for line in METHOD.strip().splitlines():
        ws.append([line])
    ws.column_dimensions["A"].width = 140
    ws = wb.create_sheet("Sources")
    ws.append(["company", "kind", "source", "data_date", "checked"])
    for s in src_rows:
        ws.append([s["company"], s["kind"], s["source"], s["data_date"], s["checked"]])
    wb.save(OUT / "priority_employers.xlsx")
    return summary


DISCOVERY_SOURCES = [
    ("https://jobrise.io/en/blog/mass-hiring-companies-india-2026/", "fresher hiring roundup (Feb 2026)"),
    ("https://jobrise.io/en/blog/top-paying-companies-india-2026/", "fresher pay roundup (Feb 2026, mostly SDE)"),
    ("https://www.weekday.works/post/business-analyst-salary-in-india-2026", "BA salary guide (Oct 2026)"),
    ("https://wininlifeacademy.com/blog/top-data-analytics-companies-in-india-hiring-freshers-2026-guide/", "analytics firms hiring freshers (2026)"),
    ("https://faceprep.in/for-institutions/pulse/gccs-are-the-new-campus-recruiters/", "GCC campus hiring trends"),
    ("https://taggd.in/?p=1015008", "GCC Talent Lab 2026 salary bands (indicative)"),
    ("https://www.peoplematters.in/?p=4397", "Big Four hiring plan"),
    ("data/jobs.csv", "agent history: employers seen in Jooble, ATS boards and GitHub job sheets"),
    ("GitHub job sheets in GITHUB_SHEETS (.env)", "community job trackers already read by the agent"),
]

METHOD = """
Employer priority score (100 points). This is about the employer, not about a particular vacancy.
The agent's job-fit score for each vacancy is separate and unchanged.

1. Entry-level hiring evidence (25): Strong 25, Moderate 16, Limited 8, Unknown 0.
   Strong = several recent, credible indicators of fresher, graduate or 0-2 year hiring.
   Moderate = at least one credible recent indicator. Limited = historical or indirect only.
2. Compensation evidence (25): from the midpoint of the best entry-level figure found:
   15+ LPA 25, 12-15 22, 10-12 19, 8-10 15, 6-8 11, 4-6 7, below 4 3,
   multiplied by how close the figure is to a fresher offer:
   reported fresher salaries 1.0, offer posts 0.9, fresher estimate 0.85, early-career range 0.8,
   third-party guide 0.7, technology-track offers 0.6, all-level figure 0.5. Unknown pay scores 0.
   The 10-12 LPA goal is a preference: lower-paying employers stay on the list.
3. Role relevance (20): how much of the employer's India hiring is business analyst, data analyst,
   consulting, strategy, BI or similar work (judgement from roles seen in postings and feeds).
4. Recruitment accessibility (10): public job feed the agent can read and verify 10,
   careers page answered 6, not verified 2.
5. Graduate eligibility (10): fresh graduates clearly accepted 10, partly 6, unknown 3,
   unlikely (MBA, CA or master's required, or 2+ years) 1.
6. Career development (10): 8 only where a named graduate or training programme was found,
   5 for structured fresher tracks, 3 when unknown.

Evidence confidence: High when at least 4 of these are known (hiring evidence, usable salary
figure, verified portal, feed or agent history, eligibility), Medium for 2-3, Low otherwise.

Tiers decide the order of the list (rank), then the score within a tier.
  Tier 1 = large employers named in TIER1_GIANTS (MBB and Big Four, global banks and card networks,
           big tech, top pharma, Fortune Global 500 scale GCCs, India's largest consumer tech), even when
           their entry-level pay is not published, plus any employer scoring 60 or more.
           Undisclosed pay is shown as "Not disclosed" and scores 0 of 25; it is never guessed.
  Tier 2 = other verified-shortlist employers, and unverified ones scoring 45 or more.
  Tier 3 = everything else (limited evidence so far).
Feeds: every employer with a verified public job feed is searched every day, whatever its tier.

List status: Verified shortlist = careers portal or feed verified on the check date AND hiring
evidence Strong or Moderate. Everything else is Awaiting verification and ranks after the
shortlist within its tier. A high rank never means the employer is hiring now: see Current vacancy status,
which only says "verified open" when the agent confirmed a vacancy with the employer's system.

Salary figures are self-reported or third-party estimates, never official offers.

India locations come from postings and job feeds seen during the research where available,
otherwise from general knowledge of the employer's India offices (not checked one by one).
They do not mean there is an opening in that city.
"""


if __name__ == "__main__":
    rows = build()
    summary = write(rows)
    print(json.dumps(summary, indent=1))
    for r in rows[:25]:
        print(f"{r['Rank']:>3} {r['Tier']} {r['Employer priority score']:>3} {r['Evidence confidence']:<6} {r['List status']:<22} {r['Company']}")
