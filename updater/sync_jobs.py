"""LinkedIn Recommended Openings -> verified jobhunt report cards.

This is the authoritative filter and HTML injector. The Chrome extension only
extracts what is visible on LinkedIn; every keep/reject decision is made here,
against `blacklist.json` and `trusted_companies.json`, so editing those files
changes the result without touching the extension.

Pipeline
--------
1. `evaluate_job()` normalises one LinkedIn card, applies the blacklist and
   red-flag rules, scores trust signals, and returns keep / review / reject.
2. `sync_payload()` deduplicates against `data/jobs.csv`, the persisted
   `data/linkedin_recommended.json` store, and the existing HTML cards.
3. New keeps are saved to `jobs.csv` (so the report's status radios work),
   appended to the JSON store, and injected at the top of the Jobs tab in
   `drafts/REPORT-latest.html` and `drafts/REPORT-<today>.html`.
4. Every HTML file is backed up to `backups/linkedin-opening/` before writing.

Run standalone (fallback receiver on port 8766):
    python updater/sync_jobs.py --serve

Merge an exported JSON file:
    python updater/sync_jobs.py --input linkedin_jobs.json

The existing `tools/sync_server.py` on port 8765 exposes the same endpoints,
so the extension works with the server you already start via
`start_sync_server.bat`.
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import shutil
import sys
import threading
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.clock import ist_date, ist_stamp, now_utc, parse_when
from core.marks import CHOICES
from core.models import (
    ACTED,
    USER_SET,
    Decision,
    Eligibility,
    Job,
    JobStatus,
    Verification,
    make_job_id,
)
from storage.csv_store import CsvStore

UPDATER_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
DRAFTS_DIR = ROOT / "drafts"
JOBS_CSV = DATA_DIR / "jobs.csv"
STORE_FILE = DATA_DIR / "linkedin_recommended.json"
EASY_APPLY_ISSUES_FILE = DATA_DIR / "linkedin_easy_apply_issues.json"
APPLICATIONS_FILE = DATA_DIR / "applications.jsonl"
_DEFAULT_APPLICATIONS_FILE = APPLICATIONS_FILE
BACKUP_DIR = ROOT / "backups" / "linkedin-opening"
BLACKLIST_FILE = UPDATER_DIR / "blacklist.json"
TRUSTED_FILE = UPDATER_DIR / "trusted_companies.json"
SETTINGS_FILE = UPDATER_DIR / "settings.json"

SOURCE = "linkedin_opening"
SECTION_START = "<!--linkedin-opening:start-->"
SECTION_END = "<!--linkedin-opening:end-->"
EA_SECTION_START = "<!--linkedin-easy-apply-issues:start-->"
EA_SECTION_END = "<!--linkedin-easy-apply-issues:end-->"
STYLE_ID = "linkedin-opening-css"
HOST = "127.0.0.1"
PORT = 8766

MAX_PAYLOAD_RECORDS = 200

DEFAULT_SETTINGS: dict[str, Any] = {
    "require_trusted_or_verified": True,
    "min_employee_count": 200,
    "allow_review": False,
    "reject_edtech_roles": True,
    "llm_verify_ambiguous": True,
    "max_jobs_per_scan": 25,
    "min_delay_ms": 1200,
    "max_delay_ms": 2800,
    "section_title": "LinkedIn Recommended Openings",
    "keep_days": 90,
}

DEFAULT_INDUSTRY_FLAGS = [
    "e-learning",
    "education management",
    "higher education",
    "primary and secondary education",
    "education",
]

DEFAULT_EDTECH_ROLE_PATTERNS = [
    r"\bsoftware\b",
    r"\bdeveloper\b",
    r"\bengineer\b",
    r"\bdata\b",
    r"\banalyst\b",
    r"\bproduct manager\b",
    r"\bproject manager\b",
    r"\bconsultant\b",
    r"\bsales\b",
    r"\bmarketing\b",
    r"\boperations\b",
]

_STORE_LOCK = threading.RLock()
_PUNCT = re.compile(r"[^a-z0-9]+")
_WS = re.compile(r"\s+")

_COMPANY_SUFFIXES = {
    "ai", "inc", "llc", "ltd", "limited", "pvt", "private", "plc", "corp",
    "corporation", "co", "gmbh", "bv", "sa", "technologies", "technology",
    "tech", "labs", "lab", "software", "solutions", "systems", "india",
    "global", "group", "company", "services", "service", "consulting",
    "consultancy", "enterprises", "enterprise", "international",
}

_TITLE_NOISE = {
    "remote", "hybrid", "onsite", "on-site", "on", "site", "india", "bangalore",
    "bengaluru", "mumbai", "pune", "delhi", "ncr", "gurgaon", "gurugram",
    "noida", "hyderabad", "chennai", "kolkata", "ahmedabad", "jaipur",
    "fulltime", "full-time", "parttime", "part-time", "contract", "contractual",
    "urgent", "hiring", "immediate", "joiner", "opening", "openings", "job",
    "jobs", "vacancy", "vacancies", "position", "role",
}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def load_settings() -> dict[str, Any]:
    loaded = _read_json(SETTINGS_FILE, {})
    out = dict(DEFAULT_SETTINGS)
    if isinstance(loaded, dict):
        out.update(loaded)
    return out


def _compile_flags(items: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in items or []:
        if isinstance(item, str):
            item = {"pattern": item, "weight": 100, "reason": item}
        if not isinstance(item, dict) or not item.get("pattern"):
            continue
        try:
            rx = re.compile(str(item["pattern"]), re.I)
        except re.error:
            continue
        out.append({**item, "rx": rx})
    return out


def load_config() -> dict[str, Any]:
    """Load and compile the three editable config files once per request."""
    blacklist = _read_json(BLACKLIST_FILE, {})
    trusted = _read_json(TRUSTED_FILE, {})
    settings = load_settings()
    if not isinstance(blacklist, dict):
        blacklist = {}
    if not isinstance(trusted, dict):
        trusted = {}
    return {
        "blacklist": blacklist,
        "trusted": trusted,
        "settings": settings,
        "company_blacklist": blacklist.get("company_blacklist") or [],
        "company_name_flags": _compile_flags(blacklist.get("company_name_red_flags")),
        "description_flags": _compile_flags(blacklist.get("description_red_flags")),
        "industry_flags": [str(x).lower() for x in (blacklist.get("industry_red_flags") or DEFAULT_INDUSTRY_FLAGS)],
        "edtech_role_patterns": [
            re.compile(str(x), re.I)
            for x in (blacklist.get("role_red_flags_for_edtech") or DEFAULT_EDTECH_ROLE_PATTERNS)
        ],
        "agency_patterns": [
            re.compile(str(x), re.I)
            for x in (blacklist.get("suspicious_agency_patterns") or [])
        ],
        "trusted_entries": _trusted_entries(trusted),
    }


def _trusted_entries(trusted: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for entry in trusted.get("companies") or []:
        if isinstance(entry, dict) and entry.get("name"):
            entries.append(entry)
    for item in trusted.get("edtech_exceptions") or []:
        if isinstance(item, str):
            entries.append(
                {
                    "name": item,
                    "aliases": [],
                    "tier": "edtech",
                    "label": "Verified EdTech",
                    "domain": "",
                }
            )
        elif isinstance(item, dict) and item.get("name"):
            entries.append({"tier": "edtech", "label": "Verified EdTech", **item})
    return entries


# ---------------------------------------------------------------------------
# Normalisation and matching
# ---------------------------------------------------------------------------


def normalize_company(name: str) -> str:
    base = _PUNCT.sub(" ", (name or "").lower()).strip()
    parts = [p for p in base.split() if p]
    while parts and parts[-1] in _COMPANY_SUFFIXES:
        parts.pop()
    return " ".join(parts)


def normalize_title(title: str) -> str:
    base = _PUNCT.sub(" ", (title or "").lower()).strip()
    parts = [p for p in base.split() if p and p not in _TITLE_NOISE]
    return " ".join(parts)


def dedupe_key(company: str, title: str) -> str:
    return f"{normalize_company(company)}|{normalize_title(title)}"


def _word_in(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def _entry_aliases(entry: dict[str, Any]) -> list[str]:
    raw = [entry.get("name", "")] + list(entry.get("aliases") or [])
    return [normalize_company(str(x)) for x in raw if str(x or "").strip()]


def _match_company_entry(company: str, entries: list[dict[str, Any]]) -> dict[str, Any] | None:
    norm = normalize_company(company)
    if not norm:
        return None
    best: tuple[int, dict[str, Any]] | None = None
    for entry in entries:
        for alias in _entry_aliases(entry):
            if not alias:
                continue
            if norm == alias or _word_in(alias, norm):
                if best is None or len(alias) > best[0]:
                    best = (len(alias), entry)
    return best[1] if best else None


def _match_trusted(company: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    return _match_company_entry(company, cfg["trusted_entries"])


def _is_edtech_exception(company: str, cfg: dict[str, Any]) -> bool:
    entry = _match_trusted(company, cfg)
    if not entry:
        return False
    tier = str(entry.get("tier") or "").lower()
    label = str(entry.get("label") or "").lower()
    return tier in {"edtech", "education"} or "edtech" in label or "education" in label


def _blacklist_match(company: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    return _match_company_entry(company, cfg["company_blacklist"])


def _positive_match(rx: re.Pattern[str], text: str) -> re.Match[str] | None:
    """Ignore obvious negations such as 'no registration fee'."""
    for match in rx.finditer(text):
        prefix = text[max(0, match.start() - 28) : match.start()].lower()
        if re.search(r"\b(no|not|never|without|zero)\s*$", prefix):
            continue
        return match
    return None


def _employee_count(*values: Any) -> int:
    for value in values:
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
        text = str(value or "").replace(",", "")
        if not text:
            continue
        m = re.search(r"(\d+)\s*-\s*(\d+)\s*employees", text, re.I)
        if m:
            return int(m.group(1))
        m = re.search(r"(\d+)\+?\s*employees", text, re.I)
        if m:
            return int(m.group(1))
        m = re.search(r"(\d+)\s*-\s*(\d+)\s*associated members", text, re.I)
        if m:
            return int(m.group(1))
        m = re.search(r"(\d+)\+?\s*associated members", text, re.I)
        if m:
            return int(m.group(1))
    return 0


def _followers_count(*values: Any) -> int:
    for value in values:
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
        text = str(value or "").replace(",", "")
        m = re.search(r"(\d+(?:\.\d+)?)\s*([kmb])?\s*followers", text, re.I)
        if m:
            number = float(m.group(1))
            suffix = (m.group(2) or "").lower()
            if suffix == "k":
                number *= 1_000
            elif suffix == "m":
                number *= 1_000_000
            elif suffix == "b":
                number *= 1_000_000_000
            return int(number)
    return 0


def extract_li_job_id(url: str) -> str:
    text = (url or "").strip()
    if re.fullmatch(r"\d{6,}", text):
        return text
    m = re.search(r"(?:/jobs/view/|currentJobId=)(\d{6,})", text)
    return m.group(1) if m else ""


def canonical_url(job_id: str) -> str:
    return f"https://www.linkedin.com/jobs/view/{job_id}/" if job_id else ""


def _parse_relative_posted(posted: str, fetched_at: str) -> str:
    text = _WS.sub(" ", (posted or "").strip())
    if not text:
        return ""
    base = parse_when(fetched_at) or now_utc()
    if re.search(r"just\s+now|today", text, re.I):
        return base.isoformat(timespec="seconds")
    m = re.search(r"(\d+)\s*(minute|hour|day|week|month)s?\s+ago", text, re.I)
    if not m:
        return ""
    amount = int(m.group(1))
    unit = m.group(2).lower()
    delta = {
        "minute": timedelta(minutes=amount),
        "hour": timedelta(hours=amount),
        "day": timedelta(days=amount),
        "week": timedelta(weeks=amount),
        "month": timedelta(days=30 * amount),
    }[unit]
    return (base - delta).isoformat(timespec="seconds")


def _experience_asked(title: str, description: str) -> str:
    text = f"{title}\n{description}"
    m = re.search(r"(\d+)\s*(?:-|–|to)\s*(\d+)\s*(?:\+)?\s*years?", text, re.I)
    if m:
        return f"{m.group(1)}-{m.group(2)} years"
    m = re.search(r"(\d+)\s*\+\s*years?", text, re.I)
    if m:
        return f"{m.group(1)}+ years"
    if re.search(r"\b(fresher|entry[- ]level|graduate|0-1 year)\b", text, re.I):
        return "Fresher / entry level"
    return ""


def _fmt_stamp(raw: str) -> str:
    when = parse_when(raw)
    return ist_stamp(when) if when else (raw or "-")


def _e(value: Any) -> str:
    return html.escape(str(value or ""), quote=True)


def _safe_url(url: str) -> str:
    url = (url or "").strip()
    if url.startswith("https://www.linkedin.com/jobs/view/"):
        return url
    if url.startswith("https://") or url.startswith("http://"):
        return url
    return ""


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def evaluate_job(raw: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return a normalised record with verdict keep/review/reject."""
    cfg = cfg or load_config()
    settings = cfg["settings"]

    title = _WS.sub(" ", str(raw.get("title") or raw.get("role") or "")).strip()[:300]
    company = _WS.sub(" ", str(raw.get("company") or "")).strip()[:200]
    source = str(raw.get("source") or "")
    apply_method = str(raw.get("apply_method") or "")
    description = str(raw.get("description") or "").strip()[:30000]
    location = _WS.sub(" ", str(raw.get("location") or "")).strip()[:250]
    work_mode = _WS.sub(" ", str(raw.get("work_mode") or "")).strip()[:40]
    industry = _WS.sub(" ", str(raw.get("industry") or "")).strip()[:150]
    company_url = _safe_url(str(raw.get("company_url") or raw.get("companyUrl") or ""))
    external_url = _safe_url(str(raw.get("external_apply_url") or raw.get("externalApplyUrl") or ""))
    li_id = extract_li_job_id(str(raw.get("jobId") or raw.get("li_job_id") or raw.get("url") or ""))
    url = canonical_url(li_id) or _safe_url(str(raw.get("url") or ""))
    fetched_at = str(raw.get("fetched_at") or now_utc().isoformat(timespec="seconds"))
    posted = _WS.sub(" ", str(raw.get("posted") or ""))[:120]
    posted_at = str(raw.get("posted_at") or "") or _parse_relative_posted(posted, fetched_at)
    easy_apply = bool(raw.get("easy_apply") or raw.get("easyApply"))
    company_verified = bool(raw.get("company_verified") or raw.get("companyVerified"))
    employee_count = _employee_count(
        raw.get("employee_count"), raw.get("employeeCount"), raw.get("employees"), raw.get("company_size")
    )
    followers = _followers_count(raw.get("followers"), raw.get("follower_count"), description)
    applicants = _WS.sub(" ", str(raw.get("applicants") or ""))[:80]
    experience = _WS.sub(" ", str(raw.get("experience") or "")).strip()[:80] or _experience_asked(title, description)

    reject_reasons: list[str] = []
    trust_reasons: list[str] = []
    red_flags: list[str] = []
    score = 0

    if not title or not company:
        return _record(
            raw, title, company, description, location, work_mode, industry, company_url,
            external_url, li_id, url, fetched_at, posted, posted_at, easy_apply,
            company_verified, employee_count, followers, applicants, experience,
            source=source, apply_method=apply_method,
            verdict="reject", trust="Suspicious", score=0,
            trust_reasons=[], reject_reasons=["missing job title or company"], red_flags=[],
        )

    if not url:
        return _record(
            raw, title, company, description, location, work_mode, industry, company_url,
            external_url, li_id, url, fetched_at, posted, posted_at, easy_apply,
            company_verified, employee_count, followers, applicants, experience,
            source=source, apply_method=apply_method,
            verdict="reject", trust="Suspicious", score=0,
            trust_reasons=[], reject_reasons=["not a LinkedIn job URL"], red_flags=[],
        )

    # 1. Hard company blacklist.
    blacklisted = _blacklist_match(company, cfg)
    if blacklisted:
        reason = str(blacklisted.get("reason") or "known training/placement institute")
        reject_reasons.append(f"Blacklisted company: {reason}")
        return _record(
            raw, title, company, description, location, work_mode, industry, company_url,
            external_url, li_id, url, fetched_at, posted, posted_at, easy_apply,
            company_verified, employee_count, followers, applicants, experience,
            source=source, apply_method=apply_method,
            verdict="reject", trust="Suspicious", score=0,
            trust_reasons=[], reject_reasons=reject_reasons, red_flags=[reason],
        )

    # 2. Company-name red flags (training institute / placement mill).
    trusted_entry = _match_trusted(company, cfg)
    edtech_exception = _is_edtech_exception(company, cfg)
    if not trusted_entry and not edtech_exception:
        for item in cfg["company_name_flags"]:
            if item["rx"].search(company):
                reason = str(item.get("reason") or item["pattern"])
                reject_reasons.append(f"Company name matches a training/placement pattern: {reason}")
                return _record(
                    raw, title, company, description, location, work_mode, industry, company_url,
                    external_url, li_id, url, fetched_at, posted, posted_at, easy_apply,
                    company_verified, employee_count, followers, applicants, experience,
                    source=source, apply_method=apply_method,
                    verdict="reject", trust="Suspicious", score=0,
                    trust_reasons=[], reject_reasons=reject_reasons, red_flags=[reason],
                )

    # 3. Description red flags.
    text = f"{title}\n{company}\n{description}"
    hard_flag = False
    flag_weight = 0
    for item in cfg["description_flags"]:
        match = _positive_match(item["rx"], text)
        if not match:
            continue
        weight = int(item.get("weight") or 50)
        reason = str(item.get("reason") or item["pattern"])
        red_flags.append(reason)
        flag_weight += weight
        if weight >= 100:
            hard_flag = True
    if flag_weight:
        if hard_flag:
            reject_reasons.append("Description contains a hard fraud/training red flag: " + "; ".join(red_flags))
        else:
            trust_reasons.append(f"Soft red flags: {'; '.join(red_flags)}")

    # 4. EdTech / education employer hiring for a software/analyst/PM role.
    if settings.get("reject_edtech_roles", True) and industry and not edtech_exception:
        industry_low = industry.lower()
        if any(flag in industry_low for flag in cfg["industry_flags"]):
            if any(rx.search(title) for rx in cfg["edtech_role_patterns"]):
                reject_reasons.append(
                    f"Education/E-Learning employer ({industry}) hiring for a role this filter treats as a "
                    "training-institute risk; add the company to trusted_companies.json if it is a real product company"
                )
                hard_flag = True

    # 5. Trust signals.
    trust_label = ""
    if trusted_entry:
        trust_label = str(trusted_entry.get("label") or "Verified Employer")
        score += 100
        trust_reasons.insert(0, f"Whitelisted employer ({trust_label})")
    if company_verified:
        # A LinkedIn-verified company page is the "verified" half of the
        # require_trusted_or_verified policy. It must be enough to keep a
        # legitimate employer even when the employee count is not visible in
        # the card or the company is missing from the whitelist.
        score += 70
        trust_reasons.append("LinkedIn company verification badge")
        if not trust_label:
            trust_label = "Verified Employer"
    if employee_count >= 5000:
        score += 35
        trust_reasons.append(f"Large employer ({employee_count:,}+ employees)")
    elif employee_count >= 1000:
        score += 30
        trust_reasons.append(f"Established employer ({employee_count:,}+ employees)")
    elif employee_count >= 500:
        score += 20
        trust_reasons.append(f"500+ employees ({employee_count:,})")
    elif employee_count >= int(settings.get("min_employee_count", 200)):
        score += 10
        trust_reasons.append(f"{employee_count:,} employees")
    if followers >= 10000:
        score += 10
        trust_reasons.append(f"{followers:,} LinkedIn followers")

    if external_url:
        host = urlparse(external_url).netloc.lower()
        host = re.sub(r"^(www|jobs|careers|apply|job|boards|talent|recruiting)\.", "", host)
        domain_token = (host.split(".")[0] if host else "").lower()
        company_tokens = set(re.findall(r"[a-z0-9]+", normalize_company(company)))
        if domain_token and domain_token in company_tokens:
            score += 10
            trust_reasons.append(f"Corporate application domain ({host})")

    # 6. Agency signal: not fatal for a verified employer, but a reason to be careful.
    agency = next((rx.search(company) for rx in cfg["agency_patterns"] if rx.search(company)), None)
    if agency and not trusted_entry:
        score -= 20
        trust_reasons.append("Staffing/consulting agency signal in company name")

    # 7. Unknown small employer: do not keep by default.
    min_employees = int(settings.get("min_employee_count", 200))
    unverified = not trusted_entry and not company_verified and employee_count < min_employees
    if unverified:
        score -= 25
        trust_reasons.append("No whitelist hit, no LinkedIn verification, under the employee threshold")

    # 8. Verdict.
    if hard_flag:
        verdict = "reject"
    elif trusted_entry:
        verdict = "keep"
    elif score >= 70:
        verdict = "keep"
    elif score >= 40:
        verdict = "review"
    else:
        verdict = "reject"

    if verdict == "review" and settings.get("llm_verify_ambiguous", True):
        try:
            from updater import llm_verify

            ai = llm_verify.classify(
                {
                    "title": title,
                    "company": company,
                    "location": location,
                    "work_mode": work_mode,
                    "easy_apply": easy_apply,
                    "company_verified": company_verified,
                    "employee_count": employee_count,
                    "followers": followers,
                    "industry": industry,
                    "description": description,
                }
            )
        except Exception:
            ai = None
        if ai:
            trust_reasons.append(
                f"AI second opinion: {ai['verdict']} via {ai['provider']} ({ai['confidence']}% confidence)"
            )
            if ai["verdict"] == "keep":
                verdict = "keep"
                trust_label = str(ai.get("trust") or "Verified Employer")
            elif ai["verdict"] == "reject":
                verdict = "reject"
                trust_label = "Suspicious"
                reject_reasons.extend(ai.get("red_flags") or ai.get("reasons") or ["AI flagged the employer"])
            else:
                verdict = "review"

    if verdict == "reject" and not reject_reasons:
        reject_reasons.append(
            "Unverified employer: not on the trusted list, no LinkedIn verification badge, "
            "and below the employee threshold"
        )
    if verdict == "review" and not settings.get("allow_review", False):
        verdict = "reject"
        reject_reasons.append(
            "Needs manual review: add the company to updater/trusted_companies.json if it is legitimate"
        )

    if not trust_label:
        trust_label = "Unverified Employer" if verdict != "keep" else "Established Employer"

    return _record(
        raw, title, company, description, location, work_mode, industry, company_url,
        external_url, li_id, url, fetched_at, posted, posted_at, easy_apply,
        company_verified, employee_count, followers, applicants, experience,
        source=source, apply_method=apply_method,
        verdict=verdict, trust=trust_label, score=max(0, min(100, score)),
        trust_reasons=trust_reasons, reject_reasons=reject_reasons, red_flags=red_flags,
    )


