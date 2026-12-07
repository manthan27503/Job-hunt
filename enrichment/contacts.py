"""Contact discovery, with attribution as a hard requirement.

The rule this module enforces: an email address is only ever reported if it
was actually observed somewhere the company controls. Nothing is guessed.

That rule is worth stating plainly because almost every tool in this category
breaks it. They take a recruiter's name from LinkedIn, apply a pattern like
first.last@company.com, slap a confidence score on it, and hand you an address
that was never published anywhere. Those guesses bounce, they land in spam
traps, and sending to them is how a domain gets your address blocked. This
module will return "no contact found" instead, every time.

Tiers, best first:

  1. posting      an address printed in the job posting itself
  2. careers_page an address on the company's own domain, found on a page
                  the company publishes
  3. careers_form no address exists; the official application link is the
                  correct route, and that is what gets reported

There is deliberately no pattern generator and no third party email-finder
API. If you want tier 2 to work, fill in COMPANY_DOMAINS in .env.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from core.models import Job

# Each domain label must contain real characters, so a sentence-ending period
# after an address is not swallowed into it. "Write to careers@acme.com."
# yields careers@acme.com, not careers@acme.com. which would bounce.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")

# Addresses that belong to the platform, not the employer.
PLATFORM_DOMAINS = {
    "greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com",
    "smartrecruiters.com", "workday.com", "news.ycombinator.com",
    "remoteok.com", "arbeitnow.com", "example.com", "sentry.io",
    "wordpress.org", "w3.org", "schema.org", "googleapis.com",
}

# Local parts that are plainly not a hiring route.
JUNK_LOCAL = {
    "noreply", "no-reply", "donotreply", "do-not-reply", "privacy",
    "legal", "abuse", "postmaster", "webmaster", "sentry", "unsubscribe",
    "security", "dpo", "gdpr",
}

# Local parts that are a hiring route, ranked.
HIRING_LOCAL = [
    "careers", "jobs", "recruiting", "recruitment", "hiring", "talent",
    "hr", "people", "joinus", "work", "apply",
]

CAREERS_PATHS = ["/careers", "/jobs", "/careers/contact", "/contact", "/about/contact"]


@dataclass
class Contact:
    email: str = ""
    tier: str = "careers_form"   # posting, careers_page, careers_form
    evidence: str = ""           # where it was seen, so you can check it
    apply_url: str = ""
    note: str = ""

    @property
    def found(self) -> bool:
        return bool(self.email)


def _domain_of(email: str) -> str:
    return email.rsplit("@", 1)[-1].lower()


def _is_platform(email: str) -> bool:
    d = _domain_of(email)
    return any(d == p or d.endswith("." + p) for p in PLATFORM_DOMAINS)


def _is_junk(email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    return any(local.startswith(j) for j in JUNK_LOCAL)


def _rank(email: str) -> int:
    """Prefer a role address over a personal one. A role address survives the
    recruiter changing jobs and is unambiguously a hiring channel."""
    local = email.split("@", 1)[0].lower()
    for i, token in enumerate(HIRING_LOCAL):
        if token in local:
            return i
    return len(HIRING_LOCAL)


def _usable(email: str, allow_domain: str = "") -> bool:
    if _is_platform(email) or _is_junk(email):
        return False
    if allow_domain:
        d = _domain_of(email)
        root = allow_domain.lower().lstrip("www.")
        if not (d == root or d.endswith("." + root)):
            return False
    return True


# A person's name is only taken when the posting explicitly labels it as the
# hiring contact. No guessing from author fields or signatures.
#
# The label is matched case-insensitively via a scoped (?i:) group, but the
# name itself stays case-sensitive so that "contact the team" cannot be read
# as a person. Flagging the whole pattern re.I would break that.
NAME_LABELS = re.compile(
    r"(?i:reach\s+out\s+to|contact|email|write\s+to|questions\s+to|"
    r"hiring\s+manager|recruiter|talent\s+partner|point\s+of\s+contact|poc)"
    r"\s*[:\-]?\s*"
    r"([A-Z][a-z]{1,15}(?:\s+[A-Z][a-z]{1,15}){1,2})",
)

# Words that look like names to the regex but are not people.
NOT_A_NAME = {
    "the", "our", "your", "this", "we", "us", "human", "resources", "talent",
    "acquisition", "team", "hiring", "manager", "recruiter", "please", "apply",
    "job", "role", "position", "india", "careers", "support", "help",
}


def name_from_posting(job: Job) -> str:
    """Extract a hiring contact's NAME when the posting states one outright.

    This exists because an address usually is not published but a name
    sometimes is, and a name is enough for you to find the person on LinkedIn
    yourself. The agent gives you the name it was told; it does not turn that
    name into an email address.
    """
    text = job.description or ""
    for match in NAME_LABELS.finditer(text):
        candidate = " ".join(match.group(1).split())
        parts = candidate.lower().split()
        if any(p in NOT_A_NAME for p in parts):
            continue
        if len(candidate) > 40:
            continue
        return candidate
    return ""


def from_posting(job: Job) -> Contact | None:
    """Tier 1. An address the company printed next to the role.

    This is the strongest attribution available anywhere: the employer chose
    to publish it alongside the job. Hacker News posts are the usual source.
    """
    blob = f"{job.description or ''} {job.contact_email or ''}"
    found = [e for e in EMAIL.findall(blob) if _usable(e)]
    if not found:
        return None
    found.sort(key=_rank)
    return Contact(
        email=found[0],
        tier="posting",
        evidence=f"printed in the {job.source} posting",
        apply_url=job.job_url,
    )


def from_careers_page(
    client: httpx.Client, company_domain: str
) -> Contact | None:
    """Tier 2. An address published on a page the company itself controls.

    Only same-domain addresses count. An address on acme.com for Acme is
    attributable; an address on a job board about Acme is not.
    """
    if not company_domain:
        return None
    root = company_domain.lower().replace("https://", "").replace("http://", "").strip("/")

    candidates: list[tuple[str, str]] = []
    for path in CAREERS_PATHS:
        url = f"https://{root}{path}"
        try:
            resp = client.get(url, timeout=12.0)
            if resp.status_code >= 400:
                continue
            text = resp.text or ""
        except Exception:  # noqa: BLE001
            continue
        for e in EMAIL.findall(text):
            if _usable(e, allow_domain=root):
                candidates.append((e, url))
        if candidates:
            break

    if not candidates:
        return None
    candidates.sort(key=lambda t: _rank(t[0]))
    email, where = candidates[0]
    return Contact(
        email=email,
        tier="careers_page",
        evidence=f"published on {where}",
    )


def official_route(job: Job) -> Contact:
    """Tier 3. No attributable address exists, so the application link is the
    correct and only route. Reported as such rather than left blank."""
    return Contact(
        email="",
        tier="careers_form",
        apply_url=job.job_url,
        evidence="no publicly attributable address found",
        note=(
            "Apply through the official link. No email is listed here because "
            "none was published by the company, and guessing one would be a "
            "fabricated address."
        ),
    )


def find(job: Job, client: httpx.Client | None, domains: dict[str, str]) -> Contact:
    """Run the tiers in order and return the first real result.

    `domains` maps a lowercased company name to its web domain, from
    COMPANY_DOMAINS in .env. Without an entry, tier 2 is skipped; the agent
    does not try to guess what a company's website is.
    """
    hit = from_posting(job)
    if hit:
        return hit

    domain = domains.get((job.company or "").strip().lower(), "")
    if domain and client is not None:
        hit = from_careers_page(client, domain)
        if hit:
            hit.apply_url = job.job_url
            return hit

    return official_route(job)
