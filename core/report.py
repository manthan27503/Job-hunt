"""Daily report: the one file to open after a run.

Sections, in the order you act on them:

  1. New today: verified open, eligible or a realistic stretch, not yet
     acted on. Full detail, tailored PDF and email draft per job.
  2. Waiting for referral: every job you ticked Referral, in its own
     section with the same full card, until you tick something else.
  3. Still open from earlier: same filter as new, already shown on a
     previous day, still not acted on. Same full detail as new jobs, plus the
     day each was first shown, so it never repeats as "new".
  4. Uncertain: good matches the agent could not confirm with the
     employer, kept apart from the main list.
  5. Run statistics, source health and errors.

Every job carries four status choices (core/marks.py): Not checked yet (the
default), Applied, Referral, Not interested. `jobhunt track` saves the ticks.

Written as Markdown and HTML to drafts/REPORT-<date>.md/.html, plus
REPORT-latest copies. A second run on the same day replaces that day's
report; earlier days are kept.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

from core.clock import age_days, ist_date, ist_stamp, now_utc
from core.marks import CHOICES, PORT, choice_of
from core.models import Decision, Job, JobStatus
from enrichment.verify import ats_from_url
from core.dedupe import ATS_SOURCES
from intelligence.eligibility import location_confirmed

RECOMMENDABLE = {Decision.APPLY.value, Decision.APPLY_LATER.value}


def validated_resume(job: Job) -> str:
    """The tailored PDF only if it passed the one-page checks in the approved
    template (its metadata says so). Files from the old renderer are not linked."""
    path = job.tailored_resume or ""
    if not path.endswith(".pdf") or not Path(path).exists():
        return ""
    try:
        from resume.pdf import is_current_format

        return path if is_current_format(Path(path)) else ""
    except Exception:  # noqa: BLE001
        return ""


def is_main(job: Job) -> bool:
    """Belongs in the main recommendations: verified open with the employer,
    a good match you are eligible for, and positively located in India."""
    return (
        job.source != "gemini_sheet"
        and job.verification == "open"
        and job.decision in RECOMMENDABLE
        and job.eligibility in ("eligible", "stretch")
        and location_confirmed(job.location, job.remote)
        and not job.dup_of
        and not job.acted
    )


def is_uncertain_candidate(job: Job) -> bool:
    """A good match whose vacancy could not be confirmed with the employer.

    This is about the vacancy itself (verification uncertain), not about the
    India/location eligibility: an employer-confirmed opening whose India
    location is not yet confirmed is not "the employer could not verify" the
    vacancy, so it is not placed here.
    """
    unverified = job.verification in ("uncertain", "")
    return (
        job.source != "gemini_sheet"
        and unverified
        and job.decision in RECOMMENDABLE
        and job.eligibility in ("eligible", "stretch")
        and not job.dup_of
        and not job.acted
    )


def is_sheet_lead(job: Job) -> bool:
    """Active row from the user's personal Gemini Google Sheet."""
    return (
        job.source == "gemini_sheet"
        and job.verification not in ("closed", "expired")
        and not job.acted
    )


def sheet_lead_sections(jobs: dict[str, Job], today: str | None = None) -> tuple[list[Job], list[Job]]:
    """Split active Gemini Sheet leads into (new_today, earlier)."""
    today = today or ist_date()
    active = [j for j in jobs.values() if is_sheet_lead(j)]
    new = [j for j in active if not j.reported_at or j.reported_at[:10] == today]
    earlier = [j for j in active if j not in new]

    def _sheet_score(j: Job) -> int:
        from collectors.sheets import parse_gemini_note

        meta = parse_gemini_note(j.notes)
        raw = meta.get("score", "")
        num = ""
        for ch in raw:
            if ch.isdigit():
                num += ch
            elif num:
                break
        return int(num) if num else j.score

    key = lambda j: (-_sheet_score(j), -j.score, j.company.lower())  # noqa: E731
    return sorted(new, key=key), sorted(earlier, key=key)


def is_referral(job: Job) -> bool:
    return job.status == JobStatus.REFERRAL.value and not job.dup_of


def split_sections(jobs: dict[str, Job], today: str | None = None) -> tuple[list[Job], list[Job], list[Job]]:
    """New, still open from earlier, uncertain. Referral jobs are left out:
    they have their own section (referral_section)."""
    today = today or ist_date()
    main = [j for j in jobs.values() if is_main(j) and not is_referral(j)]
    new = [j for j in main if not j.reported_at or j.reported_at[:10] == today]
    earlier = [j for j in main if j not in new]
    uncertain = [j for j in jobs.values() if is_uncertain_candidate(j) and not is_referral(j)]
    key = lambda j: (-j.score, j.company.lower())  # noqa: E731
    return sorted(new, key=key), sorted(earlier, key=key), sorted(uncertain, key=key)


def referral_section(jobs: dict[str, Job]) -> list[Job]:
    """Every job you ticked Referral, whatever its score, still open first.
    A job the employer closed stays too, flagged, so you know to stop waiting."""
    def key(j: Job):
        rank = 0 if j.verification == "open" else (2 if _gone(j) else 1)
        return (rank, -j.score, j.company.lower())

    return sorted((j for j in jobs.values() if is_referral(j)), key=key)


def _gone(job: Job) -> bool:
    return job.verification in ("closed", "expired")


def _official_link(job: Job) -> bool:
    """True when job_url points at the employer's own posting/system, not an
    aggregator. Aggregator URLs are never labelled as official links."""
    if job.source in ATS_SOURCES or job.source == "careers_pages":
        return True
    return bool(ats_from_url(job.job_url))


def _referral_state(job: Job) -> str:
    if job.verification == "closed":
        return "the employer has closed this job; tick Not interested to remove it"
    if job.verification == "expired":
        return "the posting is older than the age limit and may be filled; check the link"
    if job.verification == "open":
        return "still open with the employer"
    return "not confirmed by the employer; check the link"


CARRY_NOTE = ("Each job stays here every run until the employer closes it or you tick Applied, "
              "Referral or Not interested. Jobs left on Not checked yet keep coming back.")
REFERRAL_NOTE = ("Jobs you ticked Referral. They stay here, with the Referral label, every run until "
                 "you tick Applied, Not interested or Not checked yet.")


def _first_shown(job: Job) -> str:
    """Date the job first appeared in a report, with how many days ago."""
    if not job.reported_at:
        return "-"
    days = age_days(job.reported_at[:10])
    return f"{job.reported_at[:10]} ({days} days ago)" if days else job.reported_at[:10]


def _posted(job: Job) -> str:
    if not job.posted_at:
        return "not stated"
    days = age_days(job.posted_at)
    when = job.posted_at[:10]
    if job.posted_verified:
        return f"{when} ({days} days ago, from the employer's system)"
    return f"about {when} (not verified)"


def _missing(job: Job) -> str:
    bits = []
    if job.risks:
        bits.append(job.risks)
    if job.missing_skills:
        bits.append(f"posting asks for tools not on your resumes: {job.missing_skills}")
    return "; ".join(bits) or "none found"


def _why_uncertain(job: Job) -> str:
    if job.verification == "open":
        return "employer says open, but the location is not confirmed as India"
    return (job.verify_evidence or "not checked with the employer yet")[:160]


ERRORS_SHOWN = 40


def _errors_more(errors: list[str]) -> str:
    extra = len(errors) - ERRORS_SHOWN
    return f"{extra} more in logs\\jobhunt.log." if extra > 0 else ""