def _record(
    raw: dict[str, Any],
    title: str,
    company: str,
    description: str,
    location: str,
    work_mode: str,
    industry: str,
    company_url: str,
    external_url: str,
    li_id: str,
    url: str,
    fetched_at: str,
    posted: str,
    posted_at: str,
    easy_apply: bool,
    company_verified: bool,
    employee_count: int,
    followers: int,
    applicants: str,
    experience: str,
    source: str = "",
    apply_method: str = "",
    *,
    verdict: str,
    trust: str,
    score: int,
    trust_reasons: list[str],
    reject_reasons: list[str],
    red_flags: list[str],
) -> dict[str, Any]:
    return {
        "li_job_id": li_id,
        "job_id": make_job_id(company, title, url) if title and company and url else "",
        "source": source,
        "apply_method": apply_method,
        "title": title,
        "company": company,
        "company_url": company_url,
        "company_verified": company_verified,
        "employee_count": employee_count,
        "followers": followers,
        "industry": industry,
        "location": location,
        "work_mode": work_mode,
        "posted": posted,
        "posted_at": posted_at,
        "easy_apply": easy_apply,
        "apply_type": "Easy Apply" if easy_apply else "External Apply",
        "external_apply_url": external_url,
        "url": url,
        "canonical_url": url,
        "description": description,
        "applicants": applicants,
        "experience": experience,
        "fetched_at": fetched_at,
        "verdict": verdict,
        "trust": trust,
        "trust_score": score,
        "trust_reasons": trust_reasons,
        "reject_reasons": reject_reasons,
        "red_flags": red_flags,
    }


