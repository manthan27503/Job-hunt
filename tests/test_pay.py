"""Pay is read only from what the posting states, never estimated."""

from core.models import Job
from intelligence.decider import decide
from intelligence.pay import NOT_STATED, extract_pay, pay_label


def label(text: str) -> str:
    p = extract_pay(text)
    return p.label() if p else NOT_STATED


def test_lpa_forms_seen_in_real_postings():
    assert label("Annual Compensation : 3.16 LPA Operations @ NIQ") == "INR 3.16 LPA"
    assert label("Compensation offered - 8.5 LPA (Fixed-7 LPA, Variable-10%)") == "INR 8.5 LPA"
    assert label("Compensation: For Graduates: Up-to 3.6 LPA plus incentives") == "up to INR 3.6 LPA"
    assert label("Remuneration: CTC 8LPA (6 fix and 2 variable)") == "INR 8 LPA"
    assert label(f"Competitive salary: ₹15{chr(0x2013)}20 LPA, as specified") == "INR 15-20 LPA"
    assert label("CTC: Rs 4-6 lakhs per annum") == "INR 4-6 LPA"


def test_rupee_amounts():
    assert label("Annual salary ranging from INR 15,00,000 to INR 25,00,000 (₹15-25 LPA)") == "INR 15-25 LPA"
    assert label("Stipend: Rs. 25,000 per month") == "INR 25,000 a month"
    assert label("Salary ₹30000/month during training") == "INR 30,000 a month"


def test_foreign_amounts_need_a_pay_word_or_period():
    assert label("Competitive Hourly Compensation: Earn $50-$60 per hour") == "$50-60 an hour"
    assert label("The base pay range is USD 120,000 - 150,000.") == "USD 120,000-150,000 a year"
    assert label("We raised $50 million from investors.") == NOT_STATED


def test_numbers_that_are_not_pay():
    assert label("We serve 5 lakh customers across India.") == NOT_STATED
    assert label("A ₹500 crore revenue business.") == NOT_STATED
    assert label("0-2 years of experience, SQL and Excel.") == NOT_STATED
    assert label("We offer competitive compensation and benefits.") == NOT_STATED


def test_label_falls_back_to_pay_fields_and_never_guesses():
    assert pay_label(Job(company="X", role="Analyst", description="Great team.")) == NOT_STATED
    job = Job(company="X", role="Analyst", description="Great team.", salary_min=400000, salary_max=600000,
              salary_currency="INR")
    assert pay_label(job) == "INR 4-6 LPA"


def test_scoring_records_the_stated_pay(settings):
    job = Job(company="X", role="Business Analyst", location="Pune, India",
              description="SQL, Excel. 0-1 years of experience. CTC: 6 LPA.")
    decide(job, settings)
    assert (job.salary_min, job.salary_max, job.salary_currency) == (600000, 600000, "INR")
    assert job.pay == "INR 6 LPA"


def test_pay_floor_uses_stated_figures_only(settings):
    settings.profile.min_salary = 500000
    low = Job(company="X", role="Business Analyst", location="Pune, India",
              description="SQL, Excel. 0-1 years of experience. CTC: 3 LPA.")
    none = Job(company="X", role="Business Analyst", location="Pune, India",
               description="SQL, Excel. 0-1 years of experience.")
    decide(low, settings)
    decide(none, settings)
    assert "below your floor" in low.reason or low.rule_score < none.rule_score
    assert "floor" not in none.reason
