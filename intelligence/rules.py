"""Deterministic scoring. Runs on every job, costs nothing, explains itself.

Design rule borrowed from the original project and worth keeping: rules first,
LLM second. Most postings are obviously wrong for you, and paying an 8B model
to tell you that is a waste of thirty seconds per job.

Every rule returns points plus a human sentence. The sentences are what end up
in the `reason` column, so you can always see why something scored what it did
without re-running anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from config import Profile
from core.clock import age_days
from core.models import Job
from intelligence.eligibility import EligibilityResult, assess, hard_no, out_of_domain, role_relevance
from intelligence.pay import job_pay

# Weights sum to 100. Change them here and the whole agent re-prioritises.
W_SKILLS_CORE = 32
W_ROLE = 22
W_LOCATION = 16
W_EXPERIENCE = 14
W_SKILLS_BONUS = 8
W_RECENCY = 8
# Matches that earn the full skill points.
CORE_FOR_FULL = 5
BONUS_FOR_FULL = 4

SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead|head of|director|vp|architect|manager)\b", re.I
)
JUNIOR = re.compile(
    r"\b(junior|jr\.?|entry.level|new grad|graduate|associate|early career|fresher)\b",
    re.I,
)
YEARS = re.compile(
    r"(\d{1,2})\s*\+?\s*(?:-|to|–)?\s*(\d{1,2})?\s*\+?\s*years?", re.I
)
# "Trainee" is deliberately absent: Management Trainee is one of your targets
# and used to be killed here as if it were an internship.
INTERN = re.compile(r"\b(intern|internship|co-?op)\b", re.I)


@dataclass
class ScoreCard:
    score: int = 0
    reasons: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    killed: bool = False
    kill_reason: str = ""
    relevance: int = 0
    relevance_note: str = ""
    skills_alignment: int = 0
    eligibility: EligibilityResult = field(default_factory=EligibilityResult)

    def add(self, points: int, why: str) -> None:
        self.score += points
        if why:
            self.reasons.append(why)

    def kill(self, why: str) -> None:
        self.killed = True
        self.kill_reason = why
        self.score = 0
        self.reasons = [why]


# Tools and methods employers commonly ask analysts for. Any of these named in
# a posting but absent from your skills is reported as a gap, so you know
# before applying what the posting wants that your resumes do not show.
TECH_TERMS = [
    "SQL", "Excel", "Power BI", "Tableau", "Python", "R", "SAS", "SPSS", "Stata", "Alteryx",
    "Databricks", "Snowflake", "BigQuery", "Redshift", "Hadoop", "Spark", "Hive", "Airflow",
    "dbt", "Looker", "Looker Studio", "Qlik", "QlikView", "Power Apps", "Power Automate", "VBA",
    "Macros", "SAP", "Salesforce", "Jira", "Confluence", "Visio", "AWS", "Azure", "GCP",
    "Machine Learning", "Statistics", "Regression", "Forecasting", "A/B Testing", "Google Analytics",
    "PowerPoint", "Pandas", "NumPy", "DAX", "Power Query", "ETL", "MySQL", "PostgreSQL", "Oracle",
    "MongoDB", "Java", "Scala", "SQL Server", "SSIS", "SSRS", "Mixpanel", "Amplitude",
]


_RESUME_SKILLS: set[str] | None = None


def _resume_skill_keys() -> set[str]:
    """Every skill named in your resumes (from facts.json), lowercased.
    Loaded once. Falls back to an empty set if the fact bank is missing."""
    global _RESUME_SKILLS
    if _RESUME_SKILLS is None:
        try:
            from config import ROOT
            from resume.bank import FactBank

            bank = FactBank.load(ROOT / "resume" / "facts.json")
            keys = set()
            for item in bank.skill_items():
                head, _, inner = item.partition("(")
                keys.add(head.strip().lower())
                keys |= {x.strip().lower() for x in inner.rstrip(")").split(",") if x.strip()}
            _RESUME_SKILLS = keys
        except Exception:  # noqa: BLE001
            _RESUME_SKILLS = set()
    return _RESUME_SKILLS


def _missing_tools(text: str, p: Profile) -> list[str]:
    have = {s.lower() for s in p.core_skills + p.bonus_skills} | _resume_skill_keys()
    low = text.lower()
    out = []
    for t in TECH_TERMS:
        tl = t.lower()
        if tl in have or any(tl in h for h in have if len(tl) > 3):
            continue
        # A bare "R" needs a stricter, case-sensitive pattern.
        if t == "R":
            if re.search(r"(?<![\w&/])R(?=\s*(?i:programming|language|studio|,|/|\s+or\s+python))", text):
                out.append(t)
            continue
        if _has_term(low, t):
            out.append(t)
    return out


def _has_term(haystack: str, term: str) -> bool:
    """Word-boundary match so 'go' does not match 'going' and 'R' does not
    match every capital R in the posting."""
    t = term.strip().lower()
    if not t:
        return False
    if not re.search(r"\w", t):
        return t in haystack
    return re.search(rf"(?<!\w){re.escape(t)}(?!\w)", haystack) is not None


def _years_required(text: str) -> int | None:
    """Smallest 'N years' figure in the posting, which is almost always the
    minimum requirement."""
    best = None
    for lo, hi in YEARS.findall(text):
        try:
            n = int(lo)
        except ValueError:
            continue
        if 0 <= n <= 25:
            best = n if best is None else min(best, n)
    return best


def score_job(job: Job, p: Profile) -> ScoreCard:
    card = ScoreCard()
    hay = job.haystack

    # --- kill switches, checked before anything is scored ----------------
    for bad in p.dealbreakers:
        if _has_term(hay, bad):
            card.kill(f"Dealbreaker found in posting: {bad}")
            return card

    for bad in p.exclude_roles:
        if _has_term(job.role.lower(), bad):
            card.kill(f"Role title contains excluded term: {bad}")
            return card

    if INTERN.search(job.role) and "Intern" in p.exclude_roles:
        card.kill("Internship, and internships are excluded")
        return card

    # --- core skills -----------------------------------------------------
    core_hits = [s for s in p.core_skills if _has_term(hay, s)]
    card.matched = list(core_hits)
    # Gaps are tools the posting asks for that you do not list, not your own
    # skills the posting happens not to mention.
    card.missing = _missing_tools(f"{job.role} {job.description}", p)
    if p.core_skills:
        ratio = len(core_hits) / len(p.core_skills)
        card.skills_alignment = round(100 * ratio)
        # Postings rarely name more than a handful of tools, so the full points
        # come at CORE_FOR_FULL matches rather than at all ten of your skills.
        # Before, a Data Analyst posting naming SQL and Excel got 6 of 32.
        pts = round(W_SKILLS_CORE * min(1.0, len(core_hits) / min(CORE_FOR_FULL, len(p.core_skills))))
        if core_hits:
            card.add(pts, f"Matches {len(core_hits)} of your core skills: {', '.join(core_hits)}")
        else:
            card.add(0, "None of your core skills appear in the posting")

    # --- bonus skills ----------------------------------------------------
    bonus_hits = [s for s in p.bonus_skills if _has_term(hay, s)]
    if p.bonus_skills and bonus_hits:
        ratio = min(1.0, len(bonus_hits) / min(BONUS_FOR_FULL, len(p.bonus_skills)))
        card.add(
            round(W_SKILLS_BONUS * ratio),
            f"Also mentions {', '.join(bonus_hits)}",
        )
        card.matched += bonus_hits

    # --- role title ------------------------------------------------------
    # Relevance is judged by target families, not by any shared word. The old
    # word-overlap rule gave half the title points to every "Payroll Analyst".
    role_lower = job.role.lower()
    exact = [r for r in p.target_roles if _has_term(role_lower, r)]
    rel, rel_note, _families = role_relevance(job.role, job.description)
    # A target phrase inside an HR, support or back-office title
    # ("Operations Analyst - Middle Office"), or a job whose text is HR or
    # unrelated work, does not make it a target.
    if exact and not out_of_domain(job.role) and not hard_no(rel_note):
        rel = max(rel, 100)
        rel_note = f"title matches a role you want: {exact[0]}"
    card.relevance, card.relevance_note = rel, rel_note
    card.add(round(W_ROLE * rel / 100), rel_note[:1].upper() + rel_note[1:])

    # --- eligibility: experience, seniority, location, qualifications ----
    elig = assess(
        job.role, job.description, job.location, job.remote,
        max_years=p.max_experience, stretch_years=p.max_experience,
    )
    card.eligibility = elig

    if elig.location in ("india", "remote_india"):
        card.add(W_LOCATION, f"Location works ({job.location or 'remote'})")
    elif elig.location == "remote_abroad":
        card.add(round(W_LOCATION * 0.75), f"Remote job listed abroad ({job.location or 'remote'})")
    elif elig.location == "unknown":
        card.add(round(W_LOCATION * 0.4), "Location not clear from the listing")
    else:
        card.add(0, f"Location is outside India: {job.location}")

    exp = elig.experience
    if exp.min_years is not None:
        if exp.min_years <= p.max_experience:
            card.add(W_EXPERIENCE, f"Asks for {exp.label()}, inside your range")
        else:
            card.add(0, f"Asks for {exp.label()}, past your range")
    elif exp.fresher_ok or JUNIOR.search(job.role):
        card.add(W_EXPERIENCE, "Explicitly early career")
    elif SENIOR.search(job.role) and p.max_experience < 5:
        card.add(0, "Senior title, likely above your band")
    else:
        card.add(round(W_EXPERIENCE * 0.5), "Experience requirement unclear")

    # --- recency ---------------------------------------------------------
    card.add(_recency_points(job), _recency_note(job))

    # --- salary floor, only ever subtracts -------------------------------
    # Only a figure the posting states, in your currency, is compared.
    pay = job_pay(job)
    yearly = pay.annual() if pay is not None and pay.currency == p.salary_currency else None
    if p.min_salary and yearly and yearly[1] < p.min_salary:
        card.add(-15, f"Stated pay ({pay.label()}) is below your floor")

    card.score = max(0, min(100, card.score))
    return card


def _recency_days(job: Job) -> int | None:
    return age_days(job.posted_at)


def _age_when_found(job: Job) -> int | None:
    """How old the posting was when the agent first found it. Recency points
    use this, so a job does not lose points (and drop out of the report)
    just because it stays open for a few more days."""
    days = _recency_days(job)
    if days is None:
        return None
    since_found = age_days(job.first_seen) or 0
    return max(0, days - since_found)


def _recency_points(job: Job) -> int:
    days = _age_when_found(job)
    if days is None:
        return round(W_RECENCY * 0.5)
    if days <= 7:
        return W_RECENCY
    if days <= 21:
        return round(W_RECENCY * 0.6)
    if days <= 45:
        return round(W_RECENCY * 0.25)
    return 0


def _recency_note(job: Job) -> str:
    days = _recency_days(job)
    if days is None:
        return ""
    if days <= 7:
        return f"Posted {days} day(s) ago"
    found = _age_when_found(job)
    if found is not None and found <= 7:
        return f"Posted {days} days ago, found within a week of posting"
    if days > 45:
        return f"Posted {days} days ago, probably cold"
    return f"Posted about {days} days ago"