# ---------------------------------------------------------------------------
# Store, dedupe, CSV
# ---------------------------------------------------------------------------


def _load_json_store(path: Path) -> dict[str, Any]:
    data = _read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    jobs = data.get("jobs")
    if not isinstance(jobs, list):
        jobs = []
    return {"version": 1, "updated_at": data.get("updated_at") or "", "jobs": jobs}


def _save_json_store(path: Path, store: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    store["version"] = 1
    store["updated_at"] = now_utc().isoformat(timespec="seconds")
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _load_store() -> dict[str, Any]:
    return _load_json_store(STORE_FILE)


def _save_store(store: dict[str, Any]) -> None:
    _save_json_store(STORE_FILE, store)


def _load_ea_issues_store() -> dict[str, Any]:
    return _load_json_store(EASY_APPLY_ISSUES_FILE)


def _save_ea_issues_store(store: dict[str, Any]) -> None:
    _save_json_store(EASY_APPLY_ISSUES_FILE, store)


def _prune_store(store: dict[str, Any], keep_days: int) -> None:
    if keep_days <= 0:
        return
    cutoff = now_utc() - timedelta(days=keep_days)
    kept = []
    for rec in store.get("jobs", []):
        when = parse_when(str(rec.get("fetched_at") or ""))
        if when is None or when >= cutoff:
            kept.append(rec)
    store["jobs"] = kept


def _existing_index(store: dict[str, Any]) -> dict[str, Any]:
    by_li: set[str] = set()
    by_key: dict[str, str] = {}
    store_by_li: dict[str, dict[str, Any]] = {}
    store_by_key: dict[str, dict[str, Any]] = {}
    for rec in store.get("jobs", []):
        li = str(rec.get("li_job_id") or extract_li_job_id(str(rec.get("url") or "")))
        key = dedupe_key(str(rec.get("company") or ""), str(rec.get("title") or ""))
        if li:
            by_li.add(li)
            store_by_li[li] = rec
        if key != "|":
            by_key[key] = str(rec.get("job_id") or "")
            store_by_key[key] = rec

    # Existing jobhunt records: canonical LinkedIn URL and company+title.
    # Read only the four columns we need; jobs.csv is large and a full
    # CsvStore.load() here would dominate a scan.
    if JOBS_CSV.exists():
        try:
            with JOBS_CSV.open("r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    li = extract_li_job_id(str(row.get("job_url") or ""))
                    if li:
                        by_li.add(li)
                    key = dedupe_key(str(row.get("company") or ""), str(row.get("role") or ""))
                    if key != "|":
                        by_key.setdefault(key, str(row.get("job_id") or ""))
        except Exception:
            pass

    # Existing injected cards, including their explicit company/title attrs.
    for path in (DRAFTS_DIR / "REPORT-latest.html", DRAFTS_DIR / f"REPORT-{ist_date()}.html"):
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:
            continue
        for m in re.finditer(r"data-li-job-id='(\d{6,})'", text):
            by_li.add(m.group(1))
        for m in re.finditer(
            r"data-li-job-id='[^']*'[^>]*data-li-company='([^']*)'[^>]*data-li-title='([^']*)'",
            text,
        ):
            key = dedupe_key(html.unescape(m.group(1)), html.unescape(m.group(2)))
            if key != "|":
                by_key.setdefault(key, "")
        for m in re.finditer(r"https://www\.linkedin\.com/jobs/view/(\d{6,})/", text):
            by_li.add(m.group(1))
    return {
        "by_li": by_li,
        "by_key": by_key,
        "store_by_li": store_by_li,
        "store_by_key": store_by_key,
    }


def _update_store_record(rec: dict[str, Any], ev: dict[str, Any]) -> None:
    rec["easy_apply"] = ev.get("easy_apply", rec.get("easy_apply"))
    rec["apply_type"] = ev.get("apply_type", rec.get("apply_type"))
    rec["apply_method"] = ev.get("apply_method", rec.get("apply_method"))
    rec["trust"] = ev.get("trust", rec.get("trust"))
    rec["trust_score"] = max(int(rec.get("trust_score") or 0), int(ev.get("trust_score") or 0))
    rec["company_verified"] = bool(ev.get("company_verified") or rec.get("company_verified"))
    rec["employee_count"] = max(int(rec.get("employee_count") or 0), int(ev.get("employee_count") or 0))
    rec["followers"] = max(int(rec.get("followers") or 0), int(ev.get("followers") or 0))
    if ev.get("company"):
        rec["company"] = ev["company"]
    if ev.get("title"):
        rec["title"] = ev["title"]
    if ev.get("location"):
        rec["location"] = ev["location"]
    if ev.get("canonical_url"):
        rec["canonical_url"] = ev["canonical_url"]
        rec["url"] = ev["canonical_url"]
    if ev.get("work_mode"):
        rec["work_mode"] = ev["work_mode"]
    if ev.get("industry"):
        rec["industry"] = ev["industry"]
    if ev.get("external_apply_url"):
        rec["external_apply_url"] = ev["external_apply_url"]
    if ev.get("source"):
        rec["source"] = ev["source"]
    if len(str(ev.get("description") or "")) > len(str(rec.get("description") or "")):
        rec["description"] = ev["description"]
    rec["fetched_at"] = ev.get("fetched_at") or rec.get("fetched_at")
    rec["posted"] = ev.get("posted") or rec.get("posted")
    if ev.get("posted_at"):
        rec["posted_at"] = ev["posted_at"]


def _upsert_jobs_csv(records: list[dict[str, Any]]) -> None:
    if not records:
        return
    store = CsvStore(JOBS_CSV)
    jobs = store.load()
    for rec in records:
        job_id = str(rec.get("job_id") or "")
        if not job_id:
            continue
        prior = jobs.get(job_id)
        reason = (
            f"LinkedIn Recommended: {rec.get('trust', 'Verified Employer')} "
            f"(trust {rec.get('trust_score', 0)}/100)"
        )
        notes = (
            f"[linkedin-opening] easy_apply={bool(rec.get('easy_apply'))}; "
            f"trust={rec.get('trust', '')}; li_job_id={rec.get('li_job_id', '')}; "
            f"fetched={rec.get('fetched_at', '')}"
        )
        if prior is not None:
            prior.company = str(rec.get("company") or prior.company)
            prior.role = str(rec.get("title") or prior.role)
            prior.job_url = str(rec.get("canonical_url") or prior.job_url)
            prior.description = str(rec.get("description") or prior.description)
            prior.location = str(rec.get("location") or prior.location)
            prior.posted_at = str(rec.get("posted_at") or prior.posted_at)
            prior.score = max(int(prior.score or 0), int(rec.get("trust_score") or 0))
            prior.reason = reason
            prior.experience = str(rec.get("experience") or prior.experience)
            prior.verification = Verification.OPEN.value
            prior_status = str(prior.status or "").upper()
            if prior_status not in ACTED and prior_status != JobStatus.REFERRAL.value:
                prior.status = JobStatus.SCORED.value
            if prior.decision in ("", Decision.UNDECIDED.value):
                prior.decision = Decision.WATCH.value
            if not (prior.notes or "").startswith("[linkedin-opening]"):
                prior.notes = notes
            prior.touch()
            continue
        jobs[job_id] = Job(
            job_id=job_id,
            company=str(rec.get("company") or "Company"),
            role=str(rec.get("title") or "Role"),
            source=str(rec.get("source") or SOURCE),
            job_url=str(rec.get("canonical_url") or ""),
            description=str(rec.get("description") or ""),
            location=str(rec.get("location") or ""),
            posted_at=str(rec.get("posted_at") or ""),
            score=int(rec.get("trust_score") or 0),
            rule_score=int(rec.get("trust_score") or 0),
            decision=Decision.WATCH.value,
            reason=reason,
            experience=str(rec.get("experience") or ""),
            eligibility=Eligibility.ELIGIBLE.value,
            verification=Verification.OPEN.value,
            status=JobStatus.SCORED.value,
            notes=notes,
        )
    store.save(jobs)


# ---------------------------------------------------------------------------
# HTML section
# ---------------------------------------------------------------------------


SECTION_CSS = """
.li-badges{display:flex;flex-wrap:wrap;gap:6px;margin:2px 0 8px}
.tag.li-opening{background:rgba(11,87,208,.12);border-color:rgba(11,87,208,.35);color:var(--link,#0b57d0);font-weight:600}
.tag.li-search{background:rgba(16,185,129,.12);border-color:rgba(16,185,129,.35);color:var(--ok,#137333);font-weight:600}
.tag.li-easy{background:rgba(19,115,51,.12);border-color:rgba(19,115,51,.35);color:var(--ok,#137333);font-weight:600}
.tag.li-external{background:rgba(176,96,0,.10);border-color:rgba(176,96,0,.30);color:var(--warn,#b06000)}
.tag.li-trust{background:rgba(11,87,208,.06)}
.tag.li-ea-issue{background:rgba(179,38,30,.12);border-color:rgba(179,38,30,.35);color:#b3261e;font-weight:600}
.li-issue-box{border:1px solid rgba(179,38,30,.28);background:rgba(179,38,30,.06);border-radius:8px;padding:8px 10px;margin:6px 0;font-size:13px}
.li-issue-box strong{color:#b3261e}
@media (prefers-color-scheme:dark){
  .tag.li-ea-issue{color:#f28b82;border-color:rgba(242,139,130,.4);background:rgba(242,139,130,.14)}
  .li-issue-box{border-color:rgba(242,139,130,.35);background:rgba(242,139,130,.10)}
  .li-issue-box strong{color:#f28b82}
}
.li-section-note{font-size:13px}
.li-snippet{max-height:260px;overflow:auto}
""".strip()


def _mark_html(job_id: str, mark: str) -> str:
    opts = "".join(
        f"<label><input type='radio' name='m-{_e(job_id)}' value='{c}'"
        f"{' checked' if c == mark else ''}>{label}</label>"
        for c, label in CHOICES.items()
    )
    return f"<div class='mark' role='radiogroup' aria-label='Your status'>{opts}</div>"


def _mark_for(job_id: str, jobs: dict[str, Job] | None) -> str:
    if jobs and job_id in jobs:
        status = jobs[job_id].status
        for choice, status_value in (
            ("applied", JobStatus.APPLIED.value),
            ("referral", JobStatus.REFERRAL.value),
            ("not_interested", JobStatus.NOT_RELEVANT.value),
        ):
            if status == status_value:
                return choice
        return "unchecked"
    return ""


def _badges(rec: dict[str, Any]) -> str:
    badges = ["<span class='tag li-opening'>LinkedIn Opening</span>"]
    if rec.get("source") == "linkedin_search":
        badges.append("<span class='tag li-search'>LinkedIn Search</span>")
    if rec.get("easy_apply"):
        badges.append("<span class='tag li-easy'>Easy Apply</span>")
    else:
        badges.append("<span class='tag li-external'>External Apply</span>")
    trust = str(rec.get("trust") or "Verified Employer")
    trust_class = " li-trust"
    badges.append(f"<span class='tag{trust_class}'>{_e(trust)}</span>")
    if rec.get("work_mode"):
        badges.append(f"<span class='tag'>{_e(rec['work_mode'])}</span>")
    return f"<div class='li-badges'>{''.join(badges)}</div>"


def _company_line(rec: dict[str, Any]) -> str:
    bits = []
    if rec.get("company_url"):
        bits.append(f"<a href='{_e(rec['company_url'])}'>company page</a>")
    if rec.get("employee_count"):
        bits.append(f"{int(rec['employee_count']):,}+ employees")
    if rec.get("followers"):
        bits.append(f"{int(rec['followers']):,} followers")
    if rec.get("industry"):
        bits.append(_e(rec["industry"]))
    return " &middot; ".join(bits) or "not shown"


def _card_html(
    rec: dict[str, Any], index: int, jobs: dict[str, Job] | None, marks: dict[str, str] | None = None
) -> str:
    job_id = str(rec.get("job_id") or make_job_id(rec.get("company", ""), rec.get("title", ""), rec.get("url", "")))
    mark = _mark_for(job_id, jobs) or (marks or {}).get(job_id) or "unchecked"
    trust = str(rec.get("trust") or "Verified Employer")
    score = int(rec.get("trust_score") or 0)
    reasons = "; ".join(rec.get("trust_reasons") or []) or "matched the LinkedIn recommended feed"
    description = str(rec.get("description") or "").strip()
    posted = str(rec.get("posted") or "").strip()
    posted_at = str(rec.get("posted_at") or "").strip()
    posted_line = posted or (f"about {posted_at[:10]}" if posted_at else "not stated")
    application = "Easy Apply on LinkedIn" if rec.get("easy_apply") else "External company application"
    if rec.get("external_apply_url"):
        application += f" &middot; <a href='{_e(rec['external_apply_url'])}'>open external apply</a>"
    rows = [
        ("Trust", f"<span class='ok'>{_e(trust)}</span> ({score}/100) &mdash; {_e(reasons)}"),
        ("Application", application),
        ("Location", _e(rec.get("location") or "not stated") + (f" &middot; {_e(rec['work_mode'])}" if rec.get("work_mode") else "")),
        ("Posted", _e(posted_line) + (f" &middot; fetched {_e(_fmt_stamp(str(rec.get('fetched_at') or '')))}" if rec.get("fetched_at") else "")),
        ("Company", _company_line(rec)),
    ]
    if rec.get("applicants"):
        rows.append(("Applicants", _e(rec["applicants"])))
    if rec.get("experience"):
        rows.append(("Experience asked", _e(rec["experience"])))
    rows.append(("Job id", f"<code>{_e(job_id[:8])}</code> &middot; LinkedIn {_e(rec.get('li_job_id') or '-')}"))
    dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows)
    snippet = f"<details><summary>Job description snippet</summary><pre class='li-snippet'>{_e(description)}</pre></details>" if description else ""
    return (
        f"<div class='card' data-id='{_e(job_id)}' data-mark='{mark}' "
        f"data-li-job-id='{_e(rec.get('li_job_id') or '')}' "
        f"data-li-company='{_e(rec.get('company') or '')}' data-li-title='{_e(rec.get('title') or '')}'>"
        f"<h3>{index}. {_e(rec.get('company') or 'Company')}: {_e(rec.get('title') or 'Role')}</h3>"
        f"{_badges(rec)}{_mark_html(job_id, mark)}"
        f"<a class='apply' href='{_e(rec.get('canonical_url') or rec.get('url') or '')}'>Open LinkedIn job</a>"
        f"<dl>{dl}</dl>{snippet}</div>"
    )


def render_section(
    records: list[dict[str, Any]], jobs: dict[str, Job] | None = None, marks: dict[str, str] | None = None
) -> str:
    if not records:
        return ""
    ordered = sorted(
        records,
        key=lambda r: (str(r.get("fetched_at") or ""), int(r.get("trust_score") or 0)),
        reverse=True,
    )
    easy = sum(1 for r in ordered if r.get("easy_apply"))
    verified = sum(1 for r in ordered if str(r.get("trust") or "").lower() not in {"unverified employer", "suspicious"})
    newest = str(ordered[0].get("fetched_at") or "")
    stamp = _fmt_stamp(newest) if newest else "-"
    cards = "".join(_card_html(rec, i, jobs, marks) for i, rec in enumerate(ordered, 1))
    return (
        f"<section id='linkedin-opening' data-fetched-at='{_e(newest)}' aria-label='LinkedIn Recommended Openings'>"
        f"<h2>LinkedIn Recommended Openings <span class='tag li-opening'>LinkedIn Opening</span></h2>"
        f"<p class='muted li-section-note'>Fetched {_e(stamp)} &middot; {len(ordered)} kept openings &middot; "
        f"{easy} Easy Apply &middot; {verified} verified employers. "
        f"Filtered with <code>updater/blacklist.json</code> and <code>updater/trusted_companies.json</code>; "
        f"trust labels are heuristics, so confirm the role before applying.</p>"
        f"{cards}</section>"
    )


def _ensure_style(text: str) -> str:
    if STYLE_ID in text:
        if "li-ea-issue" not in text:
            text = re.sub(
                rf"<style id='{re.escape(STYLE_ID)}'>.*?</style>",
                f"<style id='{STYLE_ID}'>{SECTION_CSS}</style>",
                text,
                count=1,
                flags=re.S,
            )
        return text
    style = f"<style id='{STYLE_ID}'>{SECTION_CSS}</style>"
    if "</head>" in text:
        return text.replace("</head>", f"{style}</head>", 1)
    return style + text


def _strip_block(text: str, start_marker: str, end_marker: str) -> str:
    return re.sub(
        re.escape(start_marker) + r".*?" + re.escape(end_marker) + r"\r?\n?",
        "",
        text,
        flags=re.S,
    )


def _inject_block_into_html(text: str, start_marker: str, end_marker: str, section: str) -> str:
    text = _strip_block(text, start_marker, end_marker)
    if section:
        block = f"{start_marker}\n{section}\n{end_marker}"
        anchor_m = re.search(r"<h2(?:\s+id=['\"]new-today['\"])?>New today: verified open</h2>", text)
        if anchor_m:
            idx = anchor_m.start()
            text = text[:idx] + block + "\n" + text[idx:]
        elif "<section class='tab' id='tab-jobs'>" in text:
            text = text.replace("<section class='tab' id='tab-jobs'>", f"<section class='tab' id='tab-jobs'>\n{block}", 1)
        elif "</body>" in text:
            text = text.replace("</body>", f"{block}\n</body>", 1)
    return _ensure_style(text)


def inject_section_into_html(text: str, section: str) -> str:
    return _inject_block_into_html(text, SECTION_START, SECTION_END, section)


def _issue_kind_label(kind: str) -> str:
    return {
        "needs_you": "Missing Answer / Input Needed",
        "needs_review": "Needs Review",
        "review_paused": "Paused Before Submit",
        "couldnt": "Easy Apply Blocked / Failed",
        "scan_error": "Skipped — Error During Scan",
    }.get(kind, "Easy Apply Needs Attention")


def _ea_issue_card_html(
    rec: dict[str, Any], index: int, jobs: dict[str, Job] | None, marks: dict[str, str] | None = None
) -> str:
    job_id = str(rec.get("job_id") or make_job_id(rec.get("company", ""), rec.get("title", ""), rec.get("url", "")))
    mark = _mark_for(job_id, jobs) or (marks or {}).get(job_id) or "unchecked"
    kind = str(rec.get("issue_kind") or "couldnt")
    kind_label = _issue_kind_label(kind)
    is_scan_err = kind == "scan_error"
    reason = str(rec.get("reason") or ("Skipped after an error during scan" if is_scan_err else "Easy Apply could not complete automatically")).strip()
    unanswered = [str(x).strip() for x in (rec.get("unanswered") or []) if str(x).strip()]
    val_errors = [str(x).strip() for x in (rec.get("validation_errors") or []) if str(x).strip()]
    step = str(rec.get("step") or "").strip()
    description = str(rec.get("description") or "").strip()
    posted = str(rec.get("posted") or "").strip() or "not stated"
    attempted = _fmt_stamp(str(rec.get("attempt_at") or rec.get("fetched_at") or ""))
    url = str(rec.get("canonical_url") or rec.get("url") or "")

    badges = [
        f"<span class='tag li-ea-issue'>{'Skipped (Error)' if is_scan_err else 'Easy Apply Issue'}</span>",
        f"<span class='tag'>{_e(kind_label)}</span>",
    ]
    if step:
        badges.append(f"<span class='tag'>{_e(step)}</span>")
    if rec.get("work_mode"):
        badges.append(f"<span class='tag'>{_e(rec['work_mode'])}</span>")
    badges_html = f"<div class='li-badges'>{''.join(badges)}</div>"

    issue_bits = [f"<div><strong>{'Error' if is_scan_err else 'Issue'}:</strong> {_e(reason)}</div>"]
    if unanswered:
        issue_bits.append(f"<div><strong>Unanswered / blocked fields:</strong> {_e('; '.join(unanswered))}</div>")
    if val_errors:
        issue_bits.append(f"<div><strong>Form errors:</strong> {_e('; '.join(val_errors))}</div>")
    issue_box = f"<div class='li-issue-box'>{''.join(issue_bits)}</div>"

    action_text = (
        "Skipped automatically after an error; open the LinkedIn link to inspect or apply manually"
        if is_scan_err
        else "Open LinkedIn link and complete Easy Apply manually, then tick Applied"
    )
    rows = [
        ("Action needed", action_text),
        ("Location", _e(rec.get("location") or "not stated")),
        ("Attempted", _e(attempted) + (f" &middot; posted {_e(posted)}" if posted else "")),
    ]
    if rec.get("experience"):
        rows.append(("Experience asked", _e(rec["experience"])))
    if rec.get("matched_skills"):
        skills = ", ".join(rec["matched_skills"]) if isinstance(rec["matched_skills"], list) else str(rec["matched_skills"])
        if skills.strip():
            rows.append(("Matched skills", _e(skills)))
    if rec.get("resume"):
        rows.append(("Resume used", _e(Path(str(rec["resume"])).name)))
    rows.append(("Job id", f"<code>{_e(job_id[:8])}</code> &middot; LinkedIn {_e(rec.get('li_job_id') or '-')}"))
    dl = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in rows)
    snippet = f"<details><summary>Job description snippet</summary><pre class='li-snippet'>{_e(description)}</pre></details>" if description else ""
    btn_label = "Open LinkedIn job" if is_scan_err else "Open LinkedIn Easy Apply job"
    return (
        f"<div class='card' data-id='{_e(job_id)}' data-mark='{mark}' "
        f"data-li-job-id='{_e(rec.get('li_job_id') or '')}' "
        f"data-li-company='{_e(rec.get('company') or '')}' data-li-title='{_e(rec.get('title') or '')}'>"
        f"<h3>{index}. {_e(rec.get('company') or 'Company')}: {_e(rec.get('title') or 'Role')}</h3>"
        f"{badges_html}{_mark_html(job_id, mark)}{issue_box}"
        f"<a class='apply' href='{_e(url)}'>{btn_label}</a>"
        f"<dl>{dl}</dl>{snippet}</div>"
    )


