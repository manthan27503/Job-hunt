"""Role filtering and experience eligibility."""

from core.models import Job
from intelligence.decider import decide
from intelligence.eligibility import assess, location_verdict, parse_experience, role_relevance


# --- experience -----------------------------------------------------------

def test_range_is_read_as_minimum_and_maximum():
    e = parse_experience("Requirements: 0-2 years of experience in SQL and Excel.")
    assert (e.min_years, e.max_years) == (0, 2)


def test_plus_form():
    assert parse_experience("You have 5+ years of experience in analytics.").min_years == 5


def test_numbers_outside_experience_context_are_ignored():
    e = parse_experience("Founded 20 years ago, we serve 3 years of data to clients. Freshers welcome.")
    assert e.min_years is None
    assert e.fresher_ok


def test_preferred_figure_does_not_raise_the_bar():
    e = parse_experience("Minimum 1 year of experience with SQL. 3 years of experience preferred.")
    assert e.min_years == 1


def test_highest_required_figure_wins():
    # DTCC, 2026-10-23: both lines are requirements, the real bar is 4.
    e = parse_experience("Minimum 2 years of experience with SQL. Qualifications: Minimum of 4 years of related "
                         "experience. Bachelor's degree preferred.")
    assert e.min_years == 4
    e = parse_experience("Must have: PROS Pricing. Experience: 8 - 12 years of experience is required. 2+ years in CPQ.")
    assert e.min_years == 8


def test_figures_without_the_word_experience():
    assert parse_experience("Required Qualifications 6+ years as a Business Analyst, Data Analyst, or similar.").min_years == 6
    assert parse_experience("Bachelor's degree in a quantitative field. 5+ years in audience, web or product analytics.").min_years == 5
    assert parse_experience("Location - BANGALORE Years of Expn - 8 to 14 Years Role Description").min_years == 8


def test_decimal_and_word_figures():
    e = parse_experience("Desired Skills & Qualifications: Bachelor's or Master's degree, with 2.5+ years in consulting.")
    assert e.min_years == 2.5 and e.label() == "2.5+ years"
    assert parse_experience("You have three (3) years of experience in reporting.").min_years == 3
    assert parse_experience("Candidates with 3 or more years of experience in SQL.").min_years == 3


def test_bachelors_figure_applies_when_each_degree_has_one():
    # Amgen style: the B.Tech route is the one that applies to you.
    e = parse_experience("Basic Qualifications: Master's degree and 1+ year of experience OR Bachelor's degree "
                         "and 3+ years of experience OR Diploma and 5+ years of experience.")
    assert e.min_years == 3
    e = parse_experience("BASIC QUALIFICATIONS Bachelor's (3 to 6 Yrs) or master's (2 to 4 Yrs) degree required.")
    assert e.min_years == 3
    e = parse_experience("Overall, 2 yrs of Experience with Master's degree or 4 years with Bachelor’s degree.")
    assert e.min_years == 4


def test_preferred_section_figures_are_not_the_bar():
    e = parse_experience("Required qualifications: 1+ years of experience with SQL. Preferred qualifications: "
                         "3+ years of experience with Tableau.")
    assert e.min_years == 1


def test_required_wording_beats_a_good_to_have_heading():
    e = parse_experience("Must have skills: PROS Pricing Good to have skills: PROS Smart Price Optimization "
                         "Experience: 8 - 12 years of experience is required Educational Qualification: Graduation")
    assert e.min_years == 8


def test_abbreviations_do_not_break_the_sentence():
    assert parse_experience("Location : Chennai Experience : Min. 3yrs US Shift").min_years == 3


def test_function_names_are_not_company_history():
    e = parse_experience("Bachelor's degree or related fields. 3-5 years of experience in Business Analysis, "
                         "Business Intelligence, or a related role.")
    assert e.min_years == 3


def test_programme_length_is_not_a_requirement():
    e = parse_experience("Within 3 years you will have earned consulting experience. Candidates are willing to "
                         "engage over a period of at least 3 years.")
    assert e.min_years is None


def test_company_history_is_not_a_requirement():
    e = parse_experience("Additionally, the Chicago Tribune has named us a Top Workplace for the past 12 years. "
                         "With over 20 years of experience, we help clients grow.")
    assert e.min_years is None
    assert parse_experience("Commitment: Full Time, 3 years apprenticeship Graduate Program").min_years is None


