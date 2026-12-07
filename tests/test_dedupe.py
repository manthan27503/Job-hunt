"""Cross-source duplicate detection."""

from core.dedupe import mark_duplicates, normalize_title
from core.models import Job


def _jobs(*items):
    return {j.job_id: j for j in items}


def test_aggregator_copy_points_at_employer_listing():
    ats = Job(company="Mastercard", role="Associate Data Analyst", source="workday",
              job_url="https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Pune/Associate-Data-Analyst_R-1",
              req_id="R-1")
    agg = Job(company="Mastercard Inc.", role="Associate Data Analyst - Pune", source="jooble",
              job_url="https://jooble.org/desc/111", original_source="careers.mastercard.com")
    jobs = _jobs(ats, agg)
    assert mark_duplicates(jobs) == 1
    assert agg.dup_of == ats.job_id
    assert ats.dup_of == ""
    assert ats.original_source == "careers.mastercard.com"


def test_different_requisitions_are_different_vacancies():
    a = Job(company="Citi", role="Analyst", source="workday", job_url="https://x/1", req_id="R-100")
    b = Job(company="Citi", role="Analyst", source="workday", job_url="https://x/2", req_id="R-200")
    assert mark_duplicates(_jobs(a, b)) == 0


def test_different_teams_are_not_collapsed():
    a = Job(company="Razorpay", role="Analyst, Banking Alliances", source="greenhouse", job_url="https://g/1")
    b = Job(company="Razorpay", role="Analyst, Treasury", source="greenhouse", job_url="https://g/2")
    assert mark_duplicates(_jobs(a, b)) == 0


def test_same_jooble_job_under_two_links():
    a = Job(company="NTT DATA, Inc.", role="Data Analyst", source="jooble", job_url="https://jooble.org/desc/1")
    b = Job(company="NTT DATA", role="Data Analyst (Hybrid)", source="jooble", job_url="https://jooble.org/desc/2")
    assert mark_duplicates(_jobs(a, b)) == 1


def test_closed_twin_does_not_hide_a_repost():
    old = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url="https://g/old", verification="closed")
    new = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url="https://g/new")
    mark_duplicates(_jobs(old, new))
    assert new.dup_of == ""


def test_title_normalisation():
    assert normalize_title("Data Analyst - Bangalore (Hybrid) R-12345") == "data analyst"
    assert normalize_title("Sr. Business Analyst") == "senior business analyst"
    assert normalize_title("Strategy & Operations Analyst") == "strategy and operations analyst"
    assert normalize_title("Analyst, Treasury") != normalize_title("Analyst, Banking Alliances")
    assert normalize_title("Data Analyst - Bangalore, India") == "data analyst"
    assert normalize_title("Business Analyst | Remote") == "business analyst"


def test_different_teams_with_a_city_at_the_end_stay_separate():
    # Seen 2026-10-28: 30+ EY jobs (no req id in the feed) were hidden as copies of one.
    risk = Job(company="EY / EY GDS", role="Associate Consultant - Business Consulting Risk - National - CNS - Risk - Risk Management - Pune",
               source="other_systems", job_url="https://careers.ey.com/ey/job/1")
    tech = Job(company="EY / EY GDS", role="Associate Consultant - Tech Consulting - National - CNS - TC - AI AND DATA - Bangalore",
               source="other_systems", job_url="https://careers.ey.com/ey/job/2")
    same = Job(company="EY / EY GDS", role="Associate Consultant - Business Consulting Risk - National - CNS - Risk - Risk Management - Pune",
               source="other_systems", job_url="https://careers.ey.com/ey/job/3")
    mark_duplicates(_jobs(risk, tech, same))
    assert tech.dup_of == ""
    assert {risk.dup_of, same.dup_of} in ({"", risk.job_id}, {"", same.job_id})  # one copy of the same job hidden


def test_tracking_params_do_not_create_new_ids():
    a = Job(company="X", role="Y", job_url="https://jooble.org/desc/5?ckey=data+analyst&pos=1")
    b = Job(company="X", role="Y", job_url="https://jooble.org/desc/5?ckey=business+analyst&pos=9")
    assert a.job_id == b.job_id
