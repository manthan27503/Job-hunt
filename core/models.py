"""Data model. One Job record flows through the whole pipeline and picks up
fields as it goes."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field, fields
from enum import Enum

from core.clock import utc_iso


class Decision(str, Enum):
    APPLY = "APPLY"
    APPLY_LATER = "APPLY_LATER"
    WATCH = "WATCH"
    SKIP = "SKIP"
    UNDECIDED = "UNDECIDED"


class JobStatus(str, Enum):
    NEW = "NEW"
    SCORED = "SCORED"
    DRAFTED = "DRAFTED"
    SENT = "SENT"                  # you sent an outreach email yourself
    APPLIED = "APPLIED"            # you applied through the link yourself
    NOT_RELEVANT = "NOT_RELEVANT"  # you looked and it is not for you
    REJECTED = "REJECTED"          # the employer said no
    ARCHIVED = "ARCHIVED"
    REFERRAL = "REFERRAL"          # waiting for a referral; still shown in the report


# Statuses that mean you already acted. The agent stops recommending these.
ACTED = {
    JobStatus.SENT.value,
    JobStatus.APPLIED.value,
    JobStatus.NOT_RELEVANT.value,
    JobStatus.REJECTED.value,
    JobStatus.ARCHIVED.value,
}
# Statuses only you set. A run never replaces them with SCORED or DRAFTED.
USER_SET = ACTED | {JobStatus.REFERRAL.value}


class Verification(str, Enum):
    OPEN = "open"            # evidence from the employer's own system that it accepts applications
    UNCERTAIN = "uncertain"  # listed somewhere, but the employer page was not confirmed
    CLOSED = "closed"        # the employer system says it is gone or not accepting
    EXPIRED = "expired"      # posting date is older than MAX_POSTING_AGE_DAYS
    UNCHECKED = ""


class Eligibility(str, Enum):
    ELIGIBLE = "eligible"
    STRETCH = "stretch"        # e.g. asks for 3 years; realistic but not certain
    INELIGIBLE = "ineligible"  # a mandatory requirement you do not meet
    UNKNOWN = ""


_WS = re.compile(r"\s+")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _norm(s: str) -> str:
    return _NON_ALNUM.sub("-", (s or "").strip().lower()).strip("-")


def make_job_id(company: str, role: str, url: str) -> str:
    """Stable identity for a posting.

    Deliberately excludes description and location: the same role gets
    reworded and relisted constantly, and we do not want that to look like a
    new job. URL is normalised to drop tracking params, which are the single
    biggest cause of phantom duplicates.
    """
    clean_url = (url or "").split("?")[0].rstrip("/").lower()
    seed = f"{_norm(company)}|{_norm(role)}|{clean_url}"
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


def _now() -> str:
    return utc_iso()


@dataclass
class Job:
    company: str = ""
    role: str = ""
    source: str = ""
    job_url: str = ""
    description: str = ""
    location: str = ""
    remote: bool = False
    salary_min: int = 0
    salary_max: int = 0
    salary_currency: str = ""
    contact_email: str = ""
    contact_name: str = ""     # a person, only when the posting names one
    contact_source: str = ""   # where the contact address was published
    posted_at: str = ""
    posted_verified: bool = False  # True when the date came from the employer system

    job_id: str = ""
    score: int = 0
    rule_score: int = 0
    llm_score: int = 0
    role_relevance: int = 0    # 0-100, does the title and work match your targets
    skills_alignment: int = 0  # 0-100, share of your skills the posting asks for
    decision: str = Decision.UNDECIDED.value
    reason: str = ""
    matched_skills: str = ""
    missing_skills: str = ""
    risks: str = ""            # missing requirements and red flags, plain words

    req_id: str = ""
    experience: str = ""       # what the posting asks for, e.g. "0-2 years"
    eligibility: str = Eligibility.UNKNOWN.value
    eligibility_notes: str = ""

    verification: str = Verification.UNCHECKED.value
    verified_at: str = ""      # IST, when verification last ran
    verify_evidence: str = ""
    fallback_url: str = ""     # trusted search URL when direct posting URL unverifiable
    fallback_note: str = ""    # where the fallback domain came from
    original_source: str = ""  # for aggregators, the site that originally listed it
    dup_of: str = ""           # job_id of the canonical record when this is a duplicate
    manual_verification: str = ""  # "open"/"closed" decided by the user
    manual_verified_at: str = ""  # IST when manual decision was recorded
    manual_url: str = ""        # user-supplied posting URL override

    status: str = JobStatus.NEW.value
    draft_path: str = ""
    resume_variant: str = ""      # which existing resume to send
    resume_file: str = ""         # its filename
    resume_why: str = ""          # why that one, in plain words
    tailored_resume: str = ""     # path to the tailored PDF, when written

    first_seen: str = ""
    last_seen: str = ""
    reported_at: str = ""      # when it first appeared in a daily report
    closed_at: str = ""
    scraped_at: str = ""
    updated_at: str = ""
    notes: str = ""

    def __post_init__(self) -> None:
        self.company = _WS.sub(" ", self.company or "").strip()
        self.role = _WS.sub(" ", self.role or "").strip()
        self.location = _WS.sub(" ", self.location or "").strip()
        if not self.job_id:
            self.job_id = make_job_id(self.company, self.role, self.job_url)
        if not self.scraped_at:
            self.scraped_at = _now()
        self.updated_at = self.updated_at or self.scraped_at
        self.first_seen = self.first_seen or self.scraped_at
        self.last_seen = self.last_seen or self.scraped_at

    def touch(self) -> None:
        self.updated_at = _now()

    @property
    def acted(self) -> bool:
        return self.status in ACTED

    @property
    def user_set(self) -> bool:
        return self.status in USER_SET

    @property
    def pay(self) -> str:
        """Pay as the posting states it, or "not stated". Never estimated."""
        from intelligence.pay import pay_label

        return pay_label(self)

    @property
    def haystack(self) -> str:
        """Everything a rule might want to pattern match against, lowercased
        once so the rules do not each pay for it."""
        return " ".join(
            [self.role, self.description, self.location, self.company]
        ).lower()

    def to_row(self) -> dict:
        d = asdict(self)
        for key, value in d.items():
            if isinstance(value, bool):
                d[key] = "1" if value else "0"
        return {k: ("" if v is None else str(v)) for k, v in d.items()}

    @classmethod
    def from_row(cls, row: dict) -> "Job":
        """Build from a CSV row. Columns missing from older files fall back to
        defaults, so a jobs.csv written by an earlier version still loads."""
        kwargs = {}
        for f in fields(cls):
            if f.name not in row or row[f.name] is None:
                continue
            raw = row[f.name]
            if f.type in ("bool", bool):
                kwargs[f.name] = raw in ("1", "True", "true")
            elif f.type in ("int", int):
                try:
                    kwargs[f.name] = int(raw or 0)
                except ValueError:
                    kwargs[f.name] = 0
            else:
                kwargs[f.name] = raw
        return cls(**kwargs)


FIELDNAMES = list(Job().to_row().keys())


@dataclass
class SourceResult:
    name: str
    jobs: list[Job] = field(default_factory=list)
    error: str = ""
    seconds: float = 0.0
    warnings: list[str] = field(default_factory=list)  # partial failures
    complete: bool = True   # False when some boards or queries failed

    @property
    def ok(self) -> bool:
        return not self.error


@dataclass
class RunResult:
    sources: list[SourceResult] = field(default_factory=list)
    collected: int = 0
    new: int = 0
    duplicates: int = 0          # same posting seen again (same id)
    cross_duplicates: int = 0    # same vacancy from a second source
    filtered_out: int = 0        # outside India, blocked employer and similar
    killed: int = 0
    scored: int = 0
    llm_calls: int = 0
    drafted: int = 0
    blocked: int = 0
    verified_open: int = 0
    uncertain: int = 0
    closed: int = 0
    expired: int = 0
    fallback_links: int = 0     # search links on the employer's own site
    contacts_found: int = 0
    resumes_matched: int = 0
    resumes_tailored: int = 0
    pdfs_generated: int = 0
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0
    counts: dict = field(default_factory=dict)
    delta: object = None          # core.history.Delta
    digest_path: str = ""
    report_path: str = ""
    report_html: str = ""
    notes: dict = field(default_factory=dict)   # resume, cache, connection and source-health notes
