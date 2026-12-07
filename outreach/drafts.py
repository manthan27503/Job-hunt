"""Draft writer. This module deliberately contains no SMTP code at all.

There is no sender, no credentials in .env, no send command in the CLI. The
agent's job ends at producing something you can look at, edit, and send with
your own hands from your own mail client.

Output per job:
  drafts/<score>-<company>-<role>.eml   when we have a real email address
  drafts/<score>-<company>-<role>.md    when the job only has an apply form
plus drafts/INDEX.md, a scannable list of everything waiting on you.

The .eml is a real RFC 5322 message with your resume attached, so most mail
clients will open it as a ready-to-edit draft. Nothing is sent by opening it.
"""

from __future__ import annotations

import re
from email.message import EmailMessage
from mimetypes import guess_type
from pathlib import Path

from config import Settings
from core.models import Job, JobStatus
from intelligence.llm import Ollama
from outreach.composer import compose, plain, signature

_SAFE = re.compile(r"[^a-zA-Z0-9]+")


def _slug(text: str, limit: int = 40) -> str:
    return _SAFE.sub("-", (text or "")).strip("-").lower()[:limit] or "untitled"


def validated_tailored(job: Job) -> str:
    """The tailored PDF only if it passed the one-page checks in the approved
    template; a file from the old renderer is never attached or suggested."""
    path = job.tailored_resume or ""
    if not path.lower().endswith(".pdf") or not Path(path).exists():
        return ""
    try:
        from resume.pdf import is_current_format

        return path if is_current_format(Path(path)) else ""
    except Exception:  # noqa: BLE001
        return ""


def resume_for(job: Job, s: Settings) -> str:
    """Which PDF to attach: the tailored PDF for this job when one was
    generated and validated, else the recommended original variant, else the
    default from RESUME_PATH."""
    if validated_tailored(job):
        return job.tailored_resume
    if job.resume_file:
        candidate = s.resume_dir / job.resume_file
        if candidate.exists():
            return str(candidate)
        # The picker names a file from facts.json; match loosely in case the
        # download was renamed.
        stem = Path(job.resume_file).stem.lower()
        for found in s.resume_dir.glob("*.pdf"):
            if stem in found.stem.lower() or found.stem.lower() in stem:
                return str(found)
    return s.profile.resume_path


def _attach_resume(msg: EmailMessage, resume_path: str) -> bool:
    if not resume_path:
        return False
    p = Path(resume_path).expanduser()
    if not p.exists() or not p.is_file():
        return False
    ctype, _ = guess_type(p.name)
    maintype, _, subtype = (ctype or "application/octet-stream").partition("/")
    try:
        msg.add_attachment(
            p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name
        )
        return True
    except OSError:
        return False


def write_email_draft(job: Job, s: Settings, subject: str, body: str) -> Path:
    p = s.profile
    msg = EmailMessage()
    msg["To"] = job.contact_email
    msg["Subject"] = plain(subject)
    if p.email:
        msg["From"] = f"{p.name} <{p.email}>" if p.name else p.email
    # Not a real header, just a breadcrumb so you can trace a draft back to
    # the posting it came from.
    msg["X-Jobhunt-Url"] = job.job_url or ""
    msg["X-Jobhunt-Score"] = str(job.score)

    greeting = "Hi,"
    full = f"{greeting}\n\n{body}\n\n{signature(s)}"
    if job.job_url:
        full += f"\n\n(Ref: {job.job_url})"
    msg.set_content(full)

    attached = resume_for(job, s)
    if _attach_resume(msg, attached):
        msg["X-Jobhunt-Resume"] = Path(attached).name

    name = f"{job.score:03d}-{_slug(job.company)}-{_slug(job.role, 30)}.eml"
    path = s.draft_dir / name
    path.write_bytes(bytes(msg))
    return path


def write_note_draft(job: Job, s: Settings, subject: str, body: str) -> Path:
    """No contact address, so this is a cover note you paste into their form."""
    resume_line = ""
    tailored = validated_tailored(job)
    if tailored:
        resume_line += f"- Upload this resume: `{tailored}`\n"
    if job.resume_variant:
        label = "Based on" if tailored else "Send resume"
        resume_line += f"- {label}: **{job.resume_variant}** ({job.resume_file})\n"
        if job.resume_why:
            resume_line += f"- Why that one: {job.resume_why}\n"

    content = f"""# {plain(job.company)} - {plain(job.role)}

- Score: {job.score} ({job.decision})
- Location: {job.location or "not stated"}
- Source: {job.source}
- Apply: {job.job_url}
{resume_line}- Why it scored this way: {job.reason}

No publicly attributable contact address was found for this one, so apply
through the link above and paste the note below into the cover letter or
"why this role" field. No address is listed because the company did not
publish one, and a guessed address would be fabricated.

## Suggested subject, if there is a subject field

{subject}

## Note

{body}

{signature(s)}
"""
    name = f"{job.score:03d}-{_slug(job.company)}-{_slug(job.role, 30)}.md"
    path = s.draft_dir / name
    path.write_text(content, encoding="utf-8")
    return path


def draft_for(job: Job, s: Settings, llm: Ollama | None) -> Path:
    subject, body = compose(job, s, llm)
    if job.contact_email:
        path = write_email_draft(job, s, subject, body)
    else:
        path = write_note_draft(job, s, subject, body)
    job.draft_path = str(path)
    if not job.user_set:
        job.status = JobStatus.DRAFTED.value
    job.touch()
    return path


def write_index(jobs: list[Job], s: Settings) -> Path:
    """One file to open after a run. Sorted by score, highest first."""
    rows = sorted(jobs, key=lambda j: -j.score)
    lines = [
        "# Drafts waiting on you",
        "",
        "Nothing here has been sent. Open a .eml in your mail client, read it,",
        "change it so it sounds like you, then send it yourself.",
        "",
    ]
    if not rows:
        lines.append("No drafts this run.")
    for job in rows:
        name = Path(job.draft_path).name if job.draft_path else ""
        lines.append(f"## {job.score} | {job.company} | {job.role}")
        lines.append("")
        lines.append(f"- Decision: {job.decision}")
        lines.append(f"- Location: {job.location or 'not stated'}")
        lines.append(f"- Posting: {job.job_url}")
        if job.contact_email:
            lines.append(f"- Contact: {job.contact_email}")
        else:
            lines.append("- Contact: none found, apply via the link")
        lines.append(f"- Draft file: `{name}`")
        if job.resume_variant:
            lines.append(f"- Resume to send: {job.resume_variant} ({job.resume_file})")
        if validated_tailored(job):
            lines.append(f"- Tailored PDF: `{job.tailored_resume}`")
        lines.append(f"- Reason: {job.reason}")
        if job.notes:
            lines.append(f"- Notes: {job.notes}")
        lines.append("")
    path = s.draft_dir / "INDEX.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path