def test_fresher_signals():
    assert parse_experience("Graduate programme for the 2026 batch").fresher_ok
    assert parse_experience("This is an entry-level role").fresher_ok


# --- location ---------------------------------------------------------------

def test_india_locations():
    assert location_verdict("Bengaluru, Karnataka, India")[0] == "india"
    assert location_verdict("IND-Bangalore-TowerE,RMZ Infin")[0] == "india"
    assert location_verdict("Gurgaon, India")[0] == "india"


def test_remote_abroad_is_kept_but_office_abroad_is_not():
    # The user's rule since 2026-10-24: remote jobs listed abroad are fine.
    assert location_verdict("Remote - USA", remote=True)[0] == "remote_abroad"
    assert location_verdict("US Remote")[0] == "remote_abroad"
    assert location_verdict("San Francisco, CA", remote=True)[0] == "remote_abroad"
    assert location_verdict("San Francisco, CA")[0] == "foreign"
    assert location_verdict("London (Hybrid)", remote=True)[0] == "foreign"


def test_indiana_is_not_india():
    assert location_verdict("Indianapolis, Indiana")[0] != "india"
    assert location_verdict("Indianapolis, IN, United States")[0] == "foreign"
    assert location_verdict("Bengaluru,Karnātaka, India")[0] == "india"


def test_remote_abroad_open_to_india_is_a_stretch():
    r = assess("Data Analyst", "1+ years of experience with SQL and Excel.", "Remote - US", True)
    assert r.location == "remote_abroad" and r.status == "stretch"
    assert any("check that they hire from India" in x for x in r.risks)


def test_remote_abroad_limited_to_residents_is_ineligible():
    for text in ("Candidates must be located in the United States.",
                 "You must be authorized to work in the US without sponsorship.",
                 "We are unable to sponsor visas for this role.",
                 "This role is open to US residents only."):
        r = assess("Data Analyst", f"0-1 years of experience. {text}", "Remote - US", True)
        assert r.status == "ineligible", text
        assert any("limited to people in that country" in x for x in r.risks), text
    # A limit to India is fine.
    r = assess("Data Analyst", "0-1 years. Must be based in India.", "Remote", True)
    assert r.status == "eligible"


def test_remote_in_title_with_foreign_place():
    r = assess("Data Analyst (Remote, Canada)", "0-1 years of SQL.", "", False)
    assert r.location == "remote_abroad"


def test_unknown_locations():
    assert location_verdict("2 Locations")[0] == "unknown"
    assert location_verdict("")[0] == "unknown"


def test_remote_india():
    assert location_verdict("Remote - India", remote=True)[0] == "remote_india"


def test_places_seen_in_the_first_live_run_are_foreign():
    for loc in ("Almaty, Kazakhstan", "Bangkok, Thailand", "Johannesburg, South Africa", "Budapest, Hungary",
                "Besiktas, Istanbul Turkey (Türkiye)", "Riyadh, Saudi Arabia", "Lisbon (Portugal)", "Bangkok"):
        assert location_verdict(loc)[0] == "foreign", loc


def test_accents_and_local_city_names():
    assert location_verdict("Zürich Prime Tower")[0] == "foreign"
    assert location_verdict("Wien - Donau-City-Straße 7")[0] == "foreign"
    assert location_verdict("São Paulo")[0] == "foreign"


def test_workday_country_suffix_is_read():
    assert location_verdict("Gurgaon (India)")[0] == "india"
    assert location_verdict("Mohali, IND")[0] == "india"


def test_foreign_city_in_title_when_location_is_vague():
    r = assess("Business Analyst (Supply Analytics, Bangkok-based, Relocation provided)", "1-2 years experience",
               "2 Locations", False)
    assert r.location == "foreign" and r.status == "ineligible"


def test_language_requirement_is_hard():
    r = assess("Operations Analyst", "German Language B1 or above level is must for this role. 0-1 year experience.",
               "Jaipur (India)", False)
    assert r.status == "ineligible"
    assert any("German" in x for x in r.risks)
    r = assess("Associate Data Analyst (New Graduate, Thai Speaking)", "Freshers", "Pune, India", False)
    assert any("Thai" in x for x in r.risks)