def render_easy_apply_issues_section(
    records: list[dict[str, Any]], jobs: dict[str, Job] | None = None, marks: dict[str, str] | None = None
) -> str:
    if not records:
        return ""
    ordered = sorted(
        records,
        key=lambda r: str(r.get("attempt_at") or r.get("fetched_at") or ""),
        reverse=True,
    )
    newest = str(ordered[0].get("attempt_at") or ordered[0].get("fetched_at") or "")
    stamp = _fmt_stamp(newest) if newest else "-"
    cards = "".join(_ea_issue_card_html(rec, i, jobs, marks) for i, rec in enumerate(ordered, 1))
    return (
        f"<section id='linkedin-easy-apply-issues' data-fetched-at='{_e(newest)}' aria-label='LinkedIn Easy Apply Needs Manual Action'>"
        f"<h2>LinkedIn Easy Apply &mdash; Needs Manual Action <span class='tag li-ea-issue'>Easy Apply Issue</span></h2>"
        f"<p class='muted li-section-note'>Last attempt {_e(stamp)} &middot; {len(ordered)} job(s) could not be completed automatically or were skipped after an error. "
        f"Review the exact reason below each role, open the link to finish manually, then tick <b>Applied</b>.</p>"
        f"{cards}</section>"
    )


def _render_easy_apply_issues_markdown(records: list[dict[str, Any]]) -> str:
    if not records:
        return ""
    ordered = sorted(records, key=lambda r: str(r.get("attempt_at") or r.get("fetched_at") or ""), reverse=True)
    lines = [
        EA_SECTION_START,
        "## LinkedIn Easy Apply - Needs Manual Action",
        "",
        f"{len(ordered)} LinkedIn job(s) could not be completed automatically or were skipped after an error. Open the link and apply manually:",
        "",
    ]
    for i, rec in enumerate(ordered, 1):
        job_id = str(rec.get("job_id") or "")
        url = str(rec.get("canonical_url") or rec.get("url") or "")
        reason = str(rec.get("reason") or "Easy Apply could not complete").strip()
        lines.append(f"### {i}. {rec.get('company') or 'Company'}: {rec.get('title') or 'Role'}")
        lines.append("")
        lines.append(f"- **Link:** {url}")
        lines.append(f"- **Issue:** {reason}")
        if rec.get("unanswered"):
            lines.append(f"- **Unanswered fields:** {'; '.join(str(x) for x in rec['unanswered'])}")
        if rec.get("validation_errors"):
            lines.append(f"- **Form errors:** {'; '.join(str(x) for x in rec['validation_errors'])}")
        lines.append(f"- **Location:** {rec.get('location') or 'not stated'}")
        lines.append(f"- **Job id:** `{job_id[:8]}`")
        lines.append("")
    lines.append(EA_SECTION_END)
    return "\n".join(lines)


