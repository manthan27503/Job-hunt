"""Priority employer list: loading, matching, feed rotation, discovery, report labels,
and checks on the real list file."""

import csv
from datetime import date, timedelta
from pathlib import Path

import pytest

from core.employers import FEED_KINDS, EmployerList, apply_rotation, norm, record_discovered
from core.models import Job, RunResult
from core.report import render_html, render_markdown

ROOT = Path(__file__).resolve().parent.parent
REAL_LIST = ROOT / "data" / "employers" / "priority_employers.csv"

HEADER = ["Rank", "Company", "Employer priority score", "Evidence confidence", "List status",
          "Hiring-frequency classification", "Agent feed", "Check every (days)", "Aliases"]


def write_list(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in HEADER})
    return path


SAMPLE = [
    {"Rank": 1, "Company": "Deloitte", "Employer priority score": 75, "Evidence confidence": "High",
     "List status": "Verified shortlist", "Hiring-frequency classification": "Strong",
     "Aliases": "Deloitte USI; Deloitte India"},
    {"Rank": 2, "Company": "Mastercard", "Employer priority score": 69, "Evidence confidence": "High",
     "List status": "Verified shortlist", "Hiring-frequency classification": "Moderate",
     "Agent feed": "workday:https://mastercard.wd1.myworkdayjobs.com/CorporateCareers", "Check every (days)": 1},
    {"Rank": 3, "Company": "Novartis", "Employer priority score": 64, "Evidence confidence": "High",
     "List status": "Verified shortlist", "Hiring-frequency classification": "Strong",
     "Agent feed": "workday:https://novartis.wd3.myworkdayjobs.com/Novartis_Careers", "Check every (days)": 1},
    {"Rank": 4, "Company": "Sigmoid", "Employer priority score": 40, "Evidence confidence": "Medium",
     "List status": "Awaiting verification", "Hiring-frequency classification": "Limited",
     "Agent feed": "greenhouse:sigmoid", "Check every (days)": 3},
    {"Rank": 5, "Company": "Nagarro", "Employer priority score": 38, "Evidence confidence": "Medium",
     "List status": "Awaiting verification", "Hiring-frequency classification": "Limited",
     "Agent feed": "smartrecruiters:Nagarro1", "Check every (days)": 3},
    {"Rank": 6, "Company": "Amazon", "Employer priority score": 73, "Evidence confidence": "High",
     "List status": "Verified shortlist", "Hiring-frequency classification": "Strong",
     "Agent feed": "amazon", "Check every (days)": 1},
]


@pytest.fixture
def emp_list(tmp_path) -> EmployerList:
    return EmployerList.load(write_list(tmp_path / "list.csv", SAMPLE))


# --- loading and matching ----------------------------------------------------

def test_load_and_lookup_by_name_alias_and_suffix(emp_list):
    assert len(emp_list) == 6
    assert emp_list.lookup("Deloitte").rank == 1
    assert emp_list.lookup("Deloitte USI").name == "Deloitte"
    assert emp_list.lookup("Deloitte Touche Tohmatsu India LLP").name == "Deloitte"
    assert emp_list.lookup("Mastercard India Services Pvt Ltd").name == "Mastercard"
    assert emp_list.lookup("Novartis Healthcare").name == "Novartis"
    assert emp_list.lookup("Some Unknown Startup") is None
    assert emp_list.lookup("") is None


def test_lookup_does_not_confuse_companies_sharing_a_first_word(tmp_path):
    rows = [{"Rank": 1, "Company": "Deutsche Bank", "Employer priority score": 70, "Aliases": "DB"}]
    lst = EmployerList.load(write_list(tmp_path / "l.csv", rows))
    assert lst.lookup("Deutsche Bank AG").name == "Deutsche Bank"
    assert lst.lookup("Deutsche Bank India Pvt Ltd").name == "Deutsche Bank"
    assert lst.lookup("Deutsche Telekom Digital Labs") is None


