"""Vacancy verification.

A page that loads is not proof that a job is open. Careers sites keep dead
postings reachable for months, and aggregators keep showing them long after
that. So each listing is classified from evidence, and the evidence is saved
with it:

  open       the employer's own system or posting page confirms applications
             are open:
             * Workday detail answer has canApply=true and posted=true
             * Greenhouse / Lever / SmartRecruiters / Ashby / Workable /
               BambooHR posting APIs confirm the posting is active
             * Oracle Recruiting requisition details endpoint returns the
               active requisition
             * the employer's own careers page or system (SuccessFactors,
               Phenom, Zoho, Keka, iCIMS, Amazon, etc.) lists it today or
               returns a live JobPosting / apply page for the posting URL
  closed     the employer's system or posting page says it is gone or closed:
             * HTTP 404 or 410, or redirect to an error / generic search page
             * Workday canApply=false or S22 withdrawn
             * Oracle requisition details returns empty items or passed end date
             * explicit closed-posting wording on the employer or sheet target
               page (e.g. "no longer accepting applications", "position closed")
             * missing from today's complete Greenhouse, Lever or Ashby board
  expired    the posting date is older than MAX_POSTING_AGE_DAYS (for non-ATS
             listings), or the page explicitly states it was posted years ago
  uncertain  listed by a source or host the agent cannot verify automatically
             (LinkedIn, Naukri, Jooble's Cloudflare-gated pages, JS-only SPAs,
             or sites returning anti-bot challenges / rate limits)

Nothing is inferred beyond that. A failed check (timeout, 5xx, rate limit,
anti-bot challenge) leaves the previous status in place and records why, rather
than guessing, with one exception: an earlier "open" becomes "uncertain" when
the job is also missing from today's listings, because nothing current supports
it.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from html import unescape
from urllib.parse import parse_qs, urlparse

import httpx

from collectors.base import is_challenge_response, is_no_fetch, redact, request, strip_html
from collectors.careers import _jsonld_postings, allowed
from collectors.other_systems import HTML_H, JSON_H, _FOOTER, extract_html_job_text, oracle_detail_info, oracle_url_parts
from collectors.workday import WorkdayCollector, detail_api
from core.clock import age_days, ist_stamp, now_utc, parse_when, utc_iso
from core.dedupe import ATS_SOURCES
from core.models import Job

# Board listings that are complete (every open posting, nothing else), so a
# posting missing from a successful fetch is closed. Workday is not here: its
# list is a keyword search capped at a few pages.
COMPLETE_LISTING = {"greenhouse", "lever", "ashby"}

# Patterns typical of recruitment scams and misleading listings.
RED_FLAGS = [
    (re.compile(r"\b(registration|security|training|processing)\s+(fee|deposit|charges?)\b", re.I),
     "asks for a fee or deposit, a common recruitment scam"),
    (re.compile(r"\b(pay|payment)\b[^.]{0,40}\b(to apply|for (the )?(interview|joining|training))\b", re.I),
     "asks for payment to apply or join"),
    (re.compile(r"\b(whats ?app|telegram)\b[^.]{0,40}\b(only|to apply|for (the )?interview)\b", re.I),
     "asks you to apply over WhatsApp or Telegram"),
    (re.compile(r"\bearn\s+(?:rs\.?|₹|inr)?\s?\d[\d,]*\s*(per|a)\s*(day|week)\b", re.I),
     "advertises daily or weekly earnings, typical of non-jobs"),
    (re.compile(r"\b(data entry|form filling|copy paste)\b[^.]{0,30}\b(work from home|wfh|part time)\b", re.I),
     "data-entry work-from-home pattern often used by scams"),
]
_FREEMAIL = re.compile(r"[\w.+-]+@(gmail|yahoo|outlook|hotmail|rediffmail)\.com", re.I)

_CLOSED_PAGE_PHRASES = [
    re.compile(p, re.I) for p in (
        r"you can't view this job because it's not available",
        r"this position is no longer taking new applicants",
        r"sorry,?\s+this position is no longer available",
        r"this job is no longer available",
        r"this position has closed",
        r"this position has been filled",
        r"the job you are trying to apply for is not found",
        r"posting is no longer available",
        r"no longer accepting (?:new )?applications",
        r"job posting has expired",
        r"sorry,?\s+the job you(?:'re| are) looking for",
        r"we're sorry,?\s+this job is no longer open",
        r"job you(?:'re| are) looking for (?:could not be found|doesn't exist|is no longer)",
        r"this job has expired",
        r"job not found",
        r"position is closed",
        r"requisition is closed",
    )
]
_APPLY_CTA = re.compile(r"\b(apply\s+now|apply\s+for\s+this\s+(?:job|position|role)|apply\s+online|submit\s+application|apply\s+here)\b", re.I)
_STALE_POSTED_YEARS = re.compile(r"\bposted\s+(\d+)\s+years?\s+ago\b", re.I)
_STOP_WORDS = {"and", "the", "for", "with", "analyst", "associate", "consultant", "junior", "entry", "level", "india", "remote", "hybrid"}


def red_flags(job: Job) -> list[str]:
    text = f"{job.role} {job.description}"
    out = [why for pattern, why in RED_FLAGS if pattern.search(text)]
    if _FREEMAIL.search(job.description or "") and job.source not in ATS_SOURCES:
        out.append("recruiter uses a personal email domain, confirm the employer independently")
    if job.salary_max and job.salary_max > 5_000_000 and "intern" not in job.role.lower():
        out.append("salary looks implausibly high for an entry-level role")
    return out


@dataclass
class VerifyStats:
    checked: int = 0
    network_calls: int = 0
    open: int = 0
    closed: int = 0
    expired: int = 0
    uncertain: int = 0
    errors: list[str] = field(default_factory=list)


def listed_today(job: Job, seen_today: dict[str, set[str]]) -> bool:
    """True when any source returned this posting in this run."""
    return any(job.job_id in ids for ids in (seen_today or {}).values())


def _set(job: Job, status: str, evidence: str, stamp: bool = True) -> None:
    job.verification = status
    job.verify_evidence = evidence[:300]
    if stamp:
        job.verified_at = ist_stamp()
    if status in ("closed", "expired") and not job.closed_at:
        job.closed_at = utc_iso()
    if status == "open":
        job.closed_at = ""


def check_age(job: Job, max_age: int) -> bool:
    """Mark an aggregator or forum listing expired when it is older than
    max_age days.

    Employer ATS listings are never expired by age: if the employer's own
    board still lists it, it is open, and the age only lowers its score and
    is shown in the report. That avoids calling a confirmed-open job expired.
    """
    if job.source in ATS_SOURCES or ats_from_url(job.job_url):
        return False
    days = age_days(job.posted_at)
    if days is None or days <= max_age:
        return False
    _set(job, "expired", f"posted {days} days ago, older than the {max_age}-day limit")
    return True


def ats_from_url(url: str) -> str:
    """Which employer system a posting link belongs to, when the verifier can
    query it, else "". Lets a row from a GitHub sheet or careers page be
    verified the same way as an ATS listing."""
    u = (url or "").lower()
    if "myworkdayjobs.com" in u and detail_api(url):
        return "workday"
    if re.search(r"greenhouse\.io/[^/]+/jobs/\d+", u) or re.search(r"[?&]gh_jid=\d+", u):
        return "greenhouse"
    if re.search(r"jobs\.lever\.co/[^/]+/[0-9a-f-]{36}", u):
        return "lever"
    if re.search(r"jobs\.ashbyhq\.com/[^/]+/[0-9a-f-]{36}", u):
        return "ashby"
    if re.search(r"jobs\.smartrecruiters\.com/[^/]+/\d+", u):
        return "smartrecruiters"
    if oracle_url_parts(url):
        return "oracle"
    if re.search(r"apply\.workable\.com/[\w-]+/j/\w+", u):
        return "workable"
    if re.search(r"[\w-]+\.bamboohr\.com/careers/\d+", u):
        return "bamboohr"
    if re.search(r"[\w-]+\.keka\.com/careers/jobdetails/\d+", u):
        return "keka"
    if re.search(r"[\w-]+\.freshteam\.com/jobs/\d+", u):
        return "freshteam"
    if re.search(r"[\w-]+\.breezy\.hr/p/[\w-]+", u):
        return "breezy"
    if re.search(r"[\w-]+\.zohorecruit\.[\w.]+/jobs/[^/]+/\d+", u):
        return "zoho"
    if re.search(r"[\w-]+\.icims\.com/jobs/\d+", u):
        return "icims"
    if re.search(r"jobs\.jobvite\.com/[^/]+/job/\w+", u):
        return "jobvite"
    if re.search(r"(?:^|//)(?:www\.)?amazon\.jobs/[^?#]*/jobs/\d+", u):
        return "amazon"
    return ""


def _ashby_check(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    m = re.search(r"jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})", job.job_url or "", re.I)
    if not m:
        return "", "Ashby link not understood", 0
    slug, pid = m.group(1), m.group(2).lower()
    try:
        resp = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=20.0)
    except Exception as exc:  # noqa: BLE001
        return "", f"ashby check failed ({type(exc).__name__})", 1
    if resp.status_code != 200:
        return "", f"ashby check inconclusive (HTTP {resp.status_code})", 1
    ids = {str(j.get("id", "")).lower() for j in (resp.json() or {}).get("jobs") or [] if j.get("isListed", True)}
    if pid in ids:
        return "open", "listed today on the employer's Ashby job board API, which only lists open postings", 1
    return "closed", "not on the employer's Ashby job board today", 1
def _greenhouse_api(job: Job) -> str | None:
    # https://job-boards.greenhouse.io/{slug}/jobs/{id}  or  boards.greenhouse.io/{slug}/jobs/{id}
    m = re.search(r"greenhouse\.io/([^/]+)/jobs/(\d+)", job.job_url or "")
    if m:
        return f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}"
    return None


def _gh_candidate_slugs(job: Job) -> list[str]:
    host = (urlparse(job.job_url or "").netloc or "").lower()
    for pref in ("www.", "jobs.", "careers.", "boards.", "job-boards."):
        if host.startswith(pref):
            host = host[len(pref):]
    host_root = host.split(".")[0] if host else ""
    comp_alnum = re.sub(r"[^a-z0-9]+", "", (job.company or "").lower())
    comp_dash = re.sub(r"[^a-z0-9]+", "-", (job.company or "").lower()).strip("-")
    out: list[str] = []
    for s in (host_root, comp_alnum, comp_dash):
        if s and s not in out:
            out.append(s)
    return out[:3]


def _apply_greenhouse_detail(job: Job, data: dict) -> None:
    if not isinstance(data, dict):
        return
    loc = ((data.get("location") or {}) or {}).get("name") or ""
    if loc and not job.location:
        job.location = loc
    content = strip_html(unescape(data.get("content") or ""))
    if content and len(content) > len(job.description or ""):
        job.description = content[:6000]
    posted = data.get("first_published") or data.get("updated_at") or ""
    if posted and parse_when(posted):
        job.posted_at = posted
        job.posted_verified = True


def _greenhouse_custom_verify(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    qs = parse_qs(urlparse(job.job_url or "").query)
    gh_jid = (qs.get("gh_jid") or [""])[0]
    if not gh_jid or not gh_jid.isdigit():
        if job.source == "gemini_sheet":
            host = (urlparse(job.job_url or "").netloc or "").lower()
            return "uncertain", f"from Google Sheet ({host or 'sheet'}); link not scraped — using sheet data", 0
        return _verify_career_html(job, client, is_employer=True)
    host = (urlparse(job.job_url or "").netloc or "").lower()
    calls = 0
    for slug in _gh_candidate_slugs(job):
        try:
            resp = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{gh_jid}", timeout=20.0)
            calls += 1
        except Exception:  # noqa: BLE001
            continue
        if resp.status_code == 200:
            data = resp.json() or {}
            abs_host = (urlparse(data.get("absolute_url") or "").netloc or "").lower()
            comp_match = (job.company or "").lower() in (data.get("company_name") or "").lower()
            if (abs_host and abs_host == host) or comp_match or str(data.get("id") or "") == gh_jid:
                _apply_greenhouse_detail(job, data)
                return "open", f"greenhouse job API lists this posting as live ({slug})", calls
        elif resp.status_code in (404, 410):
            # Confirm the guessed slug really belongs to this company before trusting 404.
            try:
                board_resp = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}", timeout=15.0)
                calls += 1
                if board_resp.status_code == 200:
                    return "closed", f"greenhouse job API answered HTTP {resp.status_code} ({slug})", calls
            except Exception:  # noqa: BLE001
                pass
    st, ev, html_calls = _verify_career_html(job, client, is_employer=True)
    return st, ev, calls + html_calls


def _lever_api(job: Job) -> str | None:
    m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", job.job_url or "")
    if m:
        return f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}"
    return None


def _apply_workday_detail(job: Job, info: dict) -> None:
    """Copy the verifiable fields from Workday's detail answer onto the job."""
    start = info.get("startDate") or ""
    if parse_when(start):
        job.posted_at = start
        job.posted_verified = True
    if info.get("jobReqId"):
        job.req_id = str(info["jobReqId"])
    locs = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
    country = ((info.get("country") or {}) or {}).get("descriptor") or ""
    loc = ", ".join(x for x in locs if x)
    if country and country.lower() not in loc.lower():
        loc = f"{loc} ({country})" if loc else country
    if loc:
        job.location = loc
    desc = strip_html(info.get("jobDescription") or "")
    if desc:
        job.description = desc[:6000]