def _render_recommended_markdown(records: list[dict[str, Any]]) -> str:
    if not records:
        return ""
    ordered = sorted(
        records,
        key=lambda r: (str(r.get("fetched_at") or ""), int(r.get("trust_score") or 0)),
        reverse=True,
    )
    lines = [
        SECTION_START,
        "## LinkedIn Recommended Openings",
        "",
        f"{len(ordered)} LinkedIn job(s) saved from Search / Recommended:",
        "",
    ]
    for i, rec in enumerate(ordered, 1):
        url = str(rec.get("canonical_url") or rec.get("url") or "")
        ext = str(rec.get("external_apply_url") or "")
        lines.append(f"### {i}. {rec.get('company') or 'Company'}: {rec.get('title') or 'Role'}")
        lines.append("")
        lines.append(f"- **LinkedIn:** {url}")
        if ext:
            lines.append(f"- **External Apply:** {ext}")
        lines.append(f"- **Trust:** {rec.get('trust') or 'Verified Employer'} ({int(rec.get('trust_score') or 0)}/100)")
        lines.append(f"- **Location:** {rec.get('location') or 'not stated'}")
        lines.append("")
    lines.append(SECTION_END)
    return "\n".join(lines)


def _filter_active_ea_issues(
    issues: list[dict[str, Any]], jobs: dict[str, Job] | None
) -> list[dict[str, Any]]:
    if not issues:
        return []
    acted_li_ids: set[str] = set()
    acted_job_ids: set[str] = set()
    if jobs:
        for jid, j in jobs.items():
            if j.status in ACTED:
                acted_job_ids.add(jid)
                li = extract_li_job_id(j.job_url or "")
                if li:
                    acted_li_ids.add(li)
    active = []
    for rec in issues:
        jid = str(rec.get("job_id") or "")
        li = str(rec.get("li_job_id") or "")
        if jid in acted_job_ids or (li and li in acted_li_ids):
            continue
        active.append(rec)
    return active


