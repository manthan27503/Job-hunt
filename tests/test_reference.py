"""Reference company list from your job-market sheets: name cleaning, feed
confirmation, loading beside the priority list, daily search, report labels,
and checks on the real file."""

import csv
from datetime import date, timedelta
from pathlib import Path

import pytest

from core.employers import EmployerList, apply_rotation
from core.models import Job, RunResult
from core.report import render_markdown
from tools.find_company_feeds import same_company, slugs
from tools.import_company_sheets import reject_reason

ROOT = Path(__file__).resolve().parent.parent
REAL_REF = ROOT / "data" / "employers" / "reference_companies.csv"

PRI_HEADER = ["Rank", "Company", "Employer priority score", "Evidence confidence", "List status",
              "Hiring-frequency classification", "Agent feed", "Check every (days)", "Aliases", "Tier"]
REF_HEADER = ["Ref rank", "Company", "Agent feed", "Check every (days)", "Name variants", "Label"]


def _write(path: Path, header, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in header})
    return path


@pytest.fixture
def both(tmp_path):
    pri = _write(tmp_path / "p.csv", PRI_HEADER, [
        {"Rank": 1, "Company": "Deloitte", "Employer priority score": 75, "List status": "Verified shortlist",
         "Hiring-frequency classification": "Strong", "Tier": "Tier 1"},
        {"Rank": 2, "Company": "Mastercard", "Employer priority score": 69, "Tier": "Tier 1",
         "Agent feed": "workday:https://mastercard.wd1.myworkdayjobs.com/CorporateCareers", "Check every (days)": 1},
    ])
    ref = _write(tmp_path / "r.csv", REF_HEADER, [
        {"Ref rank": 1, "Company": "Capco", "Agent feed": "greenhouse:capco", "Check every (days)": 1,
         "Label": "35 BA/DA/BI-type postings in your sheets"},
        {"Ref rank": 2, "Company": "Synechron", "Check every (days)": 1,
         "Agent feed": "workday:https://synechron.wd1.myworkdayjobs.com/synechroncareers"},
        {"Ref rank": 3, "Company": "Crisil Limited", "Name variants": "CRISIL"},
        {"Ref rank": 4, "Company": "Deloitte Consulting"},  # already on the priority list
    ])
    return pri, ref


# --- cleaning the sheets --------------------------------------------------------

@pytest.mark.parametrize("name,why", [
    ("Leading Client", "anonymised"),
    ("Fortune 500 IT Services Company", "anonymised"),
    ("Data Analyst (Contract)", "a job title, not a company"),
    ("IT Company", "not a company name"),
    ("Services Profile Booster Application Highlighter Resume Writing Check Your Resume View All", "not a company name"),
    ("Predis.ai", "your current employer"),
    ("Crisil", ""),
    ("Tata Consultancy Services", ""),
    ("Hewlett Packard Enterprise", ""),
])
def test_sheet_names_are_cleaned(name, why):
    assert reject_reason(name, set()) == why


# --- confirming a feed belongs to the company ------------------------------------

@pytest.mark.parametrize("company,feed_name,ok", [
    ("Apex Group", "Apex Eye", False),
    ("Prudential", "PCLA Prudential (Cambodia) Life Assurance", False),
    ("Bajaj Finance", "Bajaj Auto Ltd", False),
    ("Tech Mahindra", "Tech", False),
    ("Hitachi Energy", "HITACHI ENERGY CANADA INC.", True),
    ("Mastercard", "US: Mastercard International Incor", True),
    ("Synechron", "Synechron Technologies Pvt. Ltd._INDIA Company", True),
    ("MakeMyTrip", "Make My Trip", True),
])
def test_feed_must_name_the_company(company, feed_name, ok):
    assert same_company(company, feed_name) is ok


def test_slug_guesses_are_plain_and_bounded():
    s = slugs("Bajaj Finance Limited")
    assert s[0] == "bajajfinance" and "bajaj-finance" in s and all(" " not in x for x in s)
    assert slugs("") == []


# --- loading beside the priority list ---------------------------------------------

def test_reference_loads_after_priority_and_never_duplicates_it(both):
    pri, ref = both
    emp = EmployerList.load_all(pri, ref)
    assert [e.name for e in emp.priority] == ["Deloitte", "Mastercard"]
    assert [e.name for e in emp.reference] == ["Capco", "Synechron", "Crisil Limited"]
    assert emp.lookup("Deloitte Consulting").name == "Deloitte"  # the priority entry wins
    assert emp.lookup("CRISIL").name == "Crisil Limited"
    assert emp.lookup("Capco Technologies Pvt Ltd").name == "Capco"


def test_missing_reference_file_is_harmless(both, tmp_path):
    pri, _ = both
    emp = EmployerList.load_all(pri, tmp_path / "nope.csv")
    assert len(emp) == 2 and not emp.reference


def test_reference_feeds_are_searched_every_day(settings, both):
    pri, ref = both
    emp = EmployerList.load_all(pri, ref)
    settings.enabled_collectors = ["workday", "greenhouse"]
    settings.workday_boards, settings.greenhouse_boards = [], []
    for i in range(3):
        settings.workday_boards, settings.greenhouse_boards = [], []
        apply_rotation(settings, date(2026, 10, 23) + timedelta(days=i), emp)
        assert "capco" in settings.greenhouse_boards
        assert "Synechron=https://synechron.wd1.myworkdayjobs.com/synechroncareers" in settings.workday_boards
        assert any("mastercard" in b for b in settings.workday_boards)


def test_report_marks_reference_companies_without_ranking_them(both):
    pri, ref = both
    emp = EmployerList.load_all(pri, ref)
    job = Job(company="Capco", role="Business Analyst", source="greenhouse", location="Pune, India",
              job_url="https://job-boards.greenhouse.io/capco/jobs/1", verification="open", decision="APPLY",
              eligibility="eligible", score=66)
    md = render_markdown({job.job_id: job}, RunResult(), [], emp, {"due": 3, "added": {}, "skipped": []})
    assert "**Employer:** on your reference list of companies (35 BA/DA/BI-type postings in your sheets)" in md
    assert "Reference list from your job-market sheets: 3 more companies" in md
    assert "priority employer list has 2 employers" in md
    assert job.score == 66


# --- the real file ----------------------------------------------------------------------

def _real():
    if not REAL_REF.exists():
        pytest.skip("reference list not built")
    with REAL_REF.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_real_reference_list_is_clean():
    rows = _real()
    assert len(rows) >= 1000
    assert [int(r["Ref rank"]) for r in rows] == list(range(1, len(rows) + 1))
    for r in rows:
        if r["Agent feed"]:
            assert r["Check every (days)"] == "1"
            assert int(r["India openings in feed at check"]) > 0, r["Company"]
            assert not r["On priority list"] and not r["Recruitment agency"]
            assert r["Agent feed"].split(":", 1)[0] in ("workday", "greenhouse", "lever", "ashby", "smartrecruiters")
    text = REAL_REF.read_text(encoding="utf-8-sig")
    assert "predis" not in text.lower()
    assert "linkedin.com" not in text.lower() and "naukri.com" not in text.lower()
    assert "–" not in text and "—" not in text
