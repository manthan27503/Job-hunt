import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import Profile, Settings  # noqa: E402

TARGET_ROLES = [
    "Business Analyst", "Associate Business Analyst", "Data Analyst", "Associate Data Analyst",
    "Business Intelligence Analyst", "Reporting Analyst", "Product Analyst", "Strategy Analyst",
    "Consulting Analyst", "Associate Consultant", "Analytics Consultant", "Management Trainee",
    "Graduate Analyst", "Market Research Analyst", "Operations Analyst",
]


@pytest.fixture
def profile() -> Profile:
    return Profile(
        name="Manthanraj Patil",
        email="patilmanthanraje@gmail.com",
        headline="Business and data analyst",
        target_roles=list(TARGET_ROLES),
        exclude_roles=["Senior", "Sr.", "Lead", "Manager", "Director", "Intern"],
        target_locations=["Remote", "India", "Bengaluru", "Bangalore", "Pune", "Mumbai", "Gurugram"],
        min_experience=0,
        max_experience=2,
        core_skills=["SQL", "Excel", "Power BI", "Python", "Data Analysis", "KPI", "Dashboard", "Reporting"],
        bonus_skills=["Tableau", "DAX", "Pandas", "Stakeholder"],
        dealbreakers=["unpaid", "MBA required", "10+ years"],
    )


@pytest.fixture
def settings(profile, tmp_path) -> Settings:
    s = Settings(profile=profile)
    s.data_dir = tmp_path / "data"
    s.draft_dir = tmp_path / "drafts"
    s.log_dir = tmp_path / "logs"
    s.resume_dir = ROOT / "resumes"
    s.resume_facts = ROOT / "resume" / "facts.json"
    s.blocked_companies = ["Predis.ai", "Predis"]
    s.apply_threshold, s.later_threshold, s.watch_threshold = 68, 50, 32
    s.llm_enabled = False
    s.enabled_collectors = []
    # Tests never read the real employer list unless they write one here.
    s.priority_employers_file = tmp_path / "data" / "employers" / "priority_employers.csv"
    s.reference_companies_file = tmp_path / "data" / "employers" / "reference_companies.csv"
    s.company_portals_file = tmp_path / "data" / "employers" / "company_portals.csv"
    s.my_careers_links_file = tmp_path / "data" / "employers" / "my_careers_links.xlsx"
    s.ensure_dirs()
    return s