def _update_marks_bar_counts(text: str) -> str:
    mark_count_rx = re.compile(r"<(?:div class='card'|tr) data-id='[^']+' data-mark='([^']+)'")
    counts = {"unchecked": 0, "applied": 0, "referral": 0, "not_interested": 0}
    for cm in mark_count_rx.finditer(text):
        key = cm.group(1)
        if key in counts:
            counts[key] += 1
    for k, v in counts.items():
        text = re.sub(rf"(<b data-count='{k}'>)\d+(</b>)", rf"\g<1>{v}\g<2>", text)
    return text


def _build_minimal_report_shell(day: str) -> str:
    try:
        from core.report import CSS, TAB_CSS, TAB_NAV, TAB_JS, MARK_JS, _marks_bar, applied_html
        from core.marks import PORT, token as load_ticks_token
        from applying.forms import ApplicationLog, report_data
        all_jobs = CsvStore(JOBS_CSV).load() if JOBS_CSV.exists() else {}
        log = ApplicationLog(DATA_DIR / "applications.jsonl")
        applied = report_data(all_jobs, log)
        ticks_key = load_ticks_token(DATA_DIR)
        gen = now_utc().strftime("%Y-%m-%dT%H:%M:%SZ")
        mark_js = MARK_JS % {"port": PORT, "key": json.dumps(ticks_key), "gen": json.dumps(gen), "labels": json.dumps(CHOICES)}
        return "\n".join([
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>",
            "<meta name='viewport' content='width=device-width,initial-scale=1'>",
            "<base target='_blank'>",
            f"<title>Job report {_e(day)}</title><style>{CSS}</style></head><body>",
            f"<h1>Job report, {_e(day)}</h1>",
            TAB_CSS, TAB_NAV, "<section class='tab' id='tab-jobs'>",
            f"<p class='muted'>Updated {_e(ist_stamp())} via LinkedIn extension.</p>",
            _marks_bar([]),
            "<h2 id='new-today'>New today: verified open</h2>",
            "<p>Run <code>.\\jobhunt.bat run</code> to also fetch non-LinkedIn company boards.</p>",
            "</section>", applied_html(applied), TAB_JS, mark_js, "</body></html>",
        ])
    except Exception:
        return (
            "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
            f"<title>Job report {_e(day)}</title></head><body>"
            f"<h1>Job report, {_e(day)}</h1>"
            "<section class='tab' id='tab-jobs'><h2>New today: verified open</h2>"
            "</section></body></html>"
        )