def test_mid_level_title_without_years_is_a_stretch():
    r = assess("Specialist, Product Management - Data Analytics", "SQL, Python.", "Gurgaon, India", False)
    assert r.status == "stretch"


def test_support_roles_are_off_target():
    assert role_relevance("Customer Support Associate I")[0] == 0
    assert role_relevance("Sr Service Operations Associate")[0] == 0


# --- relevance --------------------------------------------------------------

def test_target_titles_score_full():
    for title in ("Business Analyst", "Associate Data Analyst", "Management Trainee",
                  "Strategy & Operations Analyst", "Associate Consultant", "Market Research Analyst"):
        assert role_relevance(title)[0] == 100, title


def test_off_target_analyst_titles_score_zero():
    for title in ("Payroll Analyst", "Cyber Security Analyst", "AR Analyst", "Compliance Analyst",
                  "Software Engineer", "KYC Analyst"):
        assert role_relevance(title)[0] == 0, title


def test_adjacent_title_partial():
    assert 0 < role_relevance("Commercial Analyst")[0] < 100


def test_word_stems_and_client_support_are_off_target():
    # Seen in the 2026-10-24 dry run.
    for title in ("Actuarial Analyst - UK Non-life", "Recruitment Associate", "Associate Client Support",
                  "Pharmacovigilance Associate"):
        assert role_relevance(title)[0] == 0, title
    r = assess("Data Analyst French Native Speaker (Python & SQL)", "0-1 years.", "Pune, India", False)
    assert r.status == "ineligible" and any("French" in x for x in r.risks)


def test_generic_title_without_text_is_kept_until_read():
    # Workday lists give "Process Analyst" and one line; seen dropped unread on 2026-10-24.
    for title in ("Process Analyst", "Content Analyst", "Graduate 2027", "Implementation Analyst"):
        assert role_relevance(title, "Pune, India")[0] == 30, title
    # Once the full text is read it is judged on the work.
    body = "You will drive trucks between warehouses and load pallets. " * 10
    assert role_relevance("Process Analyst", body)[0] == 0
    assert role_relevance("Process Analyst", body + " Build dashboards in Excel and SQL.")[0] == 40
    assert role_relevance("Store Manager", "")[0] == 0


def test_hr_support_and_back_office_titles_are_out_of_domain():
    # Seen in the main list on 2026-10-27, several of them as "target roles".
    for title in ("Management Trainee-HR", "Compensation HR Data Analyst - F/H", "Analyst- HR Operations",
                  "Associate Consultant HR M&A", "HR Generalist", "HRIS Data Analyst", "Benefits Analyst",
                  "People Operations Analyst", "Associate Consultant _ App support",
                  "Operations Analyst - Middle Office - Collaterals / Cash Settlement",
                  "Associate, Reconciliations", "Clearing and Settlement Analyst, NCT",
                  "Product Support Operations Associate, Weekend Shift", "Transfer Pricing Analyst"):
        assert role_relevance(title)[0] == 0, title


def test_out_of_domain_beats_an_exact_target_phrase(profile):
    from core.models import Job
    from intelligence.rules import score_job
    job = Job(company="X", role="Operations Analyst - Middle Office", location="Pune, India",
              description="SQL, Excel, Power BI dashboards. 0-1 years.")
    assert score_job(job, profile).relevance == 0
    job.role = "Operations Analyst"
    assert score_job(job, profile).relevance == 100


def test_hr_work_in_the_job_text_is_out_of_domain(profile):
    # Seen 2026-10-27: a "Business Analyst" title on an HR SuccessFactors project.
    hr_text = ("Gather business requirements from stakeholders across HR. Capture HR business processes "
               "and SuccessFactors solutions. Support employee onboarding and HR policies. "
               "Facilitate discovery workshops and document current and future state processes. ") * 2
    assert role_relevance("Business Analyst", hr_text)[0] == 0
    from core.models import Job
    from intelligence.rules import score_job
    job = Job(company="X", role="Business Analyst", location="Pune, India", description=hr_text)
    assert score_job(job, profile).relevance == 0