def _contact(job: Job) -> str:
    if job.contact_email:
        src = f" (source: {job.contact_source})" if job.contact_source else ""
        return f"{job.contact_email}{src}"
    return "none published by the employer; apply through the link"


def _draft_text(job: Job) -> str:
    p = Path(job.draft_path) if job.draft_path else None
    if not p or not p.exists():
        return ""
    if p.suffix == ".md":
        text = p.read_text(encoding="utf-8")
        marker = "## Note"
        return text.split(marker, 1)[1].strip() if marker in text else text
    try:
        from email import policy
        from email.parser import BytesParser

        msg = BytesParser(policy=policy.default).parsebytes(p.read_bytes())
        body = msg.get_body(preferencelist=("plain",))
        return f"Subject: {msg['Subject']}\n\n{body.get_content().strip() if body else ''}"
    except Exception:  # noqa: BLE001
        return ""


# --- Markdown -----------------------------------------------------------------


def _rank(employers, job: Job) -> str:
    """Short employer rank such as '#12', or '' when the employer is not listed."""
    e = employers.lookup(job.company) if employers is not None and len(employers) else None
    if e is None:
        return ""
    return "reference list" if e.is_reference else f"#{e.rank}"


def _employer_label(employers, job: Job) -> str:
    return employers.label_for(job.company) if employers is not None and len(employers) else ""


def _employer_heading(label: str) -> str:
    return "Employer" if label.startswith("on your reference list") else "Employer on priority list"


def _rotation_lines(employers, rotation) -> list[str]:
    if employers is None or not len(employers):
        return []
    shortlist = sum(1 for e in employers.employers if e.shortlisted)
    out = [
        f"The priority employer list has {len(employers.priority)} employers ({shortlist} on the verified shortlist), "
        f"in data/employers/priority_employers.xlsx. A rank is about the employer, never about a vacancy: "
        f"it does not change a job's match score or whether it is open.",
    ]
    ref = employers.reference
    if ref:
        out.append(
            f"Reference list from your job-market sheets: {len(ref)} more companies "
            f"(data/employers/reference_companies.xlsx), {sum(1 for e in ref if e.feed and e.every)} of them with a "
            f"public job feed that is searched every day."
        )
    p = (rotation or {}).get("portals") or {}
    if p:
        out.append(
            f"Daily company list (data/employers/company_portals.xlsx): {p['companies']} companies with their official "
            f"careers portal; {p['job_feed']} read through their job system, {p['careers_page']} careers pages opened "
            f"directly" + ("" if p.get("careers_page_collector_on") else " (careers page reading is switched off)")
            + (f"; {p['your_links']} of them from your own links (my_careers_links.xlsx)" if p.get("your_links") else "")
            + "."
        )
    if rotation and rotation.get("due"):
        added = rotation.get("added") or {}
        names = sorted(n for v in added.values() for n in v)
        out.append(
            f"Employer feeds due today: {rotation['due']}; added to the boards in .env: {len(names)}"
            + (f" ({', '.join(names[:25])}{', ...' if len(names) > 25 else ''})" if names else "") + "."
        )
        if rotation.get("skipped"):
            out.append(f"Not searched (collector disabled): {', '.join(rotation['skipped'][:10])}.")
    return out


ATTENTION_SHOWN = 25


def _health_lines(notes) -> list[str]:
    """Plain sentences about how the run went (resume, cache, connection, list age)."""
    notes = notes or {}
    out = []
    if notes.get("resumed"):
        out.append(f"This run picked up where an interrupted run stopped: {notes['resumed']} company boards and "
                   f"pages fetched earlier today were reused.")
    hits = notes.get("cache_hits") or {}
    if hits.get("pages") or hits.get("details"):
        out.append(f"Unchanged since the last run, so not downloaded again: {hits.get('pages', 0)} careers pages and "
                   f"{hits.get('details', 0)} job descriptions.")
    if notes.get("net_waits"):
        out.append(f"The internet connection dropped {notes['net_waits']} time(s) during the run; the agent waited for it.")
    if notes.get("manual_review"):
        out.append(str(notes["manual_review"]))
    if notes.get("fallbacks"):
        out.append(f"{notes['fallbacks']} listing(s) got a search link on the employer's own site")
    if notes.get("skipped"):
        out.append(f"{len(notes['skipped'])} board(s) skipped today because they answered 'not found' for days "
                   f"(tried again once a week).")
    age = notes.get("list_age_days")
    if age is not None and age >= 30:
        out.append(f"The daily company list was last refreshed {age} days ago. Refresh it with "
                   f"`.\\jobhunt.bat refresh-companies` (takes a few hours, run it when convenient).")
    return out


def _attention_rows(notes) -> list[dict]:
    return list((notes or {}).get("attention") or [])