def _apply_oracle_detail(job: Job, info: dict) -> None:
    """Copy verifiable fields from Oracle Recruiting Cloud's detail answer."""
    start = info.get("ExternalPostedStartDate") or ""
    if parse_when(start):
        job.posted_at = start[:10]
        job.posted_verified = True
    req = info.get("RequisitionNumber") or info.get("Id")
    if req:
        job.req_id = str(req)
    locs = [info.get("PrimaryLocation") or ""] + [
        s.get("Name") or "" for s in (info.get("secondaryLocations") or []) if isinstance(s, dict)
    ]
    country = info.get("PrimaryLocationCountry") or ""
    loc = "; ".join(x for x in locs if x)
    if country == "IN" and "india" not in loc.lower():
        loc = f"{loc}, India" if loc else "India"
    if loc:
        job.location = loc
    desc = strip_html(" ".join(str(info.get(k) or "") for k in (
        "ExternalDescriptionStr", "ExternalQualificationsStr", "ExternalResponsibilitiesStr")))
    if desc and len(desc) > len(job.description or ""):
        job.description = desc[:6000]


def _oracle_verify(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    try:
        info = oracle_detail_info(client, job.job_url)
    except httpx.HTTPStatusError as exc:
        code = exc.response.status_code
        if code in (404, 410):
            return "closed", f"Oracle Recruiting answered HTTP {code}", 1
        if is_challenge_response(exc.response):
            return "", f"Oracle Recruiting rate-limited/challenged (HTTP {code})", 1
        return "", f"Oracle Recruiting check failed (HTTP {code})", 1
    except Exception as exc:  # noqa: BLE001
        return "", redact(f"Oracle Recruiting check failed ({type(exc).__name__})"), 1
    if info is None:
        return "", "Oracle Recruiting URL not understood", 0
    if not info:
        return "closed", "Oracle Recruiting no longer lists this requisition", 1
    end = info.get("ExternalPostedEndDate") or ""
    end_dt = parse_when(end)
    if end_dt and end_dt.date() < now_utc().date():
        return "closed", f"Oracle Recruiting posting ended {end[:10]}", 1
    _apply_oracle_detail(job, info)
    return "open", f"Oracle Recruiting lists this requisition as active ({job.req_id or 'live'})", 1


def _workable_verify(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    m = re.match(r"https?://apply\.workable\.com/([\w-]+)/j/(\w+)", job.job_url or "", re.I)
    if not m:
        return "", "Workable link not understood", 0
    try:
        resp = client.get(f"https://apply.workable.com/api/v2/accounts/{m.group(1)}/jobs/{m.group(2)}",
                          headers=JSON_H, timeout=20.0)
    except Exception as exc:  # noqa: BLE001
        return "", f"Workable check failed ({type(exc).__name__})", 1
    if resp.status_code in (404, 410):
        return "closed", f"Workable API answered HTTP {resp.status_code}", 1
    if resp.status_code == 200:
        d = resp.json() or {}
        text = strip_html(" ".join(str(d.get(k) or "") for k in ("description", "requirements", "benefits")))
        if text and len(text) > len(job.description or ""):
            job.description = text[:6000]
        loc_d = d.get("location") or {}
        loc = ", ".join(str(x) for x in (loc_d.get("city"), loc_d.get("region"), loc_d.get("country")) if x)
        if loc and not job.location:
            job.location = loc
        return "open", "Workable posting API lists this posting as live", 1
    return "", f"Workable check inconclusive (HTTP {resp.status_code})", 1


def _bamboohr_verify(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    m = re.match(r"https?://([\w-]+)\.bamboohr\.com/careers/(\d+)", job.job_url or "", re.I)
    if not m:
        return "", "BambooHR link not understood", 0
    try:
        resp = client.get(f"https://{m.group(1)}.bamboohr.com/careers/{m.group(2)}/detail",
                          headers=JSON_H, timeout=20.0)
    except Exception as exc:  # noqa: BLE001
        return "", f"BambooHR check failed ({type(exc).__name__})", 1
    if resp.status_code in (404, 410):
        return "closed", f"BambooHR API answered HTTP {resp.status_code}", 1
    if resp.status_code == 200:
        opening = ((resp.json() or {}).get("result") or {}).get("jobOpening") or {}
        if not opening:
            return "closed", "BambooHR no longer lists this job opening", 1
        desc = strip_html(str(opening.get("description") or ""))
        if desc and len(desc) > len(job.description or ""):
            job.description = desc[:6000]
        return "open", "BambooHR posting API lists this posting as live", 1
    return "", f"BambooHR check inconclusive (HTTP {resp.status_code})", 1


def _unstop_verify(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    m = re.search(r"-(\d{5,})(?:[/?#]|$)", job.job_url or "")
    if not m:
        return _verify_career_html(job, client, is_employer=False)
    try:
        resp = client.get(f"https://unstop.com/api/public/competition/{m.group(1)}", headers=JSON_H, timeout=20.0)
    except Exception as exc:  # noqa: BLE001
        return "", f"Unstop check failed ({type(exc).__name__})", 1
    if resp.status_code in (404, 410):
        return "closed", f"Unstop API answered HTTP {resp.status_code}", 1
    if resp.status_code != 200:
        return "", f"Unstop check inconclusive (HTTP {resp.status_code})", 1
    comp = ((resp.json() or {}).get("data") or {}).get("competition") or {}
    if not comp:
        return "closed", "Unstop returned no active listing", 1
    details = strip_html(str(comp.get("details") or ""))
    if details and len(details) > len(job.description or ""):
        job.description = details[:6000]
    locs = comp.get("locations") or []
    if locs and isinstance(locs, list) and not job.location:
        loc_parts = [
            ", ".join(str(x) for x in (l.get("city"), l.get("state"), l.get("country")) if x)
            for l in locs if isinstance(l, dict)
        ]
        loc = "; ".join(p for p in loc_parts if p)
        if loc:
            job.location = loc
    end_raw = str(comp.get("end_date") or "")
    end_dt = parse_when(end_raw)
    status_str = str(comp.get("status") or "").upper()
    regn_open = comp.get("regn_open")
    if status_str in ("CLOSED", "EXPIRED", "ARCHIVED") or regn_open == 0 or (end_dt and end_dt < now_utc()):
        return "closed", f"Unstop reports registration closed (ended {end_raw[:10] or status_str})", 1
    if status_str == "LIVE" and regn_open:
        return "open", f"Unstop lists this role as LIVE until {end_raw[:10] or 'open'}", 1
    return "uncertain", f"Unstop status '{status_str or 'unknown'}'; open the link to check", 1


def _closed_phrase(text: str) -> str:
    for rx in _CLOSED_PAGE_PHRASES:
        m = rx.search(text or "")
        if m:
            return m.group(0)
    return ""
def _norm_ld_url(url: str) -> str:
    """Normalise a posting URL for comparison: drop fragment, keep query params
    (they identify the requisition), lowercase."""
    if not url:
        return ""
    try:
        from urllib.parse import urlsplit, urlunsplit
    except Exception:  # noqa: BLE001
        return url.strip().lower()
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, "")).lower().rstrip("/")


def _ld_matches_target(ld: dict, job: Job) -> bool:
    """True when a schema.org JobPosting describes the target vacancy.

    Matches on the canonical posting URL (keeping identifying query parameters)
    or on an identical title. A posting for a different vacancy on the same
    page must not match.
    """
    ld_url = _norm_ld_url(ld.get("url") or "")
    job_url = _norm_ld_url(job.job_url or "")
    if ld_url and job_url and ld_url == job_url:
        return True
    ld_title = re.sub(r"\s+", " ", (ld.get("title") or "").strip().lower())
    job_role = re.sub(r"\s+", " ", (job.role or "").strip().lower())
    if ld_title and job_role and ld_title == job_role:
        return True
    return False


def _trim_footer(text: str) -> str:
    clean = " ".join(unescape(text or "").split())
    cut = _FOOTER.search(clean, 300)
    return clean[:cut.start()].rstrip() if cut else clean


def _enrich_from_html(job: Job, html: str, final_url: str, stripped_text: str) -> tuple[bool, str]:
    """Populate description, location, posted_at from HTML/JSON-LD when richer.

    Returns (target_posting_found, past_valid_through_date_or_empty).

    Only the JobPosting that matches the target vacancy (URL or title) may
    supply the description, location, date or validThrough. Another vacancy on
    the same page - longer, older or expired - must neither open nor close the
    target.
    """
    lds = _jsonld_postings(html, final_url)
    match = None
    for ld in lds:
        if _ld_matches_target(ld, job):
            match = ld
            break

    past_vt = ""
    if match:
        ld_desc = _trim_footer(match.get("description") or "")
        if ld_desc and len(ld_desc) > len(job.description or ""):
            job.description = ld_desc[:6000]
        if match.get("location") and not job.location:
            job.location = match["location"]
        if match.get("posted") and not job.posted_at and parse_when(match["posted"]):
            job.posted_at = match["posted"][:10]
        vt = match.get("valid_through") or ""
        vt_dt = parse_when(vt)
        if vt_dt and vt_dt < now_utc():
            past_vt = vt[:10]
    else:
        # No JSON-LD posting matches this vacancy. Do not let an unrelated (or
        # longer / expired) posting on the page speak for the target.
        extracted = _trim_footer(extract_html_job_text(html, final_url))
        if extracted and len(extracted) > len(job.description or ""):
            job.description = extracted[:6000]
        if not job.location:
            m_loc = re.search(r"\b(?:City|Location)\s*:\s*([A-Za-z][A-Za-z ,/.-]{2,60}?)(?=\s+(?:State|Country|Posting|Job|Department|Apply)\b|$)", stripped_text)
            if m_loc:
                job.location = m_loc.group(1).strip(" ,.-")
    return bool(match), past_vt


def _redirected_to_generic_page(orig_url: str, final_url: str) -> str:
    orig_p, final_p = urlparse(orig_url), urlparse(final_url)
    orig_segs = [s for s in orig_p.path.split("/") if s]
    final_path = (final_p.path or "/").rstrip("/").lower()
    if "/errorpage" in final_path or "errortype=" in (final_p.query or "").lower():
        return final_p.path or "/errorpage"
    if len(orig_segs) >= 2 and any(ch.isdigit() for ch in orig_p.path):
        if final_path in ("", "/careers", "/jobs", "/search", "/search-jobs", "/en/search-jobs"):
            return final_p.path or "/"
    return ""


def _jobright_verify(job: Job, client: httpx.Client) -> tuple[str, str, int]:
    try:
        resp = client.get(job.job_url, headers=HTML_H, timeout=20.0, follow_redirects=True)
    except Exception as exc:  # noqa: BLE001
        return "", f"Jobright check failed ({type(exc).__name__})", 1
    if resp.status_code in (404, 410):
        return "closed", f"Jobright answered HTTP {resp.status_code}", 1
    final_low = str(resp.url).lower()
    if "/security/challenge" in final_low or "/_jr/" in final_low or is_challenge_response(resp):
        return "", "Jobright check blocked by rate-limit/challenge", 1
    if resp.status_code != 200:
        return "", f"Jobright check inconclusive (HTTP {resp.status_code})", 1
    html = resp.text
    _, past_vt = _enrich_from_html(job, html, str(resp.url), "")
    if past_vt:
        return "closed", f"Jobright JobPosting validThrough {past_vt} has passed", 1
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if m:
        try:
            nd = json.loads(m.group(1))
            jr = (((nd.get("props") or {}).get("pageProps") or {}).get("dataSource") or {}).get("jobResult") or {}
        except ValueError:
            jr = {}
        if isinstance(jr, dict) and jr:
            if jr.get("isDeleted"):
                return "closed", "Jobright reports this posting is deleted or closed", 1
            parts = [
                str(jr.get("jobSummary") or ""),
                " ".join(str(x) for x in (jr.get("coreResponsibilities") or []) if x),
                " ".join(str(x) for x in (jr.get("qualifications") or []) if x),
                " ".join(str(x) for x in (jr.get("detailQualifications") or []) if x),
            ]
            country = str(jr.get("countryCode") or "").upper()
            loc_str = str(jr.get("jobLocation") or "")
            if (jr.get("isWorkAuthRequired") or jr.get("isCitizenOnly") or jr.get("isClearanceRequired")) and country != "IN" and "india" not in loc_str.lower():
                parts.append(f"Work authorization or citizenship in {loc_str or country or 'the posting country'} is required.")
            rich = _trim_footer(strip_html(" ".join(p for p in parts if p)))
            if rich and len(rich) > len(job.description or ""):
                job.description = rich[:6000]
            if loc_str and not job.location:
                job.location = loc_str
            ext = jr.get("applyLink") or jr.get("originalUrl") or jr.get("companyApplyUrl") or ""
            if isinstance(ext, str) and ext.startswith("http") and "jobright.ai" not in ext.lower() and not is_no_fetch(ext):
                if ats_from_url(ext):
                    job.job_url = ext
                    st, ev, calls2 = verify_one(job, client)
                    return st, ev, 1 + calls2
    stripped = strip_html(html)
    phrase = _closed_phrase(stripped)
    if phrase:
        return "closed", f"Jobright reports: '{phrase}'", 1
    return "uncertain", "active on Jobright, employer ATS link not directly exposed; open the link to confirm", 1


def _verify_career_html(job: Job, client: httpx.Client, *, is_employer: bool) -> tuple[str, str, int]:
    url = job.job_url or ""
    host = (urlparse(url).netloc or "").lower()
    if not url.startswith("http") or is_no_fetch(url):
        never = " (LinkedIn and Naukri pages are never opened by this agent)" if is_no_fetch(url) else ""
        return "uncertain", f"link goes to {host or 'an unsupported URL'}, which the agent cannot confirm{never}", 0
    if not allowed(client, url):
        return "uncertain", f"robots.txt asks not to read {host}; open the link to check", 0
    try:
        resp = client.get(url, headers=HTML_H, timeout=20.0, follow_redirects=True)
    except Exception as exc:  # noqa: BLE001
        if job.source == "other_systems" and not job.verification:
            return "uncertain", f"{host} check failed ({type(exc).__name__}); open the link to check", 1
        return "", redact(f"{host or 'page'} check failed ({type(exc).__name__})"), 1

    final_url = str(resp.url)
    final_host = (urlparse(final_url).netloc or host).lower()
    label = "employer page" if is_employer else host
    if resp.status_code in (404, 410):
        return "closed", f"{label} answered HTTP {resp.status_code}", 1
    if is_challenge_response(resp) or "/security/challenge" in final_url.lower():
        return "", f"{final_host} uses an anti-bot/rate-limit check (HTTP {resp.status_code})", 1
    if resp.status_code != 200:
        if job.source == "other_systems" and not job.verification:
            return "uncertain", f"{host} check inconclusive (HTTP {resp.status_code}); open the link to check", 1
        return "", f"{label} check inconclusive (HTTP {resp.status_code})", 1

    # If redirected onto an ATS system we can query directly, do so.
    final_ats = ats_from_url(final_url)
    if final_ats and final_ats != ats_from_url(url):
        job.job_url = final_url
        st, ev, c2 = verify_one(job, client)
        return st, ev, 1 + c2

    generic = _redirected_to_generic_page(url, final_url)
    html = resp.text
    matched, past_vt = _enrich_from_html(job, html, final_url, "")
    if past_vt:
        return "closed", f"{label} JobPosting validThrough {past_vt} has passed", 1
    if generic and not matched:
        return "closed", f"{label} redirected to {generic} (posting gone)", 1

    stripped = strip_html(html)
    _enrich_from_html(job, html, final_url, stripped)
    phrase = _closed_phrase(stripped)
    if phrase:
        return "closed", f"{label} states: '{phrase}'", 1

    stale_y = _STALE_POSTED_YEARS.search(stripped)
    if stale_y and int(stale_y.group(1)) >= 1:
        return "expired", f"{label} says posted {stale_y.group(1)} year(s) ago", 1

    # A JobPosting that matches THIS vacancy on the employer's own page is
    # direct evidence the employer still lists it. An unrelated posting, a
    # generic search page, an Apply button or a bare HTTP 200 is not enough.
    if matched and is_employer:
        return "open", f"employer page publishes a live JobPosting for this vacancy ({final_host})", 1
    if matched:
        comp_toks = {t for t in re.findall(r"[a-z0-9]+", (job.company or "").lower()) if len(t) >= 3}
        if any(t in final_host for t in comp_toks):
            return "open", f"employer page publishes a live JobPosting for this vacancy ({final_host})", 1

    if is_employer:
        return "uncertain", f"employer page ({final_host}) loaded without clear open/closed signals; open the link to check", 1
    return "uncertain", f"active on {final_host}, employer page not directly confirmed; open the link to check", 1
WORKDAY_WITHDRAWN = "S22 permission denied"


def _workday_error(resp: httpx.Response) -> str:
    try:
        return str((resp.json() or {}).get("errorCode") or "")
    except Exception:  # noqa: BLE001
        return ""


# Careers-page links titled like "Data Analyst Jobs for Freshers" or "Urgent
# Hiring ... Jobs in Delhi" or "Business Analyst ( 42 )" are pages listing many jobs.
LISTING_PAGE = re.compile(r"(?i)\b(jobs|vacancies|openings)\b|\burgent(ly)? hiring\b|\(\s*\d+\s*\)\s*$")


def verify_one(job: Job, client: httpx.Client | None, seen_today: set[str] | None = None) -> tuple[str, str, int]:
    """Check one listing against the employer's system or posting page.

    Returns (status, evidence, network_calls). status is "" when the check
    could not be completed, in which case the caller keeps the old status.
    seen_today holds the job ids this job's own source returned this run
    (used for other_systems and careers_pages).
    """
    if is_no_fetch(job.job_url):
        host = urlparse(job.job_url or "").netloc
        if job.source == "github_sheets":
            return "uncertain", f"listed in {job.original_source}; link goes to {host}, which the agent cannot confirm (LinkedIn and Naukri pages are never opened by this agent)", 0
        return "uncertain", f"link goes to {host}, which this agent never opens", 0

    src = job.source if job.source in ATS_SOURCES else (ats_from_url(job.job_url) or job.source)

    if src == "workday" and detail_api(job.job_url):
        if client is None:
            return "", "Workday client unavailable", 0
        try:
            info = WorkdayCollector.detail(client, job.job_url) or {}
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code in (404, 410):
                return "closed", f"Workday answered HTTP {code} for this posting", 1
            if code == 403 and _workday_error(exc.response) == "S22":
                # Seen 2026-10-24: Workday answers 403 "permission denied" (S22)
                # for postings it has taken down, while the same employer's live
                # postings answer normally. verify_all closes these when the
                # job is also missing from today's listings.
                return "", f"Workday check failed (HTTP 403, {WORKDAY_WITHDRAWN})", 1
            if is_challenge_response(exc.response):
                return "", f"Workday check blocked by rate-limit/challenge (HTTP {code})", 1
            return "", f"Workday check failed (HTTP {code})", 1
        except Exception as exc:  # noqa: BLE001
            return "", redact(f"Workday check failed ({type(exc).__name__})"), 1
        _apply_workday_detail(job, info)
        if info.get("canApply") and info.get("posted", True):
            when = (info.get("startDate") or "")[:10]
            return "open", f"Workday reports canApply=true, posted {when or 'date not given'}", 1
        return "closed", "Workday reports this posting is not accepting applications", 1

    if src == "greenhouse":
        api = _greenhouse_api(job)
        if api:
            try:
                resp = client.get(api, timeout=20.0)
            except Exception as exc:  # noqa: BLE001
                return "", f"greenhouse check failed ({type(exc).__name__})", 1
            if resp.status_code in (404, 410):
                return "closed", f"greenhouse job API answered HTTP {resp.status_code}", 1
            if resp.status_code == 200:
                try:
                    _apply_greenhouse_detail(job, resp.json() or {})
                except Exception:  # noqa: BLE001
                    pass
                return "open", "greenhouse job API lists this posting as live", 1
            return "", f"greenhouse check inconclusive (HTTP {resp.status_code})", 1
        if client is not None:
            return _greenhouse_custom_verify(job, client)

    if src == "lever":
        api = _lever_api(job)
        if api:
            try:
                resp = client.get(api, timeout=20.0)
            except Exception as exc:  # noqa: BLE001
                return "", f"lever check failed ({type(exc).__name__})", 1
            if resp.status_code in (404, 410):
                return "closed", f"lever job API answered HTTP {resp.status_code}", 1
            if resp.status_code == 200:
                return "open", "lever job API lists this posting as live", 1
            return "", f"lever check inconclusive (HTTP {resp.status_code})", 1

    if src == "ashby":
        if client is None:
            return "", "Ashby client unavailable", 0
        # Always check the employer's Ashby job board API. Never hand out a free
        # "listed today" verdict: jobhunt verify passes no collection evidence,
        # so an Ashby-sourced row must be confirmed against the board (or found
        # absent from a successful board check) like any other source.
        return _ashby_check(job, client)

    if src == "smartrecruiters":
        m = re.search(r"jobs\.smartrecruiters\.com/([^/]+)/(\d+)", job.job_url or "")
        if m:
            try:
                resp = client.get(f"https://api.smartrecruiters.com/v1/companies/{m.group(1)}/postings/{m.group(2)}",
                                  timeout=20.0)
            except Exception as exc:  # noqa: BLE001
                return "", f"SmartRecruiters check failed ({type(exc).__name__})", 1
            if resp.status_code in (404, 410):
                return "closed", f"SmartRecruiters posting API answered HTTP {resp.status_code}", 1
            if resp.status_code == 200:
                active = (resp.json() or {}).get("active", True)
                if active is False:
                    return "closed", "SmartRecruiters reports this posting is no longer active", 1
                return "open", "SmartRecruiters posting API lists this posting as live", 1
            return "", f"SmartRecruiters check inconclusive (HTTP {resp.status_code})", 1

    if job.source == "other_systems" and job.job_id in (seen_today or set()):
        system = (job.original_source or "").rpartition("(")[2].rstrip(")") or "job system"
        return "open", f"listed today by the employer's own {system}", 0

    ats_kind = ats_from_url(job.job_url)
    if src == "oracle" or ats_kind == "oracle":
        if client is not None:
            return _oracle_verify(job, client)

    if src == "workable" or ats_kind == "workable":
        if client is None:
            return "", "Workable client unavailable", 0
        return _workable_verify(job, client)

    if src == "bamboohr" or ats_kind == "bamboohr":
        if client is None:
            return "", "BambooHR client unavailable", 0
        return _bamboohr_verify(job, client)

    if src == "amazon":
        return _verify_career_html(job, client, is_employer=True)

    if src == "other_systems":
        system = (job.original_source or "").rpartition("(")[2].rstrip(")") or "job system"
        if client is not None and (job.job_url or "").startswith("http"):
            return _verify_career_html(job, client, is_employer=True)
        return "uncertain", (f"not in today's answer from the employer's {system} (its search is capped, so it may "
                             f"still be open); open the link to check"), 0

    host = (urlparse(job.job_url or "").netloc or "").lower()
    if job.source == "careers_pages":
        # Read from the company's own careers page (data/employers/company_portals.csv),
        # so it is the employer's listing, not an aggregator's.
        if LISTING_PAGE.search(job.role or ""):
            return "uncertain", (f"'{job.role[:60]}' on {host or 'the careers page'} reads like a page of many "
                                 f"jobs, not one posting; open the link to check"), 0
        if job.job_id in (seen_today or set()):
            if client is not None and (not job.location or len(job.description or "") < 200):
                st, ev, c = _verify_career_html(job, client, is_employer=True)
                if st in ("closed", "expired", "open"):
                    return st, ev, c
            return "open", f"listed today on the company's own careers page ({job.company}, {host})", 0
        if client is not None and (job.job_url or "").startswith("http"):
            return _verify_career_html(job, client, is_employer=True)
        return "uncertain", (f"not on the company's careers page today ({job.company}, {host}); "
                             f"open the link to check"), 0

    if job.source == "jooble":
        where = f"; originally listed on {job.original_source}" if job.original_source else ""
        return "uncertain", f"aggregator listing via {host or src}, employer page not confirmed{where}", 0

    if job.source == "gemini_sheet":
        return "uncertain", f"from Google Sheet ({host or 'sheet'}); link not scraped — using sheet data", 0

    if client is not None and (job.job_url or "").startswith("http"):
        if "unstop.com" in host:
            return _unstop_verify(job, client)
        if "jobright.ai" in host:
            return _jobright_verify(job, client)
        is_emp = bool(ats_from_url(job.job_url) or "applytojob.com" in host)
        return _verify_career_html(job, client, is_employer=is_emp)

    if job.source == "github_sheets":
        return "uncertain", f"listed in {job.original_source}; link goes to {host}, which the agent cannot confirm", 0
    where = f"; originally listed on {job.original_source}" if job.original_source else ""
    return "uncertain", f"aggregator listing via {host or src}, employer page not confirmed{where}", 0


def verify_all(
    jobs: dict[str, Job],
    client: httpx.Client,
    *,
    seen_today: dict[str, set[str]],
    complete_sources: set[str],
    candidates: list[Job],
    max_age: int,
    budget: int,
    on_progress=None,
) -> VerifyStats:
    """Run the cheap checks on everything and the network checks on the
    shortlist, best first, until the budget is spent.

    seen_today maps a source name to the job ids it returned this run.
    complete_sources lists sources whose fetch fully succeeded this run;
    only those may mark absent postings closed.
    """
    stats = VerifyStats()

    # 1. Free checks on every live record.
    for job in jobs.values():
        if job.verification in ("closed", "expired"):
            continue
        if check_age(job, max_age):
            stats.expired += 1
            continue
        if (
            job.source in COMPLETE_LISTING
            and job.source in complete_sources
            and job.job_id not in seen_today.get(job.source, set())
        ):
            _set(job, "closed", f"no longer listed on the employer's {job.source} board as of {ist_stamp()}")
            stats.closed += 1
            continue
        flags = red_flags(job)
        days = age_days(job.posted_at) if job.posted_verified else None
        if days is not None and days > 90 and job.source in ATS_SOURCES:
            flags.append(f"posted {days} days ago and still listed; may be an always-open pipeline posting")
        if flags:
            note = "; ".join(flags)
            if note not in (job.risks or ""):
                job.risks = "; ".join(x for x in (job.risks, note) if x)[:300]

    # 2. Network checks for the shortlist.
    is_mock = isinstance(getattr(client, "_transport", None), httpx.MockTransport)
    host_last_req: dict[str, float] = {}
    host_blocks: dict[str, int] = {}
    for job in candidates:
        free = (
            (job.source == "other_systems" and job.job_id in seen_today.get("other_systems", set()))
            or (job.source == "careers_pages" and job.job_id in seen_today.get("careers_pages", set()) and bool(job.location) and len(job.description or "") >= 200)
            or job.source == "jooble"
            or (job.source == "gemini_sheet" and not ats_from_url(job.job_url))
            or is_no_fetch(job.job_url)
        )
        # ashby is intentionally NOT free: it queries the employer's board API,
        # which is a verification request that counts against the budget.
        if stats.network_calls >= budget and not free:
            continue
        if job.verification in ("closed", "expired"):
            continue

        is_wd = job.source == "workday" or ats_from_url(job.job_url) == "workday"
        # Rate-limit buckets are per employer host. Workday used to share one
        # "workday" key, so three challenged tenants stopped every other
        # employer's Workday postings from being checked at all.
        host_key = (urlparse(job.job_url or "").netloc or "").lower()
        if is_wd and not host_key:
            host_key = "workday"
        if host_key and host_blocks.get(host_key, 0) >= 3:
            status, evidence, calls = "", f"{host_key} check skipped: rate-limit/challenge active this run", 0
        else:
            if not free and host_key and host_key in host_last_req and not is_mock:
                delay = 0.5 if (is_wd or host_key in ("jobright.ai", "www.adzuna.in")) else 0.25
                wait = delay - (time.monotonic() - host_last_req[host_key])
                if wait > 0:
                    time.sleep(wait)
            status, evidence, calls = verify_one(job, client, seen_today.get(job.source, set()))
            if calls and host_key:
                host_last_req[host_key] = time.monotonic()
                if not status and ("challenge" in evidence or "HTTP 429" in evidence or (host_key in ("www.adzuna.in", "jobright.ai") and "HTTP 403" in evidence)):
                    host_blocks[host_key] = host_blocks.get(host_key, 0) + 1
                elif status:
                    host_blocks[host_key] = 0

        stats.network_calls += calls
        stats.checked += 1
        if not status and WORKDAY_WITHDRAWN in evidence and not listed_today(job, seen_today):
            status = "closed"
            evidence = (f"Workday refuses this posting (HTTP 403, {WORKDAY_WITHDRAWN}) and it is not in "
                        f"today's listings: taken down")
        if status:
            should_stamp = calls > 0 or status in ("open", "closed", "expired") or is_no_fetch(job.job_url) or job.source == "jooble"
            _set(job, status, evidence, stamp=should_stamp)
            if status == "closed":
                stats.closed += 1
            elif status == "expired":
                stats.expired += 1
        else:
            # Inconclusive (timeout, refused, 5xx, challenge). Never stamp a check time,
            # so the next run retries it.
            stats.errors.append(f"{job.company} / {job.role}: {evidence}")
            if not job.verification:
                job.verification = "uncertain"
                job.verify_evidence = f"check could not be completed: {evidence}"[:300]
                job.verified_at = ""
            elif job.verification == "open" and not listed_today(job, seen_today):
                # An old "open" is only kept while the job is still listed
                # today; otherwise nothing current supports it.
                job.verification = "uncertain"
                job.verify_evidence = (
                    f"could not re-check today ({evidence}) and not in today's listings; "
                    f"last confirmed open {job.verified_at or 'at an unknown time'}"
                )[:300]
        if on_progress and stats.checked % 10 == 0:
            on_progress(f"verified {stats.checked}/{len(candidates)}")

    for job in jobs.values():
        if job.verification == "open":
            stats.open += 1
        elif job.verification == "uncertain":
            stats.uncertain += 1
    return stats