def test_hr_words_in_boilerplate_do_not_count():
    text = ("You will write SQL, build Power BI dashboards and present insights on sales KPIs to leadership. "
            "We offer competitive compensation and benefits, including health insurance. "
            "Our HR team and recruiters will never ask for money; beware of recruitment fraud. "
            "We are an equal opportunity employer and HR will provide accommodations on request. "
            "Onboarding and benefits details are shared after the offer. ")
    assert role_relevance("Business Analyst", text)[0] == 100


def test_broad_title_is_judged_on_the_work(profile):
    visas = ("Work on inbound visa applications: drafting, submission, making payments and timely follow-ups. "
             "Manage the client mailbox, update applicant records in the immigration tracking system and "
             "maintain process documentation. Coordinate with the assistant manager on client requests. ") * 2
    analytics = ("Support clients on analytics engagements: write SQL, build Power BI dashboards, track KPIs and "
                 "turn data analysis into insights and recommendations for the client's strategy. ") * 2
    assert role_relevance("Global Immigration : Associate Consultant", visas)[0] == 0
    assert role_relevance("Associate Consultant", analytics)[0] == 100
    assert role_relevance("Management Trainee", visas)[0] == 0
    # No text yet: kept until the text is read, as before.
    assert role_relevance("Associate Consultant")[0] == 100
    # An exact target-role match does not overrule the job text.
    from core.models import Job
    from intelligence.rules import score_job
    job = Job(company="X", role="Associate Consultant", location="Pune, India", description=visas)
    assert score_job(job, profile).relevance == 0
    # Off-target functions behind a broad phrase.
    assert role_relevance("24x7 Security Operations Analyst")[0] == 0
    assert role_relevance("KYC Operations Analyst")[0] == 0


def test_vague_titles_need_real_analytics_work():
    # "excellent communication" and "stakeholders" used to count as analytical.
    vague = "Excellent communication skills. Work with stakeholders on process tasks. " * 5
    for title in ("Analyst", "Associate", "Business Associate", "Bookings Consultant", "Process Associate"):
        assert role_relevance(title, vague)[0] == 0, title
    data = vague + " You will write SQL, build Power BI dashboards and track KPIs."
    assert role_relevance("Analyst", data)[0] == 40
    # Excel and dashboards without any data tool are not enough.
    assert role_relevance("Analyst", vague + " Maintain Excel dashboards and KPIs.")[0] == 0
    # Relevant domains in the title still count; "Consultant" alone does not.
    assert role_relevance("Junior Business Consultant")[0] == 55
    assert role_relevance("Marketing Associate")[0] == 55
    assert role_relevance("Yardi Consultant", vague)[0] == 0


# --- combined verdict -----------------------------------------------------

def test_senior_associate_is_senior():
    r = assess("Senior Associate, Analytics", "Analytics role.", "Mumbai, India", False)
    assert r.status == "ineligible"
    assert "senior title" in r.risks


def test_experience_above_stretch_is_ineligible():
    r = assess("Data Analyst", "We need 5+ years of experience in SQL.", "Pune, India", False)
    assert r.status == "ineligible"


def test_three_years_is_above_a_two_year_limit():
    r = assess("Data Analyst", "Requires 3+ years of experience.", "Pune, India", False)
    assert r.status == "ineligible"
    assert any("above your 2 year limit" in x for x in r.risks)


def test_one_year_limit_reads_the_minimum_asked():
    # The user's limit since 2026-10-24: at most 1 year of minimum experience.
    def status(text):
        return assess("Data Analyst", text, "Pune, India", False, max_years=1).status

    assert status("0-2 years of experience in SQL.") == "eligible"
    assert status("1-3 years of experience in SQL.") == "eligible"
    assert status("Minimum 1 year of experience.") == "eligible"
    assert status("2+ years of experience in SQL.") == "ineligible"
    assert status("2-4 years of experience in SQL.") == "ineligible"


def test_stretch_band_is_still_available_when_asked_for():
    r = assess("Data Analyst", "Requires 3+ years of experience.", "Pune, India", False, max_years=2, stretch_years=3)
    assert r.status == "stretch"


def test_title_figure_is_used():
    r = assess("Data Analyst (3-5 YRS)-BLR", "SQL and Power BI.", "Bengaluru, India", False)
    assert r.status == "ineligible"
    r = assess("Analyst | 0-2 Years | Bangalore", "3+ years of experience preferred.", "Bengaluru, India", False)
    assert r.experience.min_years == 0