def render_markdown(jobs: dict[str, Job], result, source_rows: list[dict], employers=None, rotation=None,
                    notes=None, applied=None) -> str:
    new, earlier, uncertain = split_sections(jobs)
    referral = referral_section(jobs)
    sheet_new, sheet_earlier = sheet_lead_sections(jobs)
    lines = [
        f"# Job report, {ist_date()}",
        "",
        f"Run finished {ist_stamp()}. Nothing has been sent or submitted. Open a link, apply yourself, "
        f"then tick your status in the HTML report (open it with `.\\jobhunt.bat track`).",
        "",
        "## At a glance",
        "",
        f"- New verified-open matches today: **{len(new)}**",
        f"- Gemini Google Sheet leads: **{len(sheet_new) + len(sheet_earlier)}** ({len(sheet_new)} new today, {len(sheet_earlier)} earlier)",
        f"- Waiting for referral: {len(referral)}",
        f"- Still open from earlier, not yet actioned: {len(earlier)}",
        f"- Good matches the agent could not verify: {len(uncertain)}",
        f"- Your status: {_status_counts(new + referral + earlier + uncertain)}",
        "",
    ]
    lines += _stats_md(result)

    lines += ["", "## New today: verified open", ""]
    if not new:
        lines.append("No new verified-open matches this run.")
    for i, j in enumerate(new, 1):
        lines += _job_md(i, j, _employer_label(employers, j))

    # Same card as a new job; numbering carries on from section to section.
    lines += ["", "## Waiting for referral", ""]
    if not referral:
        lines.append("None. Tick Referral on a job and it moves here from the next run.")
    else:
        lines += [f"All {len(referral)} shown, still open first. {REFERRAL_NOTE}", ""]
        for i, j in enumerate(referral, len(new) + 1):
            lines += _job_md(i, j, _employer_label(employers, j), shown_before=True, referral=True)

    lines += ["", "## Still open from earlier", ""]
    if not earlier:
        lines.append("None.")
    else:
        lines += [f"All {len(earlier)} shown, best score first. {CARRY_NOTE}", ""]
        for i, j in enumerate(earlier, len(new) + len(referral) + 1):
            lines += _job_md(i, j, _employer_label(employers, j), shown_before=True)

    lines += ["", "## Uncertain: vacancy not confirmed by the employer", ""]
    lines.append(
        "Listings left here could not be verified directly with the employer (for example: LinkedIn, Naukri, "
        "or Jooble links the agent cannot open, sites behind a bot check or rate limit). The vacancy itself is "
        "not confirmed; this is separate from the India/location eligibility shown for each job. Open the link "
        "and confirm the role before spending time on it."
    )
    lines.append("")
    if not uncertain:
        lines.append("None.")
    else:
        lines += [f"All {len(uncertain)} shown, best score first.", "",
                  "| id | your status | score | company | employer rank | role | location | experience | pay | eligibility | listed on | why not confirmed | link |",
                  "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for j in uncertain:
            why = _why_uncertain(j).replace("|", "/")
            link = f"[open]({j.job_url})"
            if j.fallback_url:
                note = (j.fallback_note or "").replace("|", "/")
                link += (f"<br>[search on the employer's site]({j.fallback_url})"
                         + (f" ({note})" if note else ""))
            if validated_resume(j):
                link += "; " + _files_md(j)
            lines.append(
                f"| {j.job_id[:8]} | {CHOICES[choice_of(j)]} | {j.score} | {j.company} | {_rank(employers, j) or '-'} | {j.role} | {j.location or '-'} | "
                f"{j.experience or 'not stated'} | {j.pay} | {j.eligibility} | {j.original_source or j.source} | {why} | "
                f"{link} |"
            )

    rot = _rotation_lines(employers, rotation)
    if rot:
        lines += ["", "## Priority employers", ""] + [f"- {r}" for r in rot]

    lines += ["", "## Sources", ""]
    lines += ["| source | listings | relevant | verified open | status |", "|---|---|---|---|---|"]
    for r in source_rows:
        lines.append(f"| {r['source']} | {r['collected']} | {r['relevant']} | {r['open']} | {r['status']} |")

    health = _health_lines(notes)
    if health:
        lines += ["", "## How the run went", ""] + [f"- {h}" for h in health]
    att = _attention_rows(notes)
    if att:
        lines += ["", "## Company boards and pages needing attention", "",
                  f"{len(att)} in total; full list with `.\\jobhunt.bat health`. A board that keeps failing has usually "
                  f"moved: put its new careers link in data/employers/my_careers_links.xlsx.", "",
                  "| source | company board or page | problem | last worked |", "|---|---|---|---|"]
        for r in att[:ATTENTION_SHOWN]:
            lines.append(f"| {r['collector']} | {r['target'][:80]} | {r['why'][:120]} | {r.get('last_ok') or 'never'} |")

    if result.errors:
        lines += ["", "## Errors and warnings", ""]
        lines += [f"- {e}" for e in result.errors[:ERRORS_SHOWN]]
        more = _errors_more(result.errors)
        if more:
            lines += ["", more]
    lines += ["", "## Sheet Leads (Gemini Google Sheet)", ""]
    if not (sheet_new or sheet_earlier):
        lines.append("No active leads in the Gemini Google Sheet.")
    else:
        if sheet_new:
            lines += ["### New today from Google Sheet", ""]
            for i, j in enumerate(sheet_new, 1):
                lines += _job_md(i, j, _employer_label(employers, j))
        if sheet_earlier:
            lines += ["### Earlier from Google Sheet", ""]
            for i, j in enumerate(sheet_earlier, len(sheet_new) + 1):
                lines += _job_md(i, j, _employer_label(employers, j), shown_before=True)
    lines += ["", applied_markdown(applied)]
    return "\n".join(lines) + "\n"


def _status_counts(jobs: list[Job]) -> str:
    n = {c: 0 for c in CHOICES}
    for j in jobs:
        n[choice_of(j)] += 1
    return ", ".join(f"{label.lower()} {n[c]}" for c, label in CHOICES.items())


def _files_md(job: Job) -> str:
    bits = []
    if validated_resume(job):
        bits.append(f"resume: `{Path(job.tailored_resume).name}`")
    if _draft_file(job):
        bits.append(f"draft: `{Path(job.draft_path).name}`")
    return "; ".join(bits) or "-"


def _stats_md(result) -> list[str]:
    return [
        "| run statistic | count |",
        "|---|---|",
        f"| listings discovered this run | {result.collected} |",
        f"| already known (same posting seen again) | {result.duplicates} |",
        f"| duplicates across sources removed | {result.cross_duplicates} |",
        f"| filtered out (outside India, off-target title, blocked employer) | {result.filtered_out} |",
        f"| verified open (all tracked jobs) | {result.verified_open} |",
        f"| uncertain (all tracked jobs) | {result.uncertain} |",
        f"| closed this run | {result.closed} |",
        f"| expired listings excluded this run | {result.expired} |",
        f"| tailored PDFs generated | {result.pdfs_generated} |",
        f"| email drafts written | {result.drafted} |",
        f"| failed sources | {sum(1 for s in result.sources if not s.ok)} |",
        f"| execution errors and warnings | {len(result.errors)} |",
    ]


def _pay_text(j: Job) -> str:
    pay = j.pay
    if pay == "not stated":
        return "not stated (no pay figure found in the posting)"
    return f"{pay}, as stated in the posting"


def _job_md(i: int, j: Job, employer: str = "", shown_before: bool = False, referral: bool = False) -> list[str]:
    out = [
        f"### {i}. {j.company}: {j.role}",
        "",
        f"- **Apply:** {j.job_url}  ({'official employer posting' if _official_link(j) else 'listing link'})",
        f"- **Your status:** {CHOICES[choice_of(j)]}",
    ]
    if j.fallback_url:
        note = j.fallback_note or ""
        out.append(
            f"- **Search on the employer's own site:** {j.fallback_url}"
            + (f"  ({note})" if note else "")
        )
    if referral:
        out.append(f"- **Job still open?** {_referral_state(j)}")
    out += [
        f"- **Match score:** {j.score}/100 ({j.decision}); role relevance {j.role_relevance}, skills alignment {j.skills_alignment}",
        f"- **Eligibility:** {j.eligibility}" + (f" ({j.eligibility_notes})" if j.eligibility_notes else ""),
        f"- **Location:** {j.location or 'not stated'}",
        f"- **Experience asked:** {j.experience or 'not stated'}",
        f"- **Pay:** {_pay_text(j)}",
        f"- **Posted:** {_posted(j)}",
    ]
    if shown_before:
        out.append(f"- **First shown in a report:** {_first_shown(j)}")
    out += [
        f"- **Why it matches:** {j.reason}",
        f"- **Missing requirements or risks:** {_missing(j)}",
    ]
    if employer:
        out.append(f"- **{_employer_heading(employer)}:** {employer}")
    if j.resume_variant:
        out.append(f"- **Recommended resume:** {j.resume_variant} ({j.resume_file}). {j.resume_why}")
    if validated_resume(j):
        out.append(f"- **Tailored PDF:** `{j.tailored_resume}` (one page, checks passed)")
    elif j.tailored_resume:
        out.append("- **Tailored PDF:** not ready yet (an old-format file is being replaced)")
    out.append(f"- **HR contact:** {_contact(j)}")
    if j.req_id:
        out.append(f"- **Requisition id:** {j.req_id}")
    out.append(f"- **Verification:** {j.verification}, {j.verify_evidence}" + (f" (checked {j.verified_at})" if j.verified_at else " (not checked this run)"))
    out.append(f"- **Mark it:** `.\\jobhunt.bat mark {j.job_id[:8]} --status APPLIED`")
    draft = _draft_text(j)
    if draft:
        out += ["", "<details><summary>Email or cover-note draft</summary>", "", "```text", draft, "```", "", "</details>"]
    out.append("")
    return out


# --- HTML -----------------------------------------------------------------------

CSS = """
:root{--bg:#fff;--fg:#1d1d1f;--muted:#666;--card:#f6f7f9;--line:#dde1e6;--ok:#137333;--warn:#b06000;--link:#0b57d0;--focus:#2a5db0}
@media (prefers-color-scheme:dark){:root{--bg:#121212;--fg:#e8e8e8;--muted:#a0a0a0;--card:#1d1f22;--line:#33363a;--ok:#81c995;--warn:#fdd663;--link:#8ab4f8;--focus:#5a8ee8}}
*{-ms-overflow-style:scrollbar;scrollbar-width:thin}
html{scroll-padding-top:76px}
body{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,Segoe UI,Arial,sans-serif;margin:0 auto;max-width:1000px;padding:16px}
@media (max-width:360px){body{padding:8px;max-width:100%}}
a{color:var(--link)}h1{margin:.2em 0}h2{margin-top:1.6em;border-bottom:1px solid var(--line);padding-bottom:.2em}
h2[id]{scroll-margin-top:76px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 16px;margin:12px 0}
@media (max-width:360px){.card{padding:10px 12px;margin:8px 0}}
.card h3{margin:.1em 0 .4em;font-size:17px}
.apply{display:inline-block;padding:6px 14px;border-radius:6px;background:var(--link);color:var(--bg);text-decoration:none;font-weight:600}
.tag{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:0 8px;margin-right:4px;font-size:13px}
.ok{color:var(--ok)}.warn{color:var(--warn)}.muted{color:var(--muted)}
table{border-collapse:collapse;width:100%;font-size:14px}td,th{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left;vertical-align:top}
dl{display:grid;grid-template-columns:max-content 1fr;gap:2px 12px;margin:.4em 0}dt{color:var(--muted)}dd{margin:0}
@media (max-width:360px){dl{grid-template-columns:1fr;gap:2px 0}}
pre{white-space:pre-wrap;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px}
.wrap{overflow-x:auto}
.mark{display:flex;flex-wrap:wrap;align-items:center;gap:4px 14px;margin:.2em 0 .7em;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg)}
.mark label{cursor:pointer;white-space:nowrap}.mark input{margin:0 4px 0 0;vertical-align:-2px}
.mark label:focus-within{outline:2px solid var(--focus);outline-offset:2px;border-radius:4px}
td .mark{flex-direction:column;align-items:flex-start;gap:0;margin:0;padding:0;border:none;background:none;font-size:13px}
.card[data-mark='applied']{border-left:5px solid var(--ok)}.card[data-mark='referral']{border-left:5px solid var(--warn)}
.card[data-mark='not_interested']{opacity:.6}
tr[data-mark='applied']{background:rgba(19,115,51,.08)}tr[data-mark='referral']{background:rgba(176,96,0,.08)}tr[data-mark='not_interested']{opacity:.6}
.sticky-bars{position:sticky;top:0;z-index:2;margin:10px 0}
.marks-bar{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 12px}
.marks-bar.source-bar{margin-top:6px}
@media (max-width:360px){.sticky-bars{margin:6px 0}.marks-bar{padding:6px 8px}}
.marks-bar button{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:999px;padding:2px 10px;margin:2px 2px 0 0;cursor:pointer}
.marks-bar button:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.marks-bar button.on{background:var(--link);color:var(--bg);border-color:var(--link)}
.marks-bar .count-link{color:var(--link);text-decoration:underline;cursor:pointer}
.marks-bar .count-link:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.disclosure{border:1px solid var(--line);border-radius:8px;margin:8px 0;background:var(--bg)}
.disclosure summary{padding:6px 10px;cursor:pointer;list-style:none;font-weight:600}
.disclosure summary::-webkit-details-marker{display:none}
.disclosure summary:focus-visible{outline:2px solid var(--focus);outline-offset:2px}
.disclosure > *{padding:0 10px 8px}
.aria-live{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0 0 0 0);border:white}
#mark-save{white-space:pre-wrap}
"""

# Your status per job. Each tick is kept in this browser at once and sent to the
# helper that `jobhunt track` runs on this computer. A tick that could not be sent
# waits in the browser and goes the next time the page is opened with the helper.
MARK_JS = """<script>(function(){
var API='http://127.0.0.1:%(port)d',KEY=%(key)s,GEN=%(gen)s,L=%(labels)s,SK='jobhunt-ticks',PK='jobhunt-pending',show='all',sourceFilter='all';
function rd(k){try{return JSON.parse(localStorage.getItem(k)||'{}')||{}}catch(e){return {}}}
function wr(k,v){try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}}
var ticks=rd(SK),pend=rd(PK),msg=document.getElementById('mark-save'),live=document.getElementById('mark-announce');
var items=[].slice.call(document.querySelectorAll('[data-id][data-mark]'));
function put(el,c){el.dataset.mark=c;var r=el.querySelector("input[value='"+c+"']");if(r)r.checked=true}
items.forEach(function(el){var t=ticks[el.dataset.id];if(t&&(pend[el.dataset.id]||t.t>GEN))put(el,t.c)});
function counts(){var n={};items.forEach(function(el){n[el.dataset.mark]=(n[el.dataset.mark]||0)+1});
document.querySelectorAll('[data-count]').forEach(function(s){s.textContent=n[s.dataset.count]||0})}
function filter(){items.forEach(function(el){
  var markMatch = show==='all' || el.dataset.mark===show;
  var inSheet = el.closest && el.closest('#tab-sheet-leads');
  var sourceMatch = inSheet || sourceFilter==='all' || el.dataset.source===sourceFilter;
  el.hidden = !(markMatch && sourceMatch);
});
document.querySelectorAll('[data-show]').forEach(function(b){b.classList.toggle('on',b.dataset.show===show)})
document.querySelectorAll('[data-source]').forEach(function(b){b.classList.toggle('on',b.dataset.source===sourceFilter)})}
function reapply(){if(show!=='all' || sourceFilter!=='all')filter()}
function say(t,forAgent){if(msg)msg.textContent=t;if(live){live.textContent=t;live.setAttribute('data-agent',forAgent?'1':'0')}}
var OFF='Saved in this browser only. Open the report with .\\\\jobhunt.bat track to save for the agent.';
function flush(){Object.keys(pend).forEach(function(id){var p=pend[id];
fetch(API+'/mark',{method:'POST',headers:{'Content-Type':'text/plain'},body:JSON.stringify({token:KEY,job_id:id,choice:p.c})})
.then(function(r){return r.json().then(function(j){return [r.status,j]})})
.then(function(a){if(pend[id]&&pend[id].t===p.t&&a[0]===200){delete pend[id];wr(PK,pend);say('Saved for the agent ('+a[1].company+': '+L[p.c]+').',true)}
else if(pend[id]&&pend[id].t===p.t){say('Not saved for the agent: '+(a[1].error||a[0])+'. Kept in this browser.',false)}
else{say('Saved in this browser; a newer choice for this job is pending.',false)}})
.catch(function(){if(pend[id]&&pend[id].t===p.t){say(OFF+' ('+Object.keys(pend).length+' waiting).',false)}})})}
document.addEventListener('change',function(e){var r=e.target;if(!r.name||r.name.indexOf('m-')!==0)return;
var el=r.closest('[data-id]'),id=el.dataset.id,t=new Date().toISOString();
if(pend[id]&&pend[id].t>t)return;
el.dataset.mark=r.value;ticks[id]={c:r.value,t:t};pend[id]={c:r.value,t:t};wr(SK,ticks);wr(PK,pend);counts();reapply();say('Saved in this browser ('+L[r.value]+').',false);flush()});
document.addEventListener('click',function(e){
  var b=e.target.closest&&e.target.closest('[data-show]');if(b){show=b.dataset.show;filter();return}
  var s=e.target.closest&&e.target.closest('[data-source]');if(s){sourceFilter=s.dataset.source;filter();return}
});
counts();
fetch(API+'/ping').then(function(){say('Connected: each tick is saved for the agent.');flush()}).catch(function(){say(OFF+'.',false)});
})();</script>"""

# Three tabs: the daily report (Jobs), Gemini Sheet Leads, and the Applied tab.
# The Applied part sits between markers so `jobhunt apply` can refresh it without a full run.
TAB_CSS = (
    "<style>nav.tabs{display:flex;gap:6px;border-bottom:1px solid var(--line,#dde1e6);margin:8px 0 4px}"
    "nav.tabs a{padding:6px 14px;border:1px solid var(--line,#dde1e6);border-bottom:none;border-radius:8px 8px 0 0;"
    "text-decoration:none;color:inherit}nav.tabs a.on{background:var(--card,#f6f7f9);font-weight:600}</style>"
)
TAB_NAV = (
    "<nav class='tabs'><a href='#jobs' target='_self' data-tab='jobs'>Jobs</a>"
    "<a href='#sheet-leads' target='_self' data-tab='sheet-leads'>Sheet Leads</a>"
    "<a href='#applied' target='_self' data-tab='applied'>Applied</a></nav>"
)


def _tab_nav(sheet_count: int | None = None) -> str:
    label = f"Sheet Leads ({sheet_count})" if sheet_count is not None else "Sheet Leads"
    return (
        "<nav class='tabs'><a href='#jobs' target='_self' data-tab='jobs'>Jobs</a>"
        f"<a href='#sheet-leads' target='_self' data-tab='sheet-leads'>{label}</a>"
        "<a href='#applied' target='_self' data-tab='applied'>Applied</a></nav>"
    )


TAB_JS = (
    "<script>(function(){function show(t){document.querySelectorAll('section.tab').forEach(function(s){"
    "s.hidden=s.id!=='tab-'+t});document.querySelectorAll('nav.tabs a').forEach(function(a){"
    "a.classList.toggle('on',a.dataset.tab===t)})}function cur(){return location.hash==='#applied'?'applied':"
    "(location.hash==='#sheet-leads'?'sheet-leads':'jobs')}"
    "window.addEventListener('hashchange',function(){show(cur())});show(cur())})();</script>"
)
APPLIED_START, APPLIED_END = "<!--applied:start-->", "<!--applied:end-->"

OUTCOME_TITLES = {
    "applied": "Applied",
    "needs_you": "Needs you",
    "couldnt": "Couldn't apply",
    "not_finished": "Not finished",
}
OUTCOME_HELP = {
    "applied": "The site's own confirmation page appeared after you clicked Submit, or you marked it APPLIED.",
    "needs_you": "Required questions your files do not answer. Answer them in the window next time, or add your "
                 "answer to data/apply_answers.json.",
    "couldnt": "The agent could not get to a form it can fill. Apply by hand through the link if you still want it.",
    "not_finished": "Skipped or the window was closed before Submit. Still in the queue.",
}


def _applied_detail(r: dict) -> str:
    if r.get("result") == "applied":
        extra = f"; you answered: {', '.join(r['unanswered'])}" if r.get("unanswered") else ""
        return (r.get("how") or "") + extra
    if r.get("result") == "needs_you" and r.get("unanswered"):
        return "questions left: " + "; ".join(r["unanswered"])
    return r.get("reason") or ""


def applied_markdown(applied: dict | None) -> str:
    applied = applied or {}
    rows = [APPLIED_START, "## Applied", ""]
    counts = ", ".join(f"{OUTCOME_TITLES[k].lower()} {len(applied.get(k, []))}" for k in OUTCOME_TITLES)
    rows += [f"Run `.\\jobhunt.bat apply` to fill forms on Greenhouse, Lever and Ashby; you click "
             f"Submit yourself. In the queue now: {applied.get('queued', 0)}. So far: {counts}.", ""]
    for key, title in OUTCOME_TITLES.items():
        items = applied.get(key, [])
        rows += [f"### {title} ({len(items)})", "", OUTCOME_HELP[key], ""]
        if not items:
            rows += ["None.", ""]
            continue
        rows += ["| id | when (IST) | company | role | site | details | link |", "|---|---|---|---|---|---|---|"]
        for r in items:
            detail = _applied_detail(r).replace("|", "/")
            rows.append(f"| {r['short_id']} | {r.get('at') or '-'} | {r['company']} | {r['role']} | {r['site']} | "
                        f"{detail or '-'} | [open]({r['url']}) |")
        rows.append("")
    rows.append(APPLIED_END)
    return "\n".join(rows)


def applied_html(applied: dict | None) -> str:
    applied = applied or {}
    parts = [APPLIED_START, "<section class='tab' id='tab-applied'><h2>Applied</h2>",
             f"<p>Run <code>.\\jobhunt.bat apply</code> to fill forms on Greenhouse, Lever and Ashby. "
             f"The agent fills the form in an Edge window and you click Submit yourself. In the queue now: "
             f"<b>{applied.get('queued', 0)}</b>.</p><p>"
             + " &middot; ".join(f"{OUTCOME_TITLES[k]}: <b>{len(applied.get(k, []))}</b>" for k in OUTCOME_TITLES)
             + "</p>"]
    for key, title in OUTCOME_TITLES.items():
        items = applied.get(key, [])
        parts.append(f"<h3>{title} ({len(items)})</h3><p class='muted'>{_e(OUTCOME_HELP[key])}</p>")
        if not items:
            parts.append("<p>None.</p>")
            continue
        parts.append("<div class='wrap'><table><tr><th>id</th><th>when (IST)</th><th>company</th><th>role</th>"
                     "<th>site</th><th>details</th><th>link</th></tr>")
        for r in items:
            parts.append(
                f"<tr><td><code>{_e(r['short_id'])}</code></td><td>{_e(r.get('at') or '-')}</td><td>{_e(r['company'])}</td>"
                f"<td>{_e(r['role'])}</td><td>{_e(r['site'])}</td><td>{_e(_applied_detail(r) or '-')}</td>"
                f"<td><a href='{_e(r['url'])}'>open</a></td></tr>"
            )
        parts.append("</table></div>")
    parts += ["</section>", APPLIED_END]
    return "".join(parts)


def _swap(text: str, block: str) -> str | None:
    a, b = text.find(APPLIED_START), text.find(APPLIED_END)
    if a < 0 or b < a:
        return None
    return text[:a] + block + text[b + len(APPLIED_END):]


def refresh_applied(out_dir: Path, applied: dict) -> list[Path]:
    """Rewrite only the Applied part of the latest report (and today's), so it
    is current after `jobhunt apply` without waiting for the next run. A report
    written before the tab existed gets the tab added around its content."""
    changed = []
    names = ["REPORT-latest.html", f"REPORT-{ist_date()}.html", "REPORT-latest.md", f"REPORT-{ist_date()}.md"]
    for name in names:
        p = out_dir / name
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        is_html = p.suffix == ".html"
        block = applied_html(applied) if is_html else applied_markdown(applied)
        new = _swap(text, block)
        if new is None:
            if is_html and "<body>" in text and "</body>" in text:
                head, rest = text.split("<body>", 1)
                body, tail = rest.rsplit("</body>", 1)
                new = (f"{head}<body>{TAB_CSS}{TAB_NAV}<section class='tab' id='tab-jobs'>{body}</section>"
                       f"{block}{TAB_JS}</body>{tail}")
            elif not is_html:
                new = text.rstrip("\n") + "\n\n" + block + "\n"
            else:
                continue
        p.write_text(new, encoding="utf-8")
        changed.append(p)
    try:
        from updater.sync_jobs import inject_saved_into_reports

        inject_saved_into_reports(out_dir)
    except Exception:
        pass
    return changed


def _e(text) -> str:
    return html.escape(str(text or ""))


def _draft_file(job: Job) -> str:
    """The draft file, only when it is still on disk."""
    return job.draft_path if job.draft_path and Path(job.draft_path).exists() else ""


def _fallback_html(job: Job) -> str:
    """The employer's own search link, when the listing link could not be trusted."""
    if not job.fallback_url:
        return ""
    note = job.fallback_note or ""
    title = f" title='{_e(note)}'" if note else ""
    return (f"<a href='{_e(job.fallback_url)}'{title}>search on the employer's site</a>")


def _links_html(job: Job, label: str) -> str:
    """Posting link, plus the checked tailored PDF and the draft when they exist."""
    links = [f"<a href='{_e(job.job_url)}'>{label}</a>"]
    fb = _fallback_html(job)
    if fb:
        links.append(fb)
    if validated_resume(job):
        links.append(f"<a href='{_e(Path(job.tailored_resume).resolve().as_uri())}'>resume</a>")
    if _draft_file(job):
        links.append(f"<a href='{_e(Path(job.draft_path).resolve().as_uri())}'>draft</a>")
    return " &middot; ".join(links)


def _mark_html(j: Job) -> str:
    """The four status choices for one job; 'Not checked yet' unless you ticked another."""
    cur = choice_of(j)
    opts = "".join(
        f"<label><input type='radio' name='m-{_e(j.job_id)}' value='{c}'{' checked' if c == cur else ''}>{label}</label>"
        for c, label in CHOICES.items()
    )
    return f"<div class='mark' role='radiogroup' aria-label='Your status'>{opts}</div>"


def _marks_bar(listed: list[Job]) -> str:
    n = {c: 0 for c in CHOICES}
    for j in listed:
        n[choice_of(j)] += 1
    counts = " &middot; ".join(f"{label}: <b data-count='{c}'>{n[c]}</b>" for c, label in CHOICES.items())
    buttons = "<button type='button' data-show='all' class='on'>All</button>" + "".join(
        f"<button type='button' data-show='{c}'>{label}</button>" for c, label in CHOICES.items())
    
    # Source filter buttons
    sources = {}
    for j in listed:
        src = (j.source or "unknown").lower()
        sources[src] = sources.get(src, 0) + 1
    source_items = sorted(sources.items(), key=lambda x: -x[1])
    source_buttons = "".join(
        f"<button type='button' data-source='{_e(s)}' title='{_e(s)} ({c})'>{_e(s).capitalize()} ({c})</button>"
        for s, c in source_items if s and s != "unknown"
    )
    source_bar = (
        f"<div class='marks-bar source-bar'><div><b>Filter by source</b></div>"
        f"<div>Show: <button type='button' data-source='all' class='on'>All</button>{source_buttons}</div></div>"
    )
    
    main_bar = (f"<div class='marks-bar'><div><b>Your status</b> &middot; {counts}</div>"
            f"<div>Show: {buttons}</div><div id='mark-save' class='muted'></div>"
            f"<div id='mark-announce' class='aria-live' aria-live='polite' aria-atomic='true'></div></div>")
    return f"<div class='sticky-bars'>{main_bar}{source_bar}</div>"


def _sheet_job_html(i: int, j: Job, employer: str = "", jobs: dict[str, Job] | None = None,
                    shown_before: bool = False) -> str:
    """Rich card for a Gemini Google Sheet lead, surfacing sheet metadata,
    recommended resume, tailored PDF, and link status directly."""
    from collectors.sheets import parse_gemini_note

    meta = parse_gemini_note(j.notes)
    elig_class = "ok" if j.eligibility == "eligible" else "warn"
    src = (j.source or "gemini_sheet").lower()
    canon = (jobs or {}).get(j.dup_of) if j.dup_of else None

    primary = [
        ("Location", _e(j.location or "not stated") + (f" ({_e(meta['mode'])})" if meta.get("mode") else "")),
        ("Experience asked", _e(meta.get("exp") or j.experience or "not stated")),
        ("Pay", _e(meta.get("pay") or _pay_text(j))),
    ]
    if meta.get("score"):
        primary.append(("Gemini Sheet Score", _e(meta["score"])))
    if meta.get("src"):
        primary.append(("Sheet Source", _e(meta["src"])))
    if meta.get("tools"):
        primary.append(("Tools in Sheet", _e(meta["tools"])))
    if meta.get("gaps"):
        primary.append(("Skill Gaps", _e(meta["gaps"])))
    if meta.get("flag"):
        primary.append(("Sheet Flag", _e(meta["flag"])))
    primary.append(("Eligibility", f"<span class='{elig_class}'>{_e(j.eligibility or 'from sheet')}</span> {_e(j.eligibility_notes)}"))
    primary.append(("JobHunt Score", f"{j.score}/100 ({j.decision}); role relevance {j.role_relevance}, skills alignment {j.skills_alignment}"))
    if canon is not None:
        note = "verified open in Jobs tab" if canon.verification == "open" else f"also listed in Jobs ({canon.source})"
        primary.append(("Cross-source match", _e(note)))
    if shown_before:
        primary.append(("First shown in a report", _e(_first_shown(j))))
    if j.resume_variant:
        cut_hint = f" (Sheet Cut: {meta['cut']})" if meta.get("cut") else ""
        primary.append(("Recommended resume", _e(f"{j.resume_variant}{cut_hint} ({j.resume_file}). {j.resume_why}")))
    elif meta.get("cut"):
        primary.append(("Sheet Resume Cut", _e(meta["cut"])))
    if validated_resume(j):
        uri = Path(j.tailored_resume).resolve().as_uri()
        primary.append(("Tailored PDF", f"<a href='{_e(uri)}'>{_e(Path(j.tailored_resume).name)}</a> (one page, checks passed)"))
    elif j.tailored_resume:
        primary.append(("Tailored PDF", "not ready yet (an old-format file is being replaced)"))
    else:
        primary.append(("Tailored PDF", "not generated yet"))
    primary_dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in primary)

    supporting = []
    if j.reason:
        supporting.append(("Why it matches", _e(j.reason)))
    missing = _missing(j)
    if missing and missing != "none found":
        supporting.append(("Missing or risks", _e(missing)))
    if employer:
        supporting.append((_employer_heading(employer), _e(employer)))
    supporting.append(("Verification", _e(f"{j.verification or 'sheet'}: {j.verify_evidence or 'from Google Sheet (link not scraped)'}"
                                         + (f" (checked {j.verified_at})" if j.verified_at else ""))))
    supporting.append(("Job id", f"<code>{_e(j.job_id[:8])}</code>"))
    supporting.append(("Posted / Added", _e(_posted(j))))
    supporting_dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in supporting)

    if j.job_url:
        btn_label = "Open official employer posting" if _official_link(j) else "Open listing link"
        apply_btn = f"<a class='apply' href='{_e(j.job_url)}'>{btn_label}</a>"
    else:
        apply_btn = "<span class='tag muted'>No link in Google Sheet</span>"

    draft = _draft_text(j)
    draft_html = f"<details class='disclosure'><summary>Email or cover-note draft</summary><pre>{_e(draft)}</pre></details>" if draft else ""
    support_html = f"<details class='disclosure'><summary>Supporting evidence & IDs</summary><dl>{supporting_dl}</dl></details>"
    return (
        f"<div class='card' data-id='{_e(j.job_id)}' data-mark='{choice_of(j)}' data-source='{_e(src)}'>"
        f"<h3>{i}. {_e(j.company)}: {_e(j.role)}</h3>{_mark_html(j)}"
        f"{apply_btn}{_fallback_html(j)}"
        f"<dl>{primary_dl}</dl>{support_html}{draft_html}</div>"
    )