def test_missing_list_file_is_harmless(tmp_path):
    empty = EmployerList.load(tmp_path / "nope.csv")
    assert len(empty) == 0 and empty.lookup("Deloitte") is None and empty.label_for("Deloitte") == ""


def test_norm_strips_legal_suffixes():
    assert norm("Razorpay Software Private Limited") == norm("Razorpay")
    assert norm("S&P Global") == "s and p"


# --- rotation ------------------------------------------------------------------

def test_daily_feeds_are_always_due_and_slower_ones_once_per_cycle(emp_list):
    sigmoid = emp_list.lookup("Sigmoid")
    days = [date(2026, 10, 23) + timedelta(days=i) for i in range(3)]
    assert sum(EmployerList.due(sigmoid, d) for d in days) == 1
    assert all(EmployerList.due(emp_list.lookup("Mastercard"), d) for d in days)
    assert not EmployerList.due(emp_list.lookup("Deloitte"), days[0])  # no public feed


def test_rotation_adds_due_boards_without_duplicating_env_entries(settings, emp_list):
    settings.enabled_collectors = ["workday", "greenhouse", "smartrecruiters"]
    settings.workday_boards = ["Mastercard=https://mastercard.wd1.myworkdayjobs.com/en-US/CorporateCareers"]
    settings.greenhouse_boards = []
    day = next(d for d in (date(2026, 10, 23) + timedelta(days=i) for i in range(3))
               if EmployerList.due(emp_list.lookup("Sigmoid"), d))
    summary = apply_rotation(settings, day, emp_list)
    assert settings.workday_boards.count("Mastercard=https://mastercard.wd1.myworkdayjobs.com/en-US/CorporateCareers") == 1
    assert len([b for b in settings.workday_boards if "mastercard" in b]) == 1
    assert "Novartis=https://novartis.wd3.myworkdayjobs.com/Novartis_Careers" in settings.workday_boards
    assert "sigmoid" in settings.greenhouse_boards
    assert "Novartis" in summary["added"]["workday"]


def test_rotation_skips_kinds_whose_collector_is_off(settings, emp_list):
    settings.enabled_collectors = ["workday"]
    settings.lever_boards = []
    summary = apply_rotation(settings, date(2026, 10, 23), emp_list)
    assert settings.greenhouse_boards == []
    assert all("Amazon" not in s for s in summary["skipped"])  # amazon is not a collector kind here


def test_rotation_off_or_no_list_changes_nothing(settings, emp_list, tmp_path):
    settings.enabled_collectors = ["workday"]
    settings.workday_boards = []
    settings.employer_rotation = False
    apply_rotation(settings, date(2026, 10, 23), emp_list)
    assert settings.workday_boards == []
    settings.employer_rotation = True
    apply_rotation(settings, date(2026, 10, 23), EmployerList.load(tmp_path / "missing.csv"))
    assert settings.workday_boards == []


# --- discovery -----------------------------------------------------------------

def test_unknown_employers_are_recorded_and_counted(tmp_path, emp_list):
    path = tmp_path / "discovered.csv"
    jobs = [
        Job(company="Acme Analytics", role="Business Analyst", source="jooble", location="Pune, India"),
        Job(company="Deloitte USI", role="Analyst", source="github_sheets", location="Hyderabad"),
        Job(company="Predis.ai", role="Data Analyst", source="jooble", location="Mumbai"),
    ]
    blocked = lambda c: "predis" in c.lower()  # noqa: E731
    assert record_discovered(jobs, emp_list, path, "2026-10-23", blocked=blocked) == 1
    assert record_discovered(jobs[:1], emp_list, path, "2026-10-24", blocked=blocked) == 0
    rows = list(csv.DictReader(path.open(encoding="utf-8-sig")))
    assert [r["company"] for r in rows] == ["Acme Analytics"]
    assert rows[0]["listings"] == "2" and rows[0]["first_seen"] == "2026-10-23" and rows[0]["last_seen"] == "2026-10-24"


# --- report ----------------------------------------------------------------------