def _prune_backups(limit: int = 40) -> None:
    try:
        files = sorted(BACKUP_DIR.glob("*.bak"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[limit:]:
            old.unlink(missing_ok=True)
    except Exception:
        pass


def _backup_report(path: Path) -> Path | None:
    if not path.exists():
        return None
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_utc().strftime("%Y%m%d-%H%M%S")
    dest = BACKUP_DIR / f"{path.stem}-{stamp}{path.suffix}.bak"
    try:
        shutil.copy2(path, dest)
        _prune_backups()
        return dest
    except Exception:
        return None


def _inject_markdown_sections(md_path: Path, ea_md: str, rec_md: str) -> bool:
    if not md_path.exists():
        return False
    try:
        text = md_path.read_text(encoding="utf-8")
    except Exception:
        return False
    updated = _strip_block(_strip_block(text, EA_SECTION_START, EA_SECTION_END), SECTION_START, SECTION_END)
    combined = "\n\n".join(s for s in (ea_md, rec_md) if s)
    if combined:
        anchor = "## New today: verified open"
        if anchor in updated:
            updated = updated.replace(anchor, f"{combined}\n\n{anchor}", 1)
        else:
            updated = updated.rstrip() + "\n\n" + combined + "\n"
    if updated == text:
        return False
    tmp = md_path.with_suffix(".md.tmp")
    tmp.write_text(updated, encoding="utf-8")
    tmp.replace(md_path)
    return True


def inject_saved_into_reports(
    out_dir: Path | None = None, jobs: dict[str, Job] | None = None
) -> list[Path]:
    out_dir = Path(out_dir or DRAFTS_DIR)
    if jobs is None and JOBS_CSV.exists():
        try:
            jobs = CsvStore(JOBS_CSV).load()
        except Exception:
            jobs = None
    store = _load_store()
    records = store.get("jobs", [])
    ea_store = _load_ea_issues_store()
    ea_issues = _filter_active_ea_issues(ea_store.get("jobs", []), jobs)
    changed: list[Path] = []
    day = ist_date()
    latest = out_dir / "REPORT-latest.html"
    today = out_dir / f"REPORT-{day}.html"
    latest_md = out_dir / "REPORT-latest.md"
    today_md = out_dir / f"REPORT-{day}.md"

    has_any = bool(records or ea_issues)
    if has_any and not latest.exists():
        out_dir.mkdir(parents=True, exist_ok=True)
        if today.exists():
            latest.write_text(today.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            latest.write_text(_build_minimal_report_shell(day), encoding="utf-8")
    if has_any and not latest_md.exists():
        out_dir.mkdir(parents=True, exist_ok=True)
        if today_md.exists():
            latest_md.write_text(today_md.read_text(encoding="utf-8"), encoding="utf-8")
        else:
            latest_md.write_text(f"# Job report, {day}\n\n## New today: verified open\n\n", encoding="utf-8")

    for path in (latest, today):
        if not path.exists():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except Exception:
            continue
        marks = dict(re.findall(r"data-id='([^']+)' data-mark='([^']+)'", text))
        ea_section = render_easy_apply_issues_section(ea_issues, jobs=jobs, marks=marks) if ea_issues else ""
        rec_section = render_section(records, jobs=jobs, marks=marks) if records else ""
        new_text = _inject_block_into_html(text, SECTION_START, SECTION_END, rec_section)
        new_text = _inject_block_into_html(new_text, EA_SECTION_START, EA_SECTION_END, ea_section)
        new_text = _update_marks_bar_counts(new_text)
        if new_text == text:
            continue
        _backup_report(path)
        tmp = path.with_suffix(".html.tmp")
        tmp.write_text(new_text, encoding="utf-8")
        tmp.replace(path)
        changed.append(path)

    ea_md = _render_easy_apply_issues_markdown(ea_issues)
    rec_md = _render_recommended_markdown(records)
    for md_path in (latest_md, today_md):
        if _inject_markdown_sections(md_path, ea_md, rec_md):
            changed.append(md_path)
    return changed


def resolve_easy_apply_issue(job_id: str = "", li_job_id: str = "", url: str = "") -> bool:
    """Remove an Easy Apply issue once the job has been successfully applied."""
    li = str(li_job_id or extract_li_job_id(url) or "").strip()
    with _STORE_LOCK:
        store = _load_ea_issues_store()
        before = len(store["jobs"])
        store["jobs"] = [
            rec for rec in store["jobs"]
            if not (
                (job_id and rec.get("job_id") == job_id)
                or (li and str(rec.get("li_job_id") or "") == li)
            )
        ]
        if len(store["jobs"]) != before:
            _save_ea_issues_store(store)
            return True
    return False


def _applications_log_path() -> Path:
    if APPLICATIONS_FILE != _DEFAULT_APPLICATIONS_FILE:
        return APPLICATIONS_FILE
    return DATA_DIR / "applications.jsonl"


def _norm_url_base(u: str) -> str:
    return (u or "").strip().split("#")[0].split("?")[0].rstrip("/").lower()


def _find_existing_csv_job_id(
    all_jobs: dict[str, Job],
    *,
    req_job_id: str = "",
    li_id: str = "",
    url: str = "",
    raw_url: str = "",
) -> str:
    if req_job_id and req_job_id in all_jobs:
        return req_job_id
    target_urls = {u for u in (_norm_url_base(url), _norm_url_base(raw_url)) if u}
    if li_id:
        canon = _norm_url_base(canonical_url(li_id))
        if canon:
            target_urls.add(canon)
    for existing_id, existing_job in all_jobs.items():
        existing_url = (existing_job.job_url or "").strip()
        if not existing_url:
            continue
        existing_li = extract_li_job_id(existing_url)
        if li_id and existing_li == li_id:
            return existing_id
        existing_norm = _norm_url_base(existing_url)
        if existing_norm and existing_norm in target_urls:
            return existing_id
        if existing_li:
            existing_canon = _norm_url_base(canonical_url(existing_li))
            if existing_canon and existing_canon in target_urls:
                return existing_id
    return ""


def record_easy_apply_issue(
    payload: dict[str, Any], *, write_csv: bool = True, inject: bool = True
) -> dict[str, Any]:
    """Persist an Easy Apply attempt that could not complete automatically and
    inject it under the separate Needs Manual Action heading in report.html."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")

    title = _WS.sub(" ", str(payload.get("title") or payload.get("role") or "Role")).strip()[:300]
    company = _WS.sub(" ", str(payload.get("company") or "Company")).strip()[:200]
    location = _WS.sub(" ", str(payload.get("location") or "")).strip()[:250] or "India"
    work_mode = _WS.sub(" ", str(payload.get("work_mode") or "")).strip()[:40]
    raw_url = str(payload.get("url") or payload.get("jobUrl") or "").strip()
    li_id = extract_li_job_id(str(payload.get("jobId") or payload.get("li_job_id") or raw_url))
    url = canonical_url(li_id) or _safe_url(raw_url)
    description = str(payload.get("description") or "").strip()[:30000]
    posted = _WS.sub(" ", str(payload.get("posted") or ""))[:120]
    fetched_at = str(payload.get("fetched_at") or now_utc().isoformat(timespec="seconds"))
    attempt_at = str(payload.get("attempt_at") or now_utc().isoformat(timespec="seconds"))
    experience = _WS.sub(" ", str(payload.get("experience") or payload.get("experienceVerdict") or "")).strip()[:80]
    unanswered = [str(x).strip() for x in (payload.get("unanswered") or []) if str(x).strip()]
    val_errors = [str(x).strip() for x in (payload.get("validation_errors") or payload.get("errors") or []) if str(x).strip()]
    step = _WS.sub(" ", str(payload.get("step") or "")).strip()[:60]
    resume = str(payload.get("resume") or "").strip()
    matched_skills = payload.get("matchedSkills") or payload.get("matched_skills") or []
    reason = _WS.sub(" ", str(payload.get("reason") or "")).strip()[:400]
    raw_kind = str(payload.get("issue_kind") or payload.get("status") or "").strip().lower()
    if raw_kind in ("review_ready", "review_paused") or "auto-submit" in reason.lower():
        issue_kind = "review_paused"
    elif raw_kind == "scan_error":
        issue_kind = "scan_error"
    elif raw_kind == "needs_review":
        issue_kind = "needs_review"
    elif unanswered or raw_kind == "needs_you":
        issue_kind = "needs_you"
    else:
        issue_kind = "couldnt"
    if not reason:
        if unanswered:
            reason = f"Missing required answer(s): {', '.join(unanswered[:4])}"
        elif val_errors:
            reason = f"Validation error: {'; '.join(val_errors[:2])}"
        elif issue_kind == "scan_error":
            reason = "Skipped automatically after an error during scan"
        elif issue_kind == "needs_review":
            reason = "Easy Apply job flagged for manual review"
        else:
            reason = "Easy Apply could not complete automatically"

    req_job_id = str(payload.get("job_id") or "").strip()
    default_job_id = make_job_id(company, title, url)

    with _STORE_LOCK:
        cfg = load_config()
        csv_store = CsvStore(JOBS_CSV)
        all_jobs = csv_store.load() if JOBS_CSV.exists() else {}
        matched_csv_id = _find_existing_csv_job_id(
            all_jobs,
            req_job_id=req_job_id,
            li_id=li_id,
            url=url,
            raw_url=raw_url,
        )
        job_id = matched_csv_id or default_job_id

        record = {
            "job_id": job_id,
            "li_job_id": li_id,
            "company": company,
            "title": title,
            "location": location,
            "work_mode": work_mode,
            "url": url,
            "canonical_url": url,
            "posted": posted,
            "fetched_at": fetched_at,
            "attempt_at": attempt_at,
            "issue_kind": issue_kind,
            "reason": reason,
            "unanswered": unanswered,
            "validation_errors": val_errors,
            "step": step,
            "resume": resume,
            "experience": experience,
            "matched_skills": matched_skills,
            "description": description,
        }

        store = _load_ea_issues_store()
        _prune_store(store, int(cfg["settings"].get("keep_days", 90)))
        idx = next(
            (
                i for i, existing in enumerate(store["jobs"])
                if (li_id and str(existing.get("li_job_id") or "") == li_id) or existing.get("job_id") == job_id
            ),
            -1,
        )
        if idx >= 0:
            if len(str(store["jobs"][idx].get("description") or "")) > len(description):
                record["description"] = store["jobs"][idx]["description"]
            store["jobs"][idx] = record
        else:
            store["jobs"].append(record)
        _save_ea_issues_store(store)

        if write_csv:
            prior = all_jobs.get(job_id)
            skills_str = ", ".join(str(s) for s in matched_skills if s) if isinstance(matched_skills, list) else str(matched_skills)
            note_txt = f"[{issue_kind}] {reason}"[:400]
            if prior is not None:
                prior.company = company or prior.company
                prior.role = title or prior.role
                prior.job_url = url or prior.job_url
                if len(description) > len(prior.description or ""):
                    prior.description = description
                prior.location = location or prior.location
                prior.reason = f"Easy Apply issue: {reason}"[:240]
                if prior.status not in USER_SET:
                    prior.status = JobStatus.SCORED.value
                prior.verification = Verification.OPEN.value
                prior.decision = Decision.APPLY.value
                prior.notes = note_txt
                prior.touch()
                target_job = prior
            else:
                target_job = Job(
                    job_id=job_id,
                    company=company,
                    role=title,
                    source="linkedin",
                    job_url=url,
                    location=location,
                    description=description,
                    score=80,
                    rule_score=80,
                    decision=Decision.APPLY.value,
                    reason=f"Easy Apply issue: {reason}"[:240],
                    matched_skills=skills_str,
                    experience=experience or "0-1 yrs / Entry Level",
                    eligibility=Eligibility.ELIGIBLE.value,
                    verification=Verification.OPEN.value,
                    status=JobStatus.SCORED.value,
                    notes=note_txt,
                )
                all_jobs[job_id] = target_job
            csv_store.save(all_jobs)

            try:
                from applying.forms import COULDNT, NEEDS_YOU, ApplicationLog

                app_res = NEEDS_YOU if issue_kind in ("needs_you", "needs_review", "review_paused") else COULDNT
                ApplicationLog(_applications_log_path()).add(
                    target_job,
                    result=app_res,
                    reason=reason,
                    how="",
                    unanswered=unanswered,
                    resume=resume,
                )
            except Exception:
                pass

        changed = inject_saved_into_reports(DRAFTS_DIR, jobs=all_jobs if write_csv else None) if inject else []

    return {
        "saved": True,
        "job_id": job_id,
        "li_job_id": li_id,
        "issue_kind": issue_kind,
        "reason": reason,
        "reports_changed": [str(p) for p in changed],
    }


# ---------------------------------------------------------------------------
# Sync
# ---------------------------------------------------------------------------


def sync_payload(
    payload: dict[str, Any], *, write_csv: bool = True, inject: bool = True, dry_run: bool = False
) -> dict[str, Any]:
    """Filter, dedupe, persist and inject a batch from the extension."""
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    raw_jobs = payload.get("jobs")
    if not isinstance(raw_jobs, list):
        raise ValueError("payload.jobs must be a list")
    truncated = False
    if len(raw_jobs) > MAX_PAYLOAD_RECORDS:
        truncated = True
        raw_jobs = raw_jobs[:MAX_PAYLOAD_RECORDS]
    fetched_at = str(payload.get("fetched_at") or now_utc().isoformat(timespec="seconds"))
    cfg = load_config()

    with _STORE_LOCK:
        store = _load_store()
        _prune_store(store, int(cfg["settings"].get("keep_days", 90)))
        existing = _existing_index(store)
        results: list[dict[str, Any]] = []
        added_records: list[dict[str, Any]] = []
        updated_records: list[dict[str, Any]] = []
        counts = {"added": 0, "duplicates": 0, "rejected": 0, "kept": 0, "easy_apply": 0}

        for raw in raw_jobs:
            if not isinstance(raw, dict):
                counts["rejected"] += 1
                results.append({"status": "rejected", "reason": "not an object"})
                continue
            raw = dict(raw)
            raw.setdefault("fetched_at", fetched_at)
            try:
                ev = evaluate_job(raw, cfg)
            except Exception as exc:  # noqa: BLE001 - one bad card must not kill the batch
                counts["rejected"] += 1
                results.append({"status": "rejected", "reason": f"invalid card: {exc}"})
                continue

            if ev["verdict"] == "reject":
                counts["rejected"] += 1
                results.append(
                    {
                        "status": "rejected",
                        "company": ev["company"],
                        "title": ev["title"],
                        "trust": ev["trust"],
                        "reasons": ev["reject_reasons"] or ev["red_flags"],
                    }
                )
                continue

            li_id = str(ev.get("li_job_id") or "")
            # Match by stable vacancy identifier (LinkedIn job id / URL-derived id).
            # Employer + title alone is insufficient: two different requisitions can
            # share a company and title.
            duplicate = bool(li_id and li_id in existing["by_li"])
            if duplicate:
                counts["duplicates"] += 1
                counts["kept"] += 1
                rec = existing["store_by_li"].get(li_id)
                if rec is not None:
                    _update_store_record(rec, ev)
                    updated_records.append(rec)
                else:
                    # Duplicate against jobs.csv or an earlier store record, but no
                    # store entry yet. Create one so the LinkedIn Search badge and
                    # source are preserved on the existing report entry, without
                    # counting it as a new addition.
                    job_id = make_job_id(ev["company"], ev["title"], ev["canonical_url"])
                    rec = {
                        **ev,
                        "job_id": job_id,
                        "verdict": "keep",
                        "synced_at": now_utc().isoformat(timespec="seconds"),
                    }
                    store["jobs"].append(rec)
                    existing["store_by_li"][li_id] = rec
                    updated_records.append(rec)
                results.append(
                    {
                        "status": "duplicate",
                        "company": ev["company"],
                        "title": ev["title"],
                        "job_id": str((rec or {}).get("job_id") or ""),
                        "trust": ev["trust"],
                    }
                )
                continue

            job_id = make_job_id(ev["company"], ev["title"], ev["canonical_url"])
            record = {
                **ev,
                "job_id": job_id,
                "verdict": "keep",
                "synced_at": now_utc().isoformat(timespec="seconds"),
            }
            store["jobs"].append(record)
            added_records.append(record)
            counts["added"] += 1
            counts["kept"] += 1
            if ev.get("easy_apply"):
                counts["easy_apply"] += 1
            if li_id:
                existing["by_li"].add(li_id)
                existing["store_by_li"][li_id] = record
            results.append(
                {
                    "status": "added",
                    "company": ev["company"],
                    "title": ev["title"],
                    "job_id": job_id,
                    "trust": ev["trust"],
                    "trust_score": ev["trust_score"],
                    "easy_apply": bool(ev.get("easy_apply")),
                }
            )

        if not dry_run:
            _save_store(store)
            if write_csv and (added_records or updated_records):
                _upsert_jobs_csv(added_records + updated_records)
            changed = inject_saved_into_reports(DRAFTS_DIR) if inject else []
        else:
            changed = []

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "added": counts["added"],
        "duplicates": counts["duplicates"],
        "rejected": counts["rejected"],
        "kept": counts["kept"],
        "easy_apply": counts["easy_apply"],
        "truncated": truncated,
        "truncated_count": max(0, len(payload.get("jobs", [])) - MAX_PAYLOAD_RECORDS) if truncated else 0,
        "total_in_store": len(store["jobs"]),
        "results": results,
        "report_path": str(DRAFTS_DIR / "REPORT-latest.html"),
        "store_path": str(STORE_FILE),
        "reports_changed": [str(p) for p in changed],
        "backup_dir": str(BACKUP_DIR),
    }


def check_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Dry-run one card for the popup's live counters."""
    raw = payload.get("job") if isinstance(payload.get("job"), dict) else payload
    if not isinstance(raw, dict):
        raise ValueError("job must be an object")
    cfg = load_config()
    if payload.get("fast"):
        cfg = {**cfg, "settings": {**cfg["settings"], "llm_verify_ambiguous": False}}
    ev = evaluate_job(raw, cfg)
    hard_reject = ev["verdict"] == "reject" and bool(
        ev.get("red_flags")
        or any(
            marker in reason.lower()
            for reason in (ev.get("reject_reasons") or [])
            for marker in ("blacklisted", "training", "red flag", "e-learning", "education")
        )
    )
    return {"ok": True, "job": ev, "hard_reject": hard_reject}


# ---------------------------------------------------------------------------
# HTTP receiver (standalone fallback on 8766)
# ---------------------------------------------------------------------------


_CAPABILITIES = ["easy_apply_outcome", "recommended", "check", "settings", "scan_error"]


def _save_job_standalone(opp: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(opp, dict):
        raise ValueError("payload must be a JSON object")
    company = _WS.sub(" ", str(opp.get("company") or "Company")).strip()[:200]
    role = _WS.sub(" ", str(opp.get("title") or opp.get("role") or "Role")).strip()[:300]
    raw_url = str(opp.get("url") or opp.get("jobUrl") or "").strip()
    raw_li = str(opp.get("jobId") or opp.get("li_job_id") or "").strip()
    if not raw_li and str(opp.get("id") or "").startswith("li-"):
        raw_li = str(opp.get("id") or "")[3:]
    li_id = extract_li_job_id(raw_url) or (raw_li if re.fullmatch(r"\d{6,}", raw_li) else "")
    url = canonical_url(li_id) or _safe_url(raw_url)
    location = _WS.sub(" ", str(opp.get("location") or "")).strip()[:250] or "India"
    is_special = bool(opp.get("specialMention", False))
    is_applied = bool(opp.get("applied")) or str(opp.get("status") or "").upper() == "APPLIED"
    matched_skills = opp.get("matchedSkills") or opp.get("matched_skills") or []
    skills_str = ", ".join(str(s) for s in matched_skills if s) if isinstance(matched_skills, list) else str(matched_skills)
    try:
        match_score = int(str(opp.get("matchScore") or (92 if is_special else 75)).rstrip("%"))
    except ValueError:
        match_score = 92 if is_special else 75

    if is_special:
        reason = f"⭐ SPECIAL MENTION (LinkedIn Top Match {match_score}%): {skills_str or 'Matches profile'}"
        notes = "⭐ SPECIAL MENTION — High-match opportunity saved from LinkedIn"
    elif opp.get("easyApply"):
        reason = "LinkedIn Easy Apply"
        notes = "LinkedIn Easy Apply via Autopilot Extension"
    else:
        reason = "Discovered via LinkedIn Search"
        notes = "LinkedIn External Apply via Autopilot Extension"

    with _STORE_LOCK:
        csv_store = CsvStore(JOBS_CSV)
        existing_all = csv_store.load() if JOBS_CSV.exists() else {}
        req_job_id = str(opp.get("job_id") or "").strip()
        matched_id = _find_existing_csv_job_id(
            existing_all,
            req_job_id=req_job_id,
            li_id=li_id,
            url=url,
            raw_url=raw_url,
        )
        job_id = matched_id or make_job_id(company, role, url)
        job = Job(
            job_id=job_id,
            company=company,
            role=role,
            source="linkedin",
            job_url=url,
            location=location,
            description=str(opp.get("description") or "").strip(),
            score=match_score,
            rule_score=match_score,
            decision=Decision.APPLY.value,
            reason=reason,
            matched_skills=skills_str,
            experience=str(opp.get("experience") or opp.get("experienceVerdict") or "0-1 yrs / Entry Level"),
            eligibility=Eligibility.ELIGIBLE.value,
            verification=Verification.OPEN.value,
            status=JobStatus.APPLIED.value if is_applied else JobStatus.SCORED.value,
            notes=notes,
        )
        all_jobs, new_count, dupe_count = csv_store.upsert([job])
        stored = all_jobs[job_id]
        if dupe_count and is_applied:
            stored.status = JobStatus.APPLIED.value
            stored.touch()
        if dupe_count and is_special:
            stored.reason = reason
            stored.notes = notes
            stored.score = max(stored.score, match_score)
            stored.decision = Decision.APPLY.value
            stored.touch()
        csv_store.save(all_jobs)

        if is_applied:
            resolve_easy_apply_issue(job_id=job_id, li_job_id=li_id, url=url)
            try:
                from applying.forms import APPLIED, ApplicationLog, report_data
                from core.marks import record as record_mark
                from core.report import refresh_applied

                log = ApplicationLog(_applications_log_path())
                latest = log.latest()
                if job_id not in latest or latest[job_id].get("result") != APPLIED:
                    log.add(
                        stored,
                        result=APPLIED,
                        reason="",
                        how="LinkedIn Easy Apply (Autopilot Extension, confirmed submission)",
                    )
                    record_mark(DATA_DIR, job_id, JobStatus.APPLIED.value, "linkedin extension")
                if DRAFTS_DIR.exists():
                    refresh_applied(DRAFTS_DIR, report_data(all_jobs, log))
            except Exception:
                pass

    return {
        "saved": True,
        "job_id": job_id,
        "li_job_id": li_id,
        "new": new_count > 0,
        "special_mention": is_special,
        "applied": is_applied,
        "total_jobs": len(all_jobs),
    }


def _handle_easy_apply_outcome_standalone(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("payload must be a JSON object")
    is_applied = bool(payload.get("applied")) or str(payload.get("status") or "").upper() == "APPLIED"
    if is_applied:
        res = _save_job_standalone({**payload, "easyApply": True, "status": "APPLIED"})
        return {**res, "outcome": "applied"}
    res = record_easy_apply_issue(payload, write_csv=True, inject=True)
    return {**res, "outcome": "issue", "applied": False}


class Handler(BaseHTTPRequestHandler):
    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _json(self, code: int, data: dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _html(self, code: int, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/health", "/api/status"):
            store = _load_store()
            self._json(200, {
                "status": "online",
                "ready": True,
                "source": SOURCE,
                "stored": len(store["jobs"]),
                "capabilities": list(_CAPABILITIES),
            })
            return
        if path == "/api/linkedin/providers":
            try:
                from updater import llm_verify

                self._json(200, {"providers": llm_verify.provider_status()})
            except Exception as exc:  # noqa: BLE001
                self._json(200, {"providers": [], "error": str(exc)})
            return
        if path == "/api/linkedin/settings":
            self._json(200, {"settings": load_settings()})
            return
        if path == "/report":
            report = DRAFTS_DIR / "REPORT-latest.html"
            if not report.exists():
                self._json(404, {"error": "report not found"})
                return
            self._html(200, report.read_bytes())
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len or 0)
        except ValueError:
            self._json(400, {"error": "invalid Content-Length"})
            return
        if length < 0:
            self._json(400, {"error": "invalid Content-Length"})
            return
        if length > 2_000_000:
            self._json(413, {"error": "payload too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except Exception as exc:  # noqa: BLE001
            self._json(400, {"error": f"invalid JSON: {exc}"})
            return
        try:
            if path == "/api/linkedin/check":
                self._json(200, check_payload(payload))
                return
            if path in ("/api/linkedin/recommended", "/api/linkedin/sync"):
                result = sync_payload(payload, dry_run=bool(payload.get("dry_run")))
                print(
                    f"[LinkedIn] added={result['added']} duplicates={result['duplicates']} "
                    f"rejected={result['rejected']} report={result['report_path']}"
                )
                self._json(200, result)
                return
            if path == "/api/linkedin/easy_apply_outcome":
                self._json(200, _handle_easy_apply_outcome_standalone(payload))
                return
            if path == "/api/save_job":
                self._json(200, _save_job_standalone(payload))
                return
        except Exception as exc:  # noqa: BLE001
            self._json(400, {"error": str(exc)})
            return
        self._json(404, {"error": "not found"})

    def log_message(self, *_args) -> None:
        return


class _Server(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"


def serve(host: str = HOST, port: int = PORT) -> None:
    try:
        server = _Server((host, port), Handler)
    except OSError as exc:
        print(f"Cannot bind http://{host}:{port} ({exc}). Is it already running?", file=sys.stderr)
        raise SystemExit(1) from exc
    print(f"LinkedIn Opening receiver on http://{host}:{port} (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping receiver.")
        server.server_close()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Filter and inject LinkedIn Recommended openings.")
    parser.add_argument("--serve", action="store_true", help="run the standalone receiver on port 8766")
    parser.add_argument("--input", help="JSON file exported by the extension (object with a jobs list)")
    parser.add_argument("--no-csv", action="store_true", help="do not write data/jobs.csv (report only)")
    parser.add_argument("--dry-run", action="store_true", help="filter and dedupe only; save nothing")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)

    if args.serve:
        serve(port=args.port)
        return
    if not args.input:
        parser.error("provide --input FILE or --serve")
    path = Path(args.input)
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    result = sync_payload(payload, write_csv=not args.no_csv, dry_run=args.dry_run)
    print(json.dumps({k: v for k, v in result.items() if k != "results"}, indent=2, ensure_ascii=False))
    for row in result.get("results", []):
        if row.get("status") != "added":
            print(f"  {row.get('status')}: {row.get('company', '')} - {row.get('title', '')} "
                  f"{'; '.join(row.get('reasons') or [])}")


if __name__ == "__main__":
    main()