def sheet_leads_html(jobs: dict[str, Job], employers=None) -> str:
    """Dedicated tab for active Gemini Google Sheet leads and their tailored resumes."""
    sheet_new, sheet_earlier = sheet_lead_sections(jobs)
    total = len(sheet_new) + len(sheet_earlier)
    parts = [
        "<section class='tab' id='tab-sheet-leads'>",
        "<h2>Sheet Leads (Gemini Google Sheet)</h2>",
        "<p class='muted'>Synced from your Google Sheet without HTML scraping. Supported ATS links are "
        "API-checked when possible; all other links use your Google Sheet data directly, and every active "
        "role gets a tailored 1-page resume PDF.</p>",
        f"<p><b>{total}</b> active sheet lead(s) &middot; <b>{len(sheet_new)}</b> new today "
        f"&middot; {len(sheet_earlier)} carried over from earlier</p>",
        "<p class='muted'><b>Jump to:</b> "
        f"<a class='count-link' href='#sheet-new-today' target='_self'>New today ({len(sheet_new)})</a> &middot; "
        f"<a class='count-link' href='#sheet-earlier' target='_self'>Earlier ({len(sheet_earlier)})</a></p>",
        "<h3 id='sheet-new-today'>New today from Google Sheet</h3>",
    ]
    if not sheet_new:
        parts.append("<p>No new active rows from your Google Sheet today.</p>")
    for i, j in enumerate(sheet_new, 1):
        parts.append(_sheet_job_html(i, j, _employer_label(employers, j), jobs=jobs))

    parts.append("<h3 id='sheet-earlier'>Earlier from Google Sheet (still unactioned)</h3>")
    if not sheet_earlier:
        parts.append("<p>None.</p>")
    else:
        parts.append(f"<p class='muted'>{_e(CARRY_NOTE)}</p>")
        for i, j in enumerate(sheet_earlier, len(sheet_new) + 1):
            parts.append(_sheet_job_html(i, j, _employer_label(employers, j), jobs=jobs, shown_before=True))
    parts.append("</section>")
    return "".join(parts)