def test_report_labels_listed_employers_without_touching_the_score(emp_list):
    job = Job(company="Mastercard", role="Associate Analyst", source="workday", location="Pune, India",
              job_url="https://mastercard.wd1.myworkdayjobs.com/x", verification="open", decision="APPLY",
              eligibility="eligible", score=64)
    other = Job(company="Acme Analytics", role="Business Analyst", source="workday", location="Pune, India",
                job_url="https://acme.example/x", verification="open", decision="APPLY", eligibility="eligible", score=70)
    jobs = {job.job_id: job, other.job_id: other}
    rotation = {"due": 2, "added": {"workday": ["Novartis"]}, "skipped": []}
    md = render_markdown(jobs, RunResult(), [], emp_list, rotation)
    assert "Employer on priority list:** #2 of 6" in md
    assert "Priority employers" in md and "Novartis" in md
    assert md.index("Acme Analytics") < md.index("Mastercard: Associate Analyst")  # still ordered by job score
    page = render_html(jobs, RunResult(), [], emp_list, rotation)
    assert "Employer on priority list" in page
    assert job.score == 64


def test_report_without_a_list_is_unchanged():
    md = render_markdown({}, RunResult(), [])
    assert "Priority employers" not in md


# --- the real list --------------------------------------------------------------

def _real_rows():
    if not REAL_LIST.exists():
        pytest.skip("priority list not built")
    with REAL_LIST.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def test_real_list_is_ranked_and_complete():
    rows = _real_rows()
    assert 100 <= len(rows) <= 200
    assert [int(r["Rank"]) for r in rows] == list(range(1, len(rows) + 1))
    assert len({r["Company"] for r in rows}) == len(rows)
    for r in rows:
        assert 0 <= int(r["Employer priority score"]) <= 100
        assert r["Evidence confidence"] in ("High", "Medium", "Low")
        assert r["Hiring-frequency classification"] in ("Strong", "Moderate", "Limited", "Unknown")
        if r["List status"] == "Verified shortlist":
            assert r["Hiring-frequency classification"] in ("Strong", "Moderate")
            assert not r["Verified official career portal"].startswith("Not verified")
        # a salary figure always names its source
        if not r["Compensation evidence and salary range"].startswith(("Unknown", "Not disclosed")):
            assert r["Salary source and verification date"] not in ("", "None")
        if r["Agent feed"]:
            assert r["Agent feed"].split(":", 1)[0] in (*FEED_KINDS, "amazon")
    # tiers decide the order, then the verified shortlist ranks first within each tier
    tiers = [r["Tier"] for r in rows]
    assert tiers == sorted(tiers) and set(tiers) <= {"Tier 1", "Tier 2", "Tier 3"}
    for t in set(tiers):
        statuses = [r["List status"] for r in rows if r["Tier"] == t]
        assert statuses == sorted(statuses, key=lambda s: s != "Verified shortlist")


def test_giants_are_tier_1_even_without_published_pay():
    from tools.employer_research import TIER1_GIANTS

    rows = {r["Company"]: r for r in _real_rows()}
    for name in TIER1_GIANTS:
        assert rows[name]["Tier"] == "Tier 1", name
    google = rows["Google"]
    assert google["Compensation evidence and salary range"].startswith("Not disclosed")
    assert "pay 0.0" in google["Score breakdown"], "undisclosed pay is never guessed"
    # any employer scoring 60+ is Tier 1 too, giant or not
    assert all(r["Tier"] == "Tier 1" for r in rows.values() if int(r["Employer priority score"]) >= 60)


def test_real_list_respects_the_hard_rules():
    text = REAL_LIST.read_text(encoding="utf-8-sig") if REAL_LIST.exists() else pytest.skip("no list")
    assert "predis" not in text.lower(), "the current employer must never be a target"
    assert "linkedin.com" not in text.lower() and "naukri.com" not in text.lower()
    assert "–" not in text and "—" not in text, "no en or em dashes"