def test_senior_title_is_out_even_with_a_low_figure():
    r = assess("Sr Associate Data Analytics", "1+ year of experience in analytics.", "Hyderabad, India", False)
    assert r.status == "ineligible" and "senior title" in r.risks


def test_cgpa_bar_above_yours():
    r = assess("Business Analyst", "Candidates must have CGPA of 7.5 or above. 0-1 years experience.", "Pune, India", False)
    assert r.status == "ineligible"
    assert any("CGPA" in x for x in r.risks)


def test_ca_in_a_finance_title_is_a_qualification_bar():
    r = assess("Finance Analyst- CA, FP&A -1-2yrs exp", "1-2 years of experience.", "Bangalore, India", False)
    assert r.status == "ineligible" and any("CA or CFA" in x for x in r.risks)
    # California, not a qualification
    r = assess("Business Analyst, Data Products (San Jose, CA)", "0-2 years.", "Bangalore, India", False)
    assert not any("CA or CFA" in x for x in r.risks)


def test_clean_entry_level_job_is_eligible():
    r = assess("Associate Business Analyst", "0-2 years of experience. SQL, Excel.", "Bengaluru, India", False)
    assert r.status == "eligible"


# --- the gate: a high keyword score cannot hide a hard requirement ---------

KEYWORDS = "SQL, Excel, Power BI, Python, data analysis, KPI dashboard reporting, Tableau, DAX, Pandas, stakeholder."


def test_keyword_rich_but_six_years_is_not_apply(settings):
    job = Job(company="X", role="Data Analyst", location="Bengaluru, India",
              description=f"{KEYWORDS} You need 6+ years of experience.")
    decide(job, settings)
    assert job.eligibility == "ineligible"
    assert job.decision in ("WATCH", "SKIP")
    assert "Not eligible" in job.reason


def test_keyword_rich_but_abroad_is_not_apply(settings):
    job = Job(company="X", role="Data Analyst", location="London, UK",
              description=f"{KEYWORDS} 0-2 years of experience.")
    decide(job, settings)
    assert job.decision in ("WATCH", "SKIP")


def test_stretch_capped_at_apply_later(settings):
    job = Job(company="X", role="Data Analyst", location="Pune, India",
              description=f"{KEYWORDS} 0-2 years of experience. An MBA helps.")
    decide(job, settings)
    assert job.eligibility == "stretch"
    assert job.decision in ("APPLY_LATER", "WATCH")
    assert job.decision != "APPLY"


def test_three_years_never_reaches_apply(settings):
    job = Job(company="X", role="Data Analyst", location="Pune, India",
              description=f"{KEYWORDS} 3+ years of experience required.")
    decide(job, settings)
    assert job.eligibility == "ineligible"
    assert job.decision in ("WATCH", "SKIP")


def test_good_entry_level_job_is_apply(settings):
    job = Job(company="X", role="Associate Data Analyst", location="Bengaluru, India",
              posted_at="2099-01-01", description=f"{KEYWORDS} 0-2 years of experience.")
    decide(job, settings)
    assert job.eligibility == "eligible"
    assert job.decision == "APPLY"
    assert job.role_relevance == 100
    assert job.skills_alignment > 50


def test_management_trainee_is_not_killed_as_internship(settings):
    job = Job(company="X", role="Management Trainee - Analytics", location="Mumbai, India",
              description=f"{KEYWORDS} Freshers welcome.")
    decide(job, settings)
    assert job.decision != "SKIP"


def test_gaps_are_tools_the_posting_wants_that_you_lack(settings):
    job = Job(company="X", role="Data Analyst", location="Pune, India",
              description="SQL, Power BI, PowerPoint, Databricks and Alteryx. R or Python. 0-2 years experience.")
    decide(job, settings)
    gaps = job.missing_skills.split(", ")
    assert "Databricks" in gaps and "Alteryx" in gaps and "R" in gaps
    assert "SQL" not in gaps and "PowerPoint" not in gaps and "Power BI" not in gaps


def test_status_you_set_is_never_overwritten(settings):
    job = Job(company="X", role="Data Analyst", location="Pune, India", description=KEYWORDS, status="APPLIED")
    decide(job, settings)
    assert job.status == "APPLIED"