def render_html(jobs: dict[str, Job], result, source_rows: list[dict], employers=None, rotation=None,
                notes=None, applied=None, ticks_key: str = "") -> str:
    new, earlier, uncertain = split_sections(jobs)
    referral = referral_section(jobs)
    sheet_new, sheet_earlier = sheet_lead_sections(jobs)
    sheet_total = len(sheet_new) + len(sheet_earlier)
    parts = [
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        # Every link (apply pages, resumes, drafts) opens in a new tab, so the report stays open.
        "<base target='_blank'>",
        f"<title>Job report {ist_date()}</title><style>{CSS}</style></head><body>",
        f"<h1>Job report, {ist_date()}</h1>",
        TAB_CSS, _tab_nav(sheet_total), "<section class='tab' id='tab-jobs'>",
        f"<p class='muted'>Run finished {_e(ist_stamp())}. Nothing has been sent or submitted.</p>",
        f"<p><b>{len(new)}</b> new verified-open matches &middot; <b>{sheet_total}</b> in Sheet Leads "
        f"&middot; {len(referral)} waiting for referral "
        f"&middot; {len(earlier)} still open from earlier &middot; {len(uncertain)} unverified</p>",
        _marks_bar(new + referral + earlier + uncertain),
        "<p class='muted'><b>Jump to:</b> "
        f"<a class='count-link' href='#new-today' target='_self'>New today ({len(new)})</a> &middot; "
        f"<a class='count-link' href='#waiting-for-referral' target='_self'>Waiting for referral ({len(referral)})</a> &middot; "
        f"<a class='count-link' href='#still-open-from-earlier' target='_self'>Still open from earlier ({len(earlier)})</a> &middot; "
        f"<a class='count-link' href='#uncertain' target='_self'>Uncertain ({len(uncertain)})</a></p>",
        "<h2 id='new-today'>New today: verified open</h2>",
    ]
    if not new:
        parts.append("<p>No new verified-open matches this run.</p>")
    for i, j in enumerate(new, 1):
        parts.append(_job_html(i, j, _employer_label(employers, j)))

    parts.append("<h2 id='waiting-for-referral'>Waiting for referral</h2>")
    if not referral:
        parts.append("<p>None. Tick Referral on a job and it moves here from the next run.</p>")
    else:
        parts.append(f"<p class='muted'>All {len(referral)} shown, still open first. {_e(REFERRAL_NOTE)}</p>")
        for i, j in enumerate(referral, len(new) + 1):
            parts.append(_job_html(i, j, _employer_label(employers, j), shown_before=True, referral=True))

    parts.append("<h2 id='still-open-from-earlier'>Still open from earlier</h2>")
    if not earlier:
        parts.append("<p>None.</p>")
    else:
        parts.append(f"<p class='muted'>All {len(earlier)} shown, best score first. {_e(CARRY_NOTE)}</p>")
        for i, j in enumerate(earlier, len(new) + len(referral) + 1):
            parts.append(_job_html(i, j, _employer_label(employers, j), shown_before=True))

    parts.append("<h2 id='uncertain'>Uncertain: listed, not confirmed by the employer</h2>")
    parts.append("<p class='muted'>Listings whose vacancy could not be confirmed automatically with the employer (LinkedIn/Naukri/Jooble links, bot-protected sites). Vacancy confirmation is shown separately from the India/location eligibility. Confirm on the employer site first.</p>")
    if not uncertain:
        parts.append("<p>None.</p>")
    else:
        parts.append(f"<p class='muted'>All {len(uncertain)} shown, best score first.</p>")
        parts.append("<div class='wrap'><table><tr><th>your status</th><th>id</th><th>score</th><th>company</th><th>employer rank</th><th>role</th><th>location</th>"
                     "<th>experience</th><th>pay</th><th>eligibility</th><th>listed on</th><th>why not confirmed</th><th>links</th></tr>")
        for j in uncertain:
            src = (j.source or "unknown").lower()
            parts.append(
                f"<tr data-id='{_e(j.job_id)}' data-mark='{choice_of(j)}' data-source='{_e(src)}'><td>{_mark_html(j)}</td>"
                f"<td><code>{_e(j.job_id[:8])}</code></td><td>{j.score}</td><td>{_e(j.company)}</td><td>{_e(_rank(employers, j))}</td><td>{_e(j.role)}</td><td>{_e(j.location)}</td>"
                f"<td>{_e(j.experience or 'not stated')}</td><td>{_e(j.pay)}</td>"
                f"<td>{_e(j.eligibility)}</td><td>{_e(j.original_source or j.source)}</td>"
                f"<td>{_e(_why_uncertain(j))}</td><td>{_links_html(j, 'open')}</td></tr>"
            )
        parts.append("</table></div>")

    rot = _rotation_lines(employers, rotation)
    if rot:
        parts.append("<h2>Priority employers</h2>" + "".join(f"<p class='muted'>{_e(r)}</p>" for r in rot))

    parts.append("<h2>Run statistics</h2><div class='wrap'><table>")
    for row in _stats_md(result)[2:]:
        cells = [c.strip() for c in row.strip("|").split("|")]
        parts.append(f"<tr><td>{_e(cells[0])}</td><td>{_e(cells[1])}</td></tr>")
    parts.append("</table></div><h2>Sources</h2><div class='wrap'><table><tr><th>source</th><th>listings</th><th>relevant</th><th>verified open</th><th>status</th></tr>")
    for r in source_rows:
        parts.append(
            f"<tr><td>{_e(r['source'])}</td><td>{r['collected']}</td><td>{r['relevant']}</td><td>{r['open']}</td><td>{_e(r['status'])}</td></tr>"
        )
    parts.append("</table></div>")
    health = _health_lines(notes)
    if health:
        parts.append("<h2>How the run went</h2><ul>" + "".join(f"<li>{_e(h)}</li>" for h in health) + "</ul>")
    att = _attention_rows(notes)
    if att:
        parts.append(f"<h2>Company boards and pages needing attention</h2><p class='muted'>{len(att)} in total; full list "
                     f"with <code>.\\jobhunt.bat health</code>. A board that keeps failing has usually moved: put its new "
                     f"careers link in data/employers/my_careers_links.xlsx.</p><div class='wrap'><table>"
                     f"<tr><th>source</th><th>company board or page</th><th>problem</th><th>last worked</th></tr>")
        for r in att[:ATTENTION_SHOWN]:
            parts.append(f"<tr><td>{_e(r['collector'])}</td><td>{_e(r['target'][:80])}</td><td>{_e(r['why'][:120])}</td>"
                         f"<td>{_e(r.get('last_ok') or 'never')}</td></tr>")
        parts.append("</table></div>")
    if result.errors:
        parts.append("<h2>Errors and warnings</h2><ul>")
        parts += [f"<li>{_e(e)}</li>" for e in result.errors[:ERRORS_SHOWN]]
        parts.append("</ul>")
        more = _errors_more(result.errors)
        if more:
            parts.append(f"<p class='muted'>{_e(more)}</p>")
    gen = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
    mark_js = MARK_JS % {"port": PORT, "key": json.dumps(ticks_key), "gen": json.dumps(gen),
                         "labels": json.dumps(CHOICES)}
    parts += ["</section>", sheet_leads_html(jobs, employers), applied_html(applied), TAB_JS, mark_js, "</body></html>"]
    return "\n".join(parts)


