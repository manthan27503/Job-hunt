"""Writes the text of your outreach. Never sends it.

Two shapes come out of here:

  * a short cold email, when the posting gave us a real human address
    (mostly Hacker News). This is the one that gets replies.
  * a cover note, when the job only has an application form. You paste this
    into the "why do you want to work here" box.

If an LLM is available (NVIDIA NIM primary, Ollama fallback), the body is
written by the model from the posting and your pitch. If not, you still get
a usable template with the specifics filled in.
"""

from __future__ import annotations

import re

from config import Settings
from core.models import Job
from intelligence.llm import LLMClient

SYSTEM = (
    "You write short cold emails for a job seeker. "
    "Plain spoken, specific, no corporate filler. "
    "Never invent experience the candidate did not claim. "
    "No em dashes or en dashes anywhere. Use ordinary punctuation. "
    "Reply with JSON only."
)

PROMPT = """Write a cold outreach email for this candidate about this job.

Candidate:
{profile}

Job:
Company: {company}
Role: {role}
Location: {location}
What the posting says (truncated): {description}

Why the scorer liked it: {reason}
Skills the candidate has that the posting asks for: {matched}

Rules:
- Under 140 words in the body.
- Open with one concrete sentence about this specific job or company, not a greeting formula.
- One short paragraph on why they fit, naming at most two real skills from the matched list.
- End with a direct, low pressure ask.
- No bullet points. No "I am writing to express my interest". No "I am excited".
- Do not claim years of experience or past employers that were not given.
- Do not use em dashes or en dashes.

Reply as JSON with exactly these keys:
  "subject": under 60 characters, specific, no clickbait
  "body": the email body, no greeting line, no sign off
"""

_DASHES = re.compile(r"[–—]")


def plain(text: str) -> str:
    """Replace em and en dashes with a plain hyphen. Employer job titles
    often contain them; nothing you send should."""
    return _DASHES.sub("-", text or "")


def _clean(text: str) -> str:
    """Strip dashes the model or a job title slipped in, and normalise whitespace."""
    text = plain(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _fallback(job: Job, s: Settings) -> tuple[str, str]:
    """Template used when Ollama is unavailable.

    Two shapes, because a cold email and a cover note are not the same thing.
    A note pasted into an application form cannot say "rather than go through
    the form"; it IS the form.
    """
    p = s.profile
    matched = [m for m in (job.matched_skills or "").split(", ") if m][:2]
    skills = " and ".join(matched) if matched else ", ".join(p.core_skills[:2])
    subject = plain(f"{p.name or 'Application'} re: {job.role}")[:60]
    pitch = p.pitch or f"I work mainly in {skills}."
    project = _closest_project(job, s)
    example = f" The closest example of that work is my {project}." if project else ""

    if job.contact_email:
        body = (
            f"I saw the {job.role} opening at {job.company} and wanted to write "
            f"to you directly.\n\n"
            f"{pitch} The parts of the posting that line up with what I actually "
            f"do are {skills}.{example}\n\n"
            f"My resume is attached. Happy to answer anything here, or to talk "
            f"if that is easier. Would you be open to a short conversation?"
        )
    else:
        body = (
            f"I am applying for the {job.role} role at {job.company}.\n\n"
            f"{pitch} The parts of this role that line up most closely with what "
            f"I have actually done are {skills}.{example}\n\n"
            f"I would welcome the chance to talk through any of it in more detail."
        )
    return subject, _clean(body)


def _closest_project(job: Job, s: Settings) -> str:
    """Name your project whose stack best overlaps the posting, using only
    the project names and stacks in facts.json. Returns "" if none fits."""
    try:
        from resume.bank import FactBank

        bank = FactBank.load(s.resume_facts)
    except Exception:  # noqa: BLE001
        return ""
    text = f"{job.role} {job.description}".lower()
    best, best_hits = "", 0
    for proj in bank.projects:
        stack = [x.strip() for x in re.split(r"[,()]", proj.get("stack", "")) if x.strip()]
        hits = sum(1 for x in stack if x.lower().replace("advanced ", "") in text)
        if hits > best_hits:
            best, best_hits = f"{proj.get('name', '')} project ({proj.get('stack', '')})", hits
    return best


def compose(job: Job, s: Settings, llm: LLMClient | None) -> tuple[str, str]:
    """Return (subject, body). Falls back to a template when the model is
    unavailable or returns nonsense."""
    if llm is not None and llm.available():
        result = llm.generate_json(
            PROMPT.format(
                profile=s.profile.summary(),
                company=job.company,
                role=job.role,
                location=job.location or "not stated",
                description=(job.description or "")[:2000],
                reason=job.reason or "",
                matched=job.matched_skills or "none recorded",
            ),
            system=SYSTEM,
            task="deep",
            job_id=job.job_id,
            prompt_version="outreach.v2",
        )
        if result:
            subject = _clean(str(result.get("subject") or ""))[:78]
            body = _clean(str(result.get("body") or ""))
            # Guard against the model returning an empty or stub answer.
            if subject and len(body.split()) >= 25:
                return subject, body
    return _fallback(job, s)


def signature(s: Settings) -> str:
    p = s.profile
    lines = [p.name or "", p.headline or ""]
    for label, value in (
        ("GitHub", p.github),
        ("LinkedIn", p.linkedin),
        ("Portfolio", p.portfolio),
    ):
        if value:
            lines.append(f"{label}: {value}")
    if p.email:
        lines.append(p.email)
    return "\n".join(l for l in lines if l)