def _job_html(i: int, j: Job, employer: str = "", shown_before: bool = False, referral: bool = False) -> str:
    elig_class = "ok" if j.eligibility == "eligible" else "warn"
    src = (j.source or "").lower()
    primary = [
        ("Location", _e(j.location or "not stated")),
        ("Experience asked", _e(j.experience or "not stated")),
        ("Pay", _e(_pay_text(j))),
        ("Eligibility", f"<span class='{elig_class}'>{_e(j.eligibility)}</span> {_e(j.eligibility_notes)}"),
        ("Match score", f"{j.score}/100 ({j.decision}); role relevance {j.role_relevance}, skills alignment {j.skills_alignment}"),
    ]
    if referral:
        cls = "warn" if _gone(j) else ("ok" if j.verification == "open" else "muted")
        primary.insert(0, ("Job still open?", f"<span class='{cls}'>{_e(_referral_state(j))}</span>"))
    if shown_before:
        primary.append(("First shown in a report", _e(_first_shown(j))))
    primary_dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in primary)

    supporting = []
    if j.reason:
        supporting.append(("Why it matches", _e(j.reason)))
    missing = _missing(j)
    if missing and missing != "none found":
        supporting.append(("Missing or risks", _e(missing)))
    if employer:
        supporting.append((_employer_heading(employer), _e(employer)))
    if j.resume_variant:
        supporting.append(("Recommended resume", _e(f"{j.resume_variant} ({j.resume_file}). {j.resume_why}")))
    if validated_resume(j):
        uri = Path(j.tailored_resume).resolve().as_uri()
        supporting.append(("Tailored PDF", f"<a href='{_e(uri)}'>{_e(Path(j.tailored_resume).name)}</a> (one page, checks passed)"))
    elif j.tailored_resume:
        supporting.append(("Tailored PDF", "not ready yet (an old-format file is being replaced)"))
    supporting.append(("HR contact", _e(_contact(j))))
    if j.req_id:
        supporting.append(("Requisition id", _e(j.req_id)))
    supporting.append(("Verification", _e(f"{j.verification}: {j.verify_evidence}" + (f" (checked {j.verified_at})" if j.verified_at else " (not checked this run)"))))
    supporting.append(("Job id", f"<code>{_e(j.job_id[:8])}</code>"))
    supporting.append(("Posted", _e(_posted(j))))
    supporting_dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in supporting)

    draft = _draft_text(j)
    draft_html = f"<details class='disclosure'><summary>Email or cover-note draft</summary><pre>{_e(draft)}</pre></details>" if draft else ""
    support_html = (f"<details class='disclosure'><summary>Supporting evidence & IDs</summary>"
                    f"<dl>{supporting_dl}</dl></details>") if supporting_dl else ""
    return (
        f"<div class='card' data-id='{_e(j.job_id)}' data-mark='{choice_of(j)}' data-source='{_e(src)}'>"
        f"<h3>{i}. {_e(j.company)}: {_e(j.role)}</h3>{_mark_html(j)}"
        f"<a class='apply' href='{_e(j.job_url)}'>{'Open official employer posting' if _official_link(j) else 'Open listing link'}</a>"
        f"{_fallback_html(j)}"
        f"<dl>{primary_dl}</dl>{support_html}{draft_html}</div>"
    )


def write_report(jobs: dict[str, Job], result, source_rows: list[dict], out_dir: Path,
                 employers=None, rotation=None, notes=None, applied=None,
                 ticks_key: str = "") -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    day = ist_date()
    md = render_markdown(jobs, result, source_rows, employers, rotation, notes, applied)
    page = render_html(jobs, result, source_rows, employers, rotation, notes, applied, ticks_key)
    md_path = out_dir / f"REPORT-{day}.md"
    html_path = out_dir / f"REPORT-{day}.html"
    md_path.write_text(md, encoding="utf-8")
    html_path.write_text(page, encoding="utf-8")
    (out_dir / "REPORT-latest.md").write_text(md, encoding="utf-8")
    (out_dir / "REPORT-latest.html").write_text(page, encoding="utf-8")
    try:
        # If a review exists, keep its link at the end of the fresh report.
        from intelligence.review import link_review

        link_review(out_dir=out_dir)
    except Exception:  # noqa: BLE001 - a missing review must never break a report
        pass
    try:
        from updater.sync_jobs import inject_saved_into_reports

        inject_saved_into_reports(out_dir, jobs=jobs)
    except Exception:
        pass
    return md_path, html_path
