"""tools/sync_server.py - Local bridge server for Chrome Extension <-> Jobhunt Workspace.

Listens on 127.0.0.1:8765.
Endpoints:
  GET  /api/status         -> server health, total jobs, queued APPLY backlog
  GET  /api/feed?limit=25  -> top queued jobs from data/jobs.csv + data/apply_answers.json
  GET  /api/resume?job_id= -> base64 PDF bytes for job's tailored resume or default resume
  POST /api/save_job       -> upsert LinkedIn job/Special Mention into jobs.csv + jobs.db
  POST /api/linkedin/harvest -> save LinkedIn job, generate tailored resume, refresh full HTML report
  POST /api/record_outcome -> record verified feed/ATS outcome into jobs.csv/jobs.db/applications.jsonl
"""

from __future__ import annotations

import base64
import json
import re
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HOST = "127.0.0.1"
PORT = 8765

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from applying.forms import APPLIED, COULDNT, NEEDS_YOU, NOT_FINISHED, OUTCOMES, QUEUE_SITES, ApplicationLog, form_url, report_data, site_of
from core.clock import IST, ist_date, parse_when
from core.marks import record as record_mark
from core.models import Decision, Eligibility, Job, JobStatus, RunResult, SourceResult, Verification, make_job_id
from core.report import refresh_applied, validated_resume, write_report
from storage.csv_store import CsvStore
from storage.sqlite_store import SqliteStore
from tools.backup_resumes import is_direct_no_login_url

# Resume tailoring (imported lazily so the server starts even if resume deps are missing)
_ResumeImported = False
try:
    from resume.bank import FactBank
    from resume.picker import pick as _pick_resume
    from resume.tailor import tailor as _tailor_resume, write as _write_resume
    _ResumeImported = True
except Exception:  # noqa: BLE001
    _ResumeImported = False

DATA_DIR = WORKSPACE_ROOT / "data"
DRAFTS_DIR = WORKSPACE_ROOT / "drafts"
BACKUP_RESUMES_DIR = WORKSPACE_ROOT / "backups" / "resumes-jobhunt-backup"
JOBS_CSV = DATA_DIR / "jobs.csv"
JOBS_DB = DATA_DIR / "jobs.db"
APPLICATIONS_FILE = DATA_DIR / "applications.jsonl"
ANSWERS_FILE = DATA_DIR / "apply_answers.json"
DEFAULT_RESUME = WORKSPACE_ROOT / "resumes" / "Manthanraj_resume-latest.pdf"
MASTER_RESUME_PATH = Path(r"C:\Users\asus\Downloads\Manthanraj_Patil_Resume_2026.pdf")

_DIRECT_NO_LOGIN_SYSTEMS = (
    "greenhouse", "lever", "ashby", "smartrecruiters", "workable",
    "bamboohr", "breezy", "recruitee", "freshteam", "keka",
    "zoho recruit", "zohorecruit", "pinpoint", "dover",
    "teamtailor", "jobvite", "jazzhr", "applytojob",
)


def is_direct_no_login_job(job: Job) -> bool:
    """True when the posting uses a direct no-login ATS (by URL or verified system)."""
    if is_direct_no_login_url(job.job_url):
        return True
    if job.source == "other_systems":
        meta = f"{job.original_source or ''} {job.verify_evidence or ''}".lower()
        return any(f"({sys_name})" in meta or f"own {sys_name}" in meta for sys_name in _DIRECT_NO_LOGIN_SYSTEMS)
    return False


def _feed_sort_key(job: Job) -> tuple:
    site = site_of(job.job_url)
    is_core_ats = site in QUEUE_SITES  # greenhouse, lever, ashby
    is_direct = is_direct_no_login_job(job)
    is_open = job.verification == Verification.OPEN.value
    tier = 0 if (is_core_ats and is_open) else (1 if (is_direct and is_open) else (2 if is_direct else 3))
    return (tier, -job.score, job.company.lower(), job.role.lower())


def _active_feed_jobs(limit: int | None = 25, direct_only: bool = True, all_jobs: dict | None = None, latest: dict | None = None) -> list[Job]:
    if all_jobs is None:
        all_jobs = CsvStore(JOBS_CSV).load()
    if latest is None:
        latest = ApplicationLog(APPLICATIONS_FILE).latest()
    applied_urls = {
        _clean_url(j.job_url)
        for j in all_jobs.values()
        if j.status == JobStatus.APPLIED.value and j.job_url
    } | {
        _clean_url(v.get("url") or "")
        for v in latest.values()
        if v.get("result") == APPLIED and v.get("url")
    }
    applied_urls.discard("")
    queued = []
    for job in all_jobs.values():
        if job.acted or job.dup_of:
            continue
        if job.decision not in (Decision.APPLY.value, Decision.APPLY_LATER.value):
            continue
        if job.verification in (Verification.CLOSED.value, Verification.EXPIRED.value):
            continue
        if job.job_id in latest and latest[job.job_id].get("result") == APPLIED:
            continue
        if _clean_url(job.job_url) in applied_urls:
            continue
        if not (job.job_url or "").startswith("http"):
            continue
        if direct_only and not is_direct_no_login_job(job):
            continue
        queued.append(job)
    queued.sort(key=_feed_sort_key)
    return queued if limit is None else queued[:limit]


TAILORED_DIR = DRAFTS_DIR / "tailored-resumes"
TAILORED_RECORDS_DIR = TAILORED_DIR / "records"
RESUMES_DIR = WORKSPACE_ROOT / "resumes"

_CATALOG_CACHE: dict = {"ts": 0.0, "items": []}
_CATALOG_LOCK = threading.RLock()
_JOBS_CACHE: dict = {"sig": None, "jobs": {}}
_TAILOR_CACHE: dict = {"bank": None, "lib": None}
_STATUS_CACHE: dict = {"key": None, "data": None}
_STATUS_CACHE_LOCK = threading.Lock()
_DB_REBUILD_TIMER: threading.Timer | None = None
_DB_REBUILD_LOCK = threading.Lock()
_STATE_LOCK = threading.RLock()
_WARMUP_DONE = threading.Event()
_WARMUP_ERROR: str | None = None
_SERVER_STARTED_AT = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
_SERVER_CAPABILITIES = ["easy_apply_outcome", "recommended", "check", "settings", "scan_error"]


def _load_jobs_cached() -> dict[str, Job]:
    """Load jobs.csv with an mtime+size cache so /api/resume avoids reparsing 40+ MB CSVs."""
    with _STATE_LOCK:
        if not JOBS_CSV.exists():
            return {}
        try:
            st = JOBS_CSV.stat()
            sig = (str(JOBS_CSV), st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        if sig is not None and _JOBS_CACHE["sig"] == sig:
            return _JOBS_CACHE["jobs"]
        jobs = CsvStore(JOBS_CSV).load()
        _JOBS_CACHE["sig"] = sig
        _JOBS_CACHE["jobs"] = jobs
        return jobs


def _invalidate_jobs_cache() -> None:
    with _STATE_LOCK:
        _JOBS_CACHE["sig"] = None
        _JOBS_CACHE["jobs"] = {}


def _schedule_sqlite_rebuild(
    delay_s: float = 1.5,
    csv_path: Path | None = None,
    db_path: Path | None = None,
) -> None:
    """Coalesce bursts of Easy Apply writes into one background SQLite rebuild."""
    global _DB_REBUILD_TIMER
    target_csv = Path(csv_path) if csv_path is not None else JOBS_CSV
    target_db = Path(db_path) if db_path is not None else JOBS_DB

    def _run():
        try:
            with _STATE_LOCK:
                if target_csv.exists():
                    SqliteStore(target_db).rebuild(CsvStore(target_csv).load())
        except Exception:
            pass

    with _DB_REBUILD_LOCK:
        if _DB_REBUILD_TIMER is not None:
            _DB_REBUILD_TIMER.cancel()
        _DB_REBUILD_TIMER = threading.Timer(delay_s, _run)
        _DB_REBUILD_TIMER.daemon = True
        _DB_REBUILD_TIMER.start()
_STOPWORDS = {"the", "and", "for", "with", "pvt", "ltd", "inc", "corp", "llc", "india", "global", "services", "solutions", "technologies", "technology", "resume", "manthanraj", "patil", "job", "jobs", "career", "careers", "apply", "role", "opening", "intern", "level", "junior", "associate"}
_COMPANY_GENERIC_TOKENS = {
    "software", "systems", "system", "private", "limited", "group", "labs", "lab",
    "tech", "digital", "analytics", "consulting", "partners", "capital", "financial",
    "health", "healthcare", "ai", "co", "management", "engineering", "media",
    "networks", "network", "ventures", "holdings", "international", "enterprises",
}


_ALREADY_APPLIED_RX = re.compile(
    r"\b(already\s+(?:applied|submitted)|previously\s+(?:applied|submitted)|"
    r"application\s+(?:has\s+been\s+|was\s+)?already\s+(?:submitted|received))\b",
    re.I,
)

_NON_CLOSURE_ERROR_RX = re.compile(
    r"(?:\b(?:nvidia|nim|api\s*key|unauthorized|permission[_\s-]*denied|"
    r"model\s+or\s+endpoint|high\s+demand|rate\s*limit|too\s+many\s+requests|"
    r"cannot\s+reach\s+sync|sync\s+server|restricted\s+chrome://|"
    r"no\s+active\s+browser\s+tab|stopped\s+by\s+user|timed?\s*out|"
    r"network\s+error|failed\s+to\s+fetch)\b|"
    r"^\s*(?:http\s*)?(?:401|403|410|429|5\d\d)\s*$)",
    re.I,
)

_CLOSED_UNAVAILABLE_RX = re.compile(
    r"\b(closed|expired|no\s+longer\s+(?:accepting|available|open)|"
    r"not\s+available(?:\s+anymore)?|unavailable|deleted(?:/hidden)?|"
    r"position\s+(?:has\s+been\s+)?filled|"
    r"(?:404|410)\s*(?:error|not\s+found|gone)|"
    r"(?:job|posting|page|employer|site|url|link).{0,45}\b(?:404|410)\b|"
    r"posting\s+(?:is\s+)?not\s+found|cannot\s+be\s+found|couldn'?t\s+find)\b",
    re.I,
)

_ID_QUERY_PARAMS = ("ashby_jid", "currentjobid", "gh_jid", "id", "jk", "jobid", "postingid", "reqid", "requisitionid")


def _is_closed_reason(reason: str) -> bool:
    txt = (reason or "").strip()
    if not txt or _NON_CLOSURE_ERROR_RX.search(txt):
        return False
    return bool(_CLOSED_UNAVAILABLE_RX.search(txt))


def _parse_stamp(raw: str) -> datetime | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2})\s+IST", raw)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=IST).astimezone(timezone.utc)
        except ValueError:
            return None
    return parse_when(raw)


def _clean_url(u: str) -> str:
    if not u:
        return ""
    p = urlparse(u.strip().lower())
    path = p.path.rstrip("/")
    if "myworkdayjobs.com" in p.netloc:
        path = re.sub(r"^/(?:en[-_][a-z]{2}|[a-z]{2})/", "/", path)
    for suffix in (
        "/apply/autofillwithresume",
        "/apply/usemylastapplication",
        "/apply/applymanually",
        "/apply/manually",
        "/apply/email",
        "/apply/section",
        "/apply/quickapply",
        "/apply",
        "/application",
        "/confirmation",
        "/confirm",
        "/thank-you",
        "/thank_you",
        "/thanks",
        "/submitted",
        "/success",
        "/complete",
        "/completed",
    ):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
    path = re.sub(r"/job/0+(\d+)", r"/job/\1", path)
    path = re.sub(r"/careers/(?:jobdetails|applyjob)/(\d+)", r"/careers/job/\1", path)
    base = f"{p.netloc}{path}"
    if p.query:
        qs = parse_qs(p.query)
        id_pairs = []
        for k in _ID_QUERY_PARAMS:
            vals = [v.strip() for v in qs.get(k, []) if v.strip()]
            if vals:
                val = vals[0]
                if path.endswith(f"/{val}"):
                    continue
                id_pairs.append(f"{k}={val}")
        if id_pairs:
            return f"{base}?{'&'.join(id_pairs)}"
    return base


def _extract_greenhouse_jid(u: str) -> str:
    if not u:
        return ""
    p = urlparse(u.strip().lower())
    qs = parse_qs(p.query)
    for k in ("gh_jid", "token"):
        vals = [v.strip() for v in qs.get(k, []) if v.strip()]
        if vals and (k == "gh_jid" or "greenhouse.io" in p.netloc):
            return vals[0]
    if "greenhouse.io" in p.netloc:
        m = re.search(r"/jobs/(\d+)", p.path)
        if m:
            return m.group(1)
    return ""


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(t) >= 2 and t not in _STOPWORDS}


def _core_company_tokens(company: str) -> set[str]:
    toks = _tokens(company)
    core = toks - _COMPANY_GENERIC_TOKENS
    return core if core else toks


def _safe_within_workspace(cand: Path) -> Path | None:
    try:
        resolved = cand.resolve()
        if not (resolved.exists() and resolved.is_file()):
            return None
        if resolved.is_relative_to(WORKSPACE_ROOT):
            return resolved
        if MASTER_RESUME_PATH and resolved == MASTER_RESUME_PATH.resolve():
            return resolved
    except Exception:
        return None
    return None


def _build_resume_catalog(force: bool = False) -> list[dict]:
    with _CATALOG_LOCK:
        now = time.monotonic()
        if not force and _CATALOG_CACHE["items"] and (now - _CATALOG_CACHE["ts"]) < 180.0:
            return _CATALOG_CACHE["items"]

        records_by_pdf: dict[str, dict] = {}
        if TAILORED_RECORDS_DIR.exists():
            for rf in TAILORED_RECORDS_DIR.glob("*.json"):
                try:
                    rec = json.loads(rf.read_text(encoding="utf-8"))
                    out_name = Path(rec.get("output") or (rf.stem + ".pdf")).name
                    records_by_pdf[out_name.lower()] = rec
                except Exception:
                    continue

        items: list[dict] = []
        seen_names: set[str] = set()

        def _add_file(p: Path, kind: str) -> None:
            key = p.name.lower()
            if key in seen_names:
                return
            resolved = _safe_within_workspace(p)
            if not resolved:
                return
            seen_names.add(key)
            rec = records_by_pdf.get(key, {})
            company = (rec.get("company") or "").strip()
            role = (rec.get("role") or "").strip()
            if not company and kind == "tailored":
                stem = resolved.stem
                for pref in ("Manthanraj_Patil_",):
                    if stem.startswith(pref):
                        stem = stem[len(pref):]
                parts = stem.split("_")
                if len(parts) >= 2:
                    company = parts[0].replace("-", " ")
                    role = parts[1].replace("-", " ")
            keywords = rec.get("keywords_incorporated") or []
            items.append({
                "filename": resolved.name,
                "kind": kind,
                "company": company,
                "role": role,
                "job_url": (rec.get("job_url") or "").strip(),
                "clean_url": _clean_url(rec.get("job_url") or ""),
                "job_id": (rec.get("job_id") or "").strip(),
                "keywords": keywords[:20] if isinstance(keywords, list) else [],
                "path": str(resolved),
                "size": resolved.stat().st_size,
            })

        if MASTER_RESUME_PATH and MASTER_RESUME_PATH.exists():
            _add_file(MASTER_RESUME_PATH, "master")
        if TAILORED_DIR.exists():
            for p in sorted(TAILORED_DIR.glob("*.pdf"), key=lambda x: x.stat().st_mtime, reverse=True):
                _add_file(p, "tailored")
        backup_direct = BACKUP_RESUMES_DIR / "direct-no-login-resumes"
        if backup_direct.exists():
            for p in sorted(backup_direct.glob("*.pdf")):
                _add_file(p, "tailored")
        backup_tailored = BACKUP_RESUMES_DIR / "tailored-resumes"
        if backup_tailored.exists():
            for p in sorted(backup_tailored.glob("*.pdf")):
                _add_file(p, "tailored")
        if RESUMES_DIR.exists():
            for p in sorted(RESUMES_DIR.rglob("*.pdf")):
                _add_file(p, "base")
        backup_base = BACKUP_RESUMES_DIR / "base-resumes"
        if backup_base.exists():
            for p in sorted(backup_base.rglob("*.pdf")):
                _add_file(p, "base")

        _CATALOG_CACHE["ts"] = now
        _CATALOG_CACHE["items"] = items
        return items


def _ensure_tailored_for_job(job: Job, all_jobs: dict[str, Job] | None = None) -> Path | None:
    """Build and persist a job-specific tailored one-page PDF when missing."""
    if not _ResumeImported or not (job.description or "").strip():
        return None
    facts_path = WORKSPACE_ROOT / "resume" / "facts.json"
    if not facts_path.exists():
        return None
    try:
        cache_key = str(facts_path.resolve())
        if _TAILOR_CACHE.get("key") != cache_key or _TAILOR_CACHE.get("bank") is None:
            bank = FactBank.load(facts_path)
            if bank is None:
                return None
            lib = None
            try:
                from resume import library as _content_library

                lib = _content_library.load(bank, facts_path)
            except Exception:  # noqa: BLE001
                lib = None
            _TAILOR_CACHE.update({"key": cache_key, "bank": bank, "lib": lib})
        bank = _TAILOR_CACHE["bank"]
        lib = _TAILOR_CACHE["lib"]
        rec = _pick_resume(job, bank, RESUMES_DIR)
        doc = _tailor_resume(job, bank, rec, library=lib, llm=None)
        path = _write_resume(job, doc, TAILORED_DIR, rec=rec, bank=bank)
        resolved = _safe_within_workspace(path)
        if not resolved:
            return None
        job.tailored_resume = str(resolved)
        job.resume_variant, job.resume_file = rec.variant, rec.file
        job.touch()
        if all_jobs is not None and JOBS_CSV.parent.exists():
            all_jobs[job.job_id] = job
            CsvStore(JOBS_CSV).save(all_jobs)
            _invalidate_jobs_cache()
            _schedule_sqlite_rebuild()
        with _CATALOG_LOCK:
            _CATALOG_CACHE["ts"] = 0.0
        return resolved
    except Exception:  # noqa: BLE001
        return None


def _resolve_resume_details(
    job_id: str = "",
    raw_path: str = "",
    url: str = "",
    tab_url: str = "",
    company: str = "",
    role: str = "",
    skills: str = "",
    filename: str = "",
) -> tuple[Path | None, str, dict]:
    catalog = _build_resume_catalog()
    by_name = {item["filename"].lower(): item for item in catalog}

    # 0. Explicit user selection from sidepanel picker
    if filename and filename.lower() not in ("auto", "default"):
        if filename.lower() == "master" and MASTER_RESUME_PATH:
            pm = _safe_within_workspace(MASTER_RESUME_PATH)
            if pm:
                return pm, f"Master resume ({pm.name})", by_name.get(pm.name.lower(), {"kind": "master"})
        item = by_name.get(Path(filename).name.lower())
        if item:
            p = _safe_within_workspace(Path(item["path"]))
            if p:
                return p, f"Selected: {item['filename']}", item

    all_jobs = _load_jobs_cached()
    matched_job: Job | None = None

    def _tailored_cands(raw_tp: str) -> list[Path]:
        if not raw_tp:
            return []
        tp = Path(raw_tp)
        return [tp, TAILORED_DIR / tp.name, BACKUP_RESUMES_DIR / "direct-no-login-resumes" / tp.name, BACKUP_RESUMES_DIR / "tailored-resumes" / tp.name]

    def _from_job(job: Job, reason_prefix: str) -> tuple[Path | None, str, dict]:
        # 1. Existing tailored PDF recorded on the job
        for c in _tailored_cands(job.tailored_resume):
            p = _safe_within_workspace(c)
            if p:
                meta = by_name.get(p.name.lower(), {"company": job.company, "role": job.role, "kind": "tailored"})
                return p, f"{reason_prefix} ({job.company}: {job.role})", meta

        # 2. Matching tailored PDF already in catalog (by job_id, job_url, gh_jid, li_id, or exact company+role)
        j_clean = _clean_url(job.job_url)
        j_gh = _extract_greenhouse_jid(job.job_url)
        j_li = _extract_linkedin_id(job.job_url)
        j_comp = _tokens(job.company)
        j_role = _tokens(job.role)
        for item in catalog:
            if item["kind"] != "tailored":
                continue
            item_url = item.get("job_url") or ""
            hit = (
                (item.get("job_id") and item["job_id"] == job.job_id)
                or (j_clean and item.get("clean_url") == j_clean)
                or (j_gh and _extract_greenhouse_jid(item_url) == j_gh)
                or (j_li and _extract_linkedin_id(item_url) == j_li)
                or (j_comp and j_role and _tokens(item.get("company")) == j_comp and _tokens(item.get("role")) == j_role)
            )
            if hit:
                p = _safe_within_workspace(Path(item["path"]))
                if p:
                    return p, f"{reason_prefix} — tailored PDF ({job.company}: {job.role})", item

        # 3. On-demand tailored PDF creation for this specific job alert
        built = _ensure_tailored_for_job(job, all_jobs)
        if built:
            return built, f"{reason_prefix} — generated tailored PDF ({job.company}: {job.role})", {
                "company": job.company,
                "role": job.role,
                "kind": "tailored",
                "job_id": job.job_id,
                "filename": built.name,
            }

        # 4. Last-resort base resume recorded on the job
        if job.resume_file:
            rf = Path(job.resume_file).name
            for c in (RESUMES_DIR / job.resume_file, RESUMES_DIR / rf, BACKUP_RESUMES_DIR / "base-resumes" / rf):
                p = _safe_within_workspace(c)
                if p:
                    meta = by_name.get(p.name.lower(), {"company": job.company, "role": job.role, "kind": "base"})
                    return p, f"{reason_prefix} ({job.company}: {job.role})", meta
        return None, "", {}

    # 1. Exact job_id lookup
    if job_id and job_id in all_jobs:
        matched_job = all_jobs[job_id]
        p, reason, meta = _from_job(matched_job, "Matched job_id")
        if p:
            return p, reason, meta

    # 2. URL / embedded Greenhouse or LinkedIn ID lookup across jobs.csv (tab_url preferred over iframe url)
    candidate_urls = [u for u in (tab_url, url) if u]
    if matched_job is None:
        for cand_u in candidate_urls:
            clean_u = _clean_url(cand_u)
            gh_jid = _extract_greenhouse_jid(cand_u)
            li_id = _extract_linkedin_id(cand_u)
            for job in all_jobs.values():
                if (
                    (clean_u and _clean_url(job.job_url) == clean_u)
                    or (gh_jid and _extract_greenhouse_jid(job.job_url) == gh_jid)
                    or (li_id and _extract_linkedin_id(job.job_url) == li_id)
                ):
                    matched_job = job
                    p, reason, meta = _from_job(job, "Matched job URL")
                    if p:
                        return p, reason, meta
                    break
            if matched_job is not None:
                break

    # 3. Exact path parameter
    if raw_path:
        rp = Path(raw_path)
        for c in (rp, TAILORED_DIR / rp.name, BACKUP_RESUMES_DIR / "direct-no-login-resumes" / rp.name, BACKUP_RESUMES_DIR / "tailored-resumes" / rp.name, RESUMES_DIR / rp.name):
            p = _safe_within_workspace(c)
            if p:
                meta = by_name.get(p.name.lower(), {"company": company, "role": role, "kind": "tailored"})
                return p, f"Direct tailored PDF ({p.name})", meta

    # 4. Exact normalized URL / Greenhouse / LinkedIn ID lookup in tailored records catalog
    for cand_u in candidate_urls:
        clean_u = _clean_url(cand_u)
        gh_jid = _extract_greenhouse_jid(cand_u)
        li_id = _extract_linkedin_id(cand_u)
        for item in catalog:
            if item["kind"] != "tailored":
                continue
            item_url = item.get("job_url") or ""
            if (
                (clean_u and item["clean_url"] == clean_u)
                or (gh_jid and _extract_greenhouse_jid(item_url) == gh_jid)
                or (li_id and _extract_linkedin_id(item_url) == li_id)
            ):
                p = _safe_within_workspace(Path(item["path"]))
                if p:
                    return p, f"Matched jobhunt.run record URL ({item['company']})", item

    # 5. Company + Role/Skills lookup in jobs.csv (for Auto-Fill Tab / Chat when URL differs from stored job_url)
    comp_low = (company or "").strip().lower()
    role_low_clean = (role or "").strip().lower()
    is_generic_co = comp_low in ("", "company", "hiring team")
    is_generic_role = role_low_clean in ("", "role", "analyst / growth role", "apply", "apply for this job")
    comp_toks = set() if is_generic_co else _tokens(company)
    core_comp = set() if is_generic_co else _core_company_tokens(company)
    role_toks = set() if is_generic_role else _tokens(role)
    skill_toks = _tokens(skills)

    if matched_job is None and core_comp:
        best_job = None
        best_job_score = 0
        company_jobs = []
        for job in all_jobs.values():
            jc_core = _core_company_tokens(job.company)
            if not (jc_core and (core_comp == jc_core or core_comp.issubset(jc_core) or jc_core.issubset(core_comp))):
                continue
            company_jobs.append(job)
            jr = _tokens(job.role)
            if role_toks:
                overlap = len(role_toks & jr)
                if overlap == 0:
                    continue
                sc = overlap * 20 + (10 if role_toks == jr else 0) + (5 if job.tailored_resume else 0)
            else:
                job_kw = jr | _tokens(job.matched_skills) | _tokens((job.description or "")[:500])
                sk_overlap = len(skill_toks & job_kw)
                if sk_overlap == 0 and not job.tailored_resume:
                    continue
                sc = sk_overlap * 5 + (15 if job.tailored_resume else 0)
            if sc > best_job_score:
                best_job_score = sc
                best_job = job
        if best_job is None and len(company_jobs) == 1:
            best_job = company_jobs[0]
        if best_job is not None:
            matched_job = best_job
            p, reason, meta = _from_job(best_job, "Matched company+role in Jobhunt")
            if p:
                return p, reason, meta

    # 6. Smart company + role + skills match across tailored catalog (strictly never cross-match different companies)
    if matched_job is None and core_comp:
        best_item = None
        best_score = 0
        for item in catalog:
            if item["kind"] != "tailored":
                continue
            item_core_comp = _core_company_tokens(item["company"])
            if not (item_core_comp and (core_comp == item_core_comp or core_comp.issubset(item_core_comp) or item_core_comp.issubset(core_comp))):
                continue
            item_role = _tokens(item["role"])
            item_kw = _tokens(" ".join(item["keywords"])) | _tokens(item["filename"])
            score = 100
            score += 20 * len(role_toks & item_role)
            score += 5 * len((skill_toks | role_toks) & item_kw)
            if score > best_score:
                best_score = score
                best_item = item
        if best_item and best_score >= 100:
            p = _safe_within_workspace(Path(best_item["path"]))
            if p:
                why = f"{best_item['company']}: {best_item['role']} (score {best_score})" if best_item.get("company") else best_item["filename"]
                return p, f"Smart match from jobhunt.run library -> {why}", best_item

    # Master / base resume fallback whenever DB / tailored lookup does not find a tailored match
    if MASTER_RESUME_PATH:
        pm = _safe_within_workspace(MASTER_RESUME_PATH)
        if pm:
            return pm, f"Master resume fallback ({pm.name})", by_name.get(pm.name.lower(), {"kind": "master"})

    role_low = f"{matched_job.role if matched_job else role} {skills}".lower()
    pref_base = DEFAULT_RESUME.name
    if any(k in role_low for k in ("business analyst", "power bi", "dax", "consulting")):
        pref_base = "Manthanraj_analyst_resume__Copy__latest_4.pdf"
    elif any(k in role_low for k in ("growth", "seo", "product", "marketing", "a/b")):
        pref_base = "Manthanraj_analyst_resume__Copy__latest_7.pdf"
    for cand in (RESUMES_DIR / pref_base, BACKUP_RESUMES_DIR / "base-resumes" / pref_base, DEFAULT_RESUME, BACKUP_RESUMES_DIR / "base-resumes" / DEFAULT_RESUME.name):
        if not cand:
            continue
        p = _safe_within_workspace(cand)
        if p:
            kind = "master" if cand == MASTER_RESUME_PATH else "base"
            return p, f"Default base resume ({p.name})", by_name.get(p.name.lower(), {"kind": kind})
    return None, "", {}


def _resolve_resume_path(job_id: str = "", raw_path: str = "") -> Path | None:
    p, _, _ = _resolve_resume_details(job_id=job_id, raw_path=raw_path)
    return p


def _extract_linkedin_id(url: str) -> str:
    m = re.search(r"(?:/jobs/view/|currentJobId=)(\d{6,})", url or "")
    return m.group(1) if m else ""


def _extract_sr_company(url: str) -> str:
    if not url or "smartrecruiters.com" not in url.lower():
        return ""
    p = urlparse(url)
    m = re.search(r"/oneclick-ui/company/([^/]+)/", p.path, re.I)
    if m:
        return m.group(1).strip().lower()
    qs = parse_qs(p.query)
    if qs.get("dcr_ci"):
        return qs["dcr_ci"][0].strip().lower()
    m2 = re.match(r"^/([^/]+)/\d+", p.path)
    return m2.group(1).strip().lower() if m2 else ""


def _build_job_lookup(all_jobs: dict[str, Job]) -> dict:
    by_clean: dict[str, list[str]] = {}
    by_li: dict[str, list[str]] = {}
    by_sr: dict[str, list[tuple[str, str]]] = {}
    for jid, job in all_jobs.items():
        u = job.job_url or ""
        li = _extract_linkedin_id(u)
        if li:
            by_li.setdefault(li, []).append(jid)
        cu = _clean_url(u)
        if cu:
            by_clean.setdefault(cu, []).append(jid)
            cf = _clean_url(form_url(u, site_of(u)))
            if cf and cf != cu:
                by_clean.setdefault(cf, []).append(jid)
        if "smartrecruiters.com" in u.lower():
            sr = _extract_sr_company(u) or (job.company or "").strip().lower()
            if sr:
                cand_role = re.sub(r"\s+", " ", (job.role or "").strip().lower())
                by_sr.setdefault(sr, []).append((jid, cand_role))
    return {"by_clean": by_clean, "by_li": by_li, "by_sr": by_sr}


def _find_matching_job_ids(all_jobs: dict[str, Job], job_id: str = "", url: str = "", company: str = "", role: str = "", lookup: dict | None = None) -> list[str]:
    if lookup is None:
        lookup = _build_job_lookup(all_jobs)
    matches: list[str] = []
    seen: set[str] = set()
    if job_id and job_id in all_jobs:
        matches.append(job_id)
        seen.add(job_id)
    li_id = _extract_linkedin_id(url)
    if li_id:
        for existing_id in lookup["by_li"].get(li_id, ()):
            if existing_id not in seen:
                matches.append(existing_id)
                seen.add(existing_id)
    clean_u = _clean_url(url)
    if clean_u:
        for existing_id in lookup["by_clean"].get(clean_u, ()):
            if existing_id not in seen:
                matches.append(existing_id)
                seen.add(existing_id)
    sr_co = _extract_sr_company(url)
    has_sr_job_id = bool(re.search(r"^/[^/]+/\d+", urlparse(url or "").path))
    norm_role = re.sub(r"\s+", " ", (role or "").strip().lower())
    if sr_co and norm_role and not has_sr_job_id:
        for existing_id, cand_role in lookup["by_sr"].get(sr_co, ()):
            if existing_id not in seen and cand_role and norm_role == cand_role:
                matches.append(existing_id)
                seen.add(existing_id)
    if sr_co and matches:
        matches.sort(key=lambda jid: (1 if (all_jobs[jid].company or "").strip().lower() in ("hiring team", "company", "") or "/oneclick-ui/" in (all_jobs[jid].job_url or "").lower() else 0))
    return matches


def _remove_html_job_elements(html: str, job_ids: set[str]) -> tuple[str, bool]:
    """Remove <tr data-id='...'> and balanced <div class='card' data-id='...'> blocks for `job_ids`."""
    if not job_ids:
        return html, False
    changed = False
    for cid in job_ids:
        tr_prefix = f"<tr data-id='{cid}'"
        pos = html.find(tr_prefix)
        while pos != -1:
            end = html.find("</tr>", pos)
            if end == -1:
                break
            end += len("</tr>")
            if end < len(html) and html[end] == "\n":
                end += 1
            html = html[:pos] + html[end:]
            changed = True
            pos = html.find(tr_prefix, pos)

        card_prefix = f"<div class='card' data-id='{cid}'"
        pos = html.find(card_prefix)
        while pos != -1:
            depth = 0
            cursor = pos
            end = -1
            while cursor < len(html):
                next_open = html.find("<div", cursor)
                next_close = html.find("</div>", cursor)
                if next_close == -1:
                    break
                if next_open != -1 and next_open < next_close:
                    depth += 1
                    cursor = next_open + 4
                else:
                    depth -= 1
                    cursor = next_close + len("</div>")
                    if depth <= 0:
                        end = cursor
                        break
            if end == -1:
                break
            if end < len(html) and html[end] == "\n":
                end += 1
            html = html[:pos] + html[end:]
            changed = True
            pos = html.find(card_prefix, pos)
    return html, changed


def _remove_md_closed_jobs(drafts_dir: Path, closed_ids: set[str]) -> None:
    """Remove closed/unavailable job cards and uncertain-table rows from Markdown reports."""
    if not drafts_dir.exists() or not closed_ids:
        return
    short_ids = {cid[:8] for cid in closed_ids if cid}
    if not short_ids:
        return
    table_rx = re.compile(r"^\| (" + "|".join(re.escape(s) for s in sorted(short_ids)) + r") \|.*\n?", re.M)
    for name in ("REPORT-latest.md", f"REPORT-{ist_date()}.md"):
        p = drafts_dir / name
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        new_text = table_rx.sub("", text)
        for sid in short_ids:
            marker = f"- **Job id:** `{sid}`"
            pos = new_text.find(marker)
            while pos != -1:
                sec_start = new_text.rfind("\n### ", 0, pos)
                sec_start = 0 if sec_start == -1 else sec_start + 1
                next_h3 = new_text.find("\n### ", pos)
                next_h2 = new_text.find("\n## ", pos)
                candidates = [x for x in (next_h3, next_h2) if x != -1]
                sec_end = min(candidates) + 1 if candidates else len(new_text)
                new_text = new_text[:sec_start] + new_text[sec_end:]
                pos = new_text.find(marker, sec_start)
        if new_text != text:
            p.write_text(new_text, encoding="utf-8")


def _sync_report_card_marks(drafts_dir: Path, all_jobs: dict[str, Job]) -> None:
    """Update #jobs tab card marks, remove closed/unavailable jobs, and refresh .marks-bar counters."""
    if not drafts_dir.exists():
        return
    applied_ids = {jid for jid, job in all_jobs.items() if job.status == JobStatus.APPLIED.value}
    closed_ids = {
        jid for jid, job in all_jobs.items()
        if job.verification in (Verification.CLOSED.value, Verification.EXPIRED.value)
        and job.status != JobStatus.REFERRAL.value
    }
    if not applied_ids and not closed_ids:
        return
    card_id_rx = re.compile(r"(<(?:div class='card'|tr) data-id='([^']+)' data-mark=')([^']+)(')")
    mark_count_rx = re.compile(r"<(?:div class='card'|tr) data-id='[^']+' data-mark='([^']+)'")
    for name in ("REPORT-latest.html", f"REPORT-{ist_date()}.html"):
        p = drafts_dir / name
        if not p.exists():
            continue
        html = p.read_text(encoding="utf-8")
        changed = False

        new_html, removed = _remove_html_job_elements(html, closed_ids)
        if removed:
            changed = True

        def _repl_card(m: re.Match) -> str:
            nonlocal changed
            cid, old_mark = m.group(2), m.group(3)
            if cid in applied_ids and old_mark != "applied":
                changed = True
                return f"{m.group(1)}applied{m.group(4)}"
            return m.group(0)

        new_html = card_id_rx.sub(_repl_card, new_html)
        for cid in applied_ids:
            marker = f"name='m-{cid}'"
            pos = new_html.find(marker)
            while pos != -1:
                div_start = new_html.rfind("<div class='mark'", 0, pos)
                div_end = new_html.find("</div>", pos)
                if div_start != -1 and div_end != -1:
                    grp_end = div_end + len("</div>")
                    grp = new_html[div_start:grp_end]
                    esc_cid = re.escape(cid)
                    updated_grp = re.sub(rf"(name='m-{esc_cid}' value='[^']+') checked", r"\1", grp)
                    updated_grp = re.sub(rf"(name='m-{esc_cid}' value='applied')>", r"\1 checked>", updated_grp)
                    if updated_grp != grp:
                        new_html = new_html[:div_start] + updated_grp + new_html[grp_end:]
                        changed = True
                        pos = new_html.find(marker, div_start + len(updated_grp))
                        continue
                pos = new_html.find(marker, pos + len(marker))

        # Always keep .marks-bar counts exact for actual <div class='card'> and <tr> elements
        counts = {"unchecked": 0, "applied": 0, "referral": 0, "not_interested": 0}
        for cm in mark_count_rx.finditer(new_html):
            key = cm.group(1)
            if key in counts:
                counts[key] += 1
        counted_html = new_html
        for k, v in counts.items():
            counted_html = re.sub(rf"(<b data-count='{k}'>)\d+(</b>)", rf"\g<1>{v}\g<2>", counted_html)
        if counted_html != new_html:
            new_html = counted_html
            changed = True

        if "tr[data-mark='applied']" not in new_html and "</style>" in new_html:
            new_html = new_html.replace(
                "</style>",
                "tr[data-mark='applied']{background:rgba(19,115,51,.08)}tr[data-mark='referral']{background:rgba(176,96,0,.08)}tr[data-mark='not_interested']{opacity:.6}</style>",
                1,
            )
            changed = True

        if changed:
            p.write_text(new_html, encoding="utf-8")

    _remove_md_closed_jobs(drafts_dir, closed_ids)


def _dup_group_ids(all_jobs: dict[str, Job], job_id: str) -> list[str]:
    """Return all job IDs in the same dup_of cluster as `job_id`."""
    job = all_jobs.get(job_id)
    if job is None:
        return []
    root = job.dup_of or job_id
    return [
        jid for jid, cand in all_jobs.items()
        if jid == root or cand.dup_of == root
    ]


def _mark_siblings_applied(all_jobs: dict[str, Job], url: str, how_tag: str, job_id: str = "") -> None:
    targets = set(_find_matching_job_ids(all_jobs, job_id=job_id, url=url))
    for tid in list(targets):
        targets.update(_dup_group_ids(all_jobs, tid))
    for dup_id in targets:
        dup = all_jobs.get(dup_id)
        if dup is not None and dup.status != JobStatus.APPLIED.value:
            dup.status = JobStatus.APPLIED.value
            dup.touch()
            record_mark(DATA_DIR, dup_id, JobStatus.APPLIED.value, how_tag)


def _live_open_verified_after(job: Job, attempt_at: str = "") -> bool:
    """True when the job is verified open and that check is newer than attempt_at."""
    if job.verification != Verification.OPEN.value:
        return False
    if not attempt_at:
        return False
    v_dt = _parse_stamp(job.verified_at)
    a_dt = _parse_stamp(attempt_at)
    return bool(v_dt and a_dt and v_dt > a_dt)


def _strip_false_browser_closures(job: Job) -> bool:
    """Remove non-closure errors (e.g. LLM HTTP 410) mislabelled as closed."""
    notes = job.notes or ""
    if "Closed/Expired during browser run:" not in notes:
        return False
    parts = [p.strip() for p in notes.split("|") if p.strip()]
    kept = []
    removed_false = False
    for part in parts:
        if part.startswith("Closed/Expired during browser run:"):
            reason = part[len("Closed/Expired during browser run:"):].strip()
            if not _is_closed_reason(reason):
                removed_false = True
                continue
        kept.append(part)
    if not removed_false:
        return False
    job.notes = " | ".join(kept)
    if job.verification == Verification.CLOSED.value and not job.closed_at:
        ev = (job.verify_evidence or "").lower()
        if any(sig in ev for sig in ("lists this posting as live", "listed today", "canapply=true", "live jobposting")):
            job.verification = Verification.OPEN.value
        else:
            job.verification = Verification.UNCHECKED.value
    job.touch()
    return True


def _mark_siblings_closed(all_jobs: dict[str, Job], url: str, reason: str, job_id: str = "", lookup: dict | None = None, attempt_at: str = "") -> bool:
    targets = set(_find_matching_job_ids(all_jobs, job_id=job_id, url=url, lookup=lookup))
    for tid in list(targets):
        targets.update(_dup_group_ids(all_jobs, tid))
    changed = False
    for dup_id in targets:
        dup = all_jobs.get(dup_id)
        if dup is None or dup.status == JobStatus.APPLIED.value:
            continue
        if _live_open_verified_after(dup, attempt_at):
            continue
        if dup.verification not in (Verification.CLOSED.value, Verification.EXPIRED.value):
            dup.verification = Verification.CLOSED.value
            if not (dup.notes or "").startswith("Closed/Expired during browser run:"):
                dup.notes = f"Closed/Expired during browser run: {reason}"[:400]
            dup.touch()
            changed = True
    return changed


def _reconcile_applied_state_on_startup() -> None:
    if not JOBS_CSV.exists():
        return
    with _STATE_LOCK:
        _reconcile_applied_state_locked()


def _sanitize_linkedin_location(loc: str, company: str) -> str:
    """Clean LinkedIn extension DOM scraps like '·' or repeated company names."""
    cleaned = re.sub(r"\s+", " ", (loc or "").strip()).strip("·•|- ")
    if not cleaned or not re.search(r"[a-zA-Z]", cleaned):
        return "India"
    if company and cleaned.lower() == company.strip().lower():
        return "India"
    return cleaned


def _reconcile_applied_state_locked() -> None:
    csv_store = CsvStore(JOBS_CSV)
    all_jobs = csv_store.load()
    log = ApplicationLog(APPLICATIONS_FILE)
    latest = log.latest()
    lookup = _build_job_lookup(all_jobs)
    dirty = False

    # 1. Propagate APPLIED status (or "already submitted" detections) from applications.jsonl -> jobs.csv
    for jid, entry in latest.items():
        res = entry.get("result")
        is_already = _ALREADY_APPLIED_RX.search(entry.get("reason") or "")
        if res != APPLIED and not is_already:
            continue
        matched = _find_matching_job_ids(
            all_jobs,
            job_id=jid,
            url=entry.get("url") or "",
            company=entry.get("company") or "",
            role=entry.get("role") or "",
            lookup=lookup,
        )
        if not matched:
            all_jobs[jid] = Job(
                job_id=jid,
                company=entry.get("company") or "Company",
                role=entry.get("role") or "Role",
                source=entry.get("site") or "browser",
                job_url=entry.get("url") or "",
                decision=Decision.APPLY.value,
                status=JobStatus.APPLIED.value,
                notes=entry.get("how") or "Restored from applications.jsonl",
            )
            record_mark(DATA_DIR, jid, JobStatus.APPLIED.value, "reconciled")
            lookup = _build_job_lookup(all_jobs)
            dirty = True
            matched = [jid]
        for mid in matched:
            if all_jobs[mid].status != JobStatus.APPLIED.value:
                all_jobs[mid].status = JobStatus.APPLIED.value
                if (all_jobs[mid].notes or "").startswith(("[couldnt]", "[not_finished]")):
                    all_jobs[mid].notes = entry.get("how") or "Applied via Chrome Agent"
                all_jobs[mid].touch()
                record_mark(DATA_DIR, mid, JobStatus.APPLIED.value, "reconciled")
                dirty = True

    # 2. Propagate APPLIED across duplicate URL rows and dup_of clusters inside jobs.csv
    applied_jobs = [j for j in all_jobs.values() if j.status == JobStatus.APPLIED.value]
    for aj in applied_jobs:
        if (aj.notes or "").startswith(("[couldnt]", "[not_finished]")):
            aj.notes = "Applied via Chrome Agent"
            aj.touch()
            dirty = True
        siblings = set(_find_matching_job_ids(all_jobs, url=aj.job_url, company=aj.company, role=aj.role, lookup=lookup))
        siblings.update(_dup_group_ids(all_jobs, aj.job_id))
        for mid in siblings:
            if all_jobs[mid].status != JobStatus.APPLIED.value:
                all_jobs[mid].status = JobStatus.APPLIED.value
                all_jobs[mid].touch()
                record_mark(DATA_DIR, mid, JobStatus.APPLIED.value, "duplicate url reconciled")
                dirty = True

    # 3. Clean up redundant generic "Hiring Team" / oneclick-ui confirmation stubs
    #    when a named APPLIED canonical job with matching URL/SmartRecruiters company+role already exists.
    stub_ids: set[str] = set()
    for g in list(all_jobs.values()):
        comp_low = (g.company or "").strip().lower()
        role_low = (g.role or "").strip().lower()
        is_generic = comp_low in ("", "company", "hiring team") and (role_low in ("", "role") or "/oneclick-ui/" in (g.job_url or "").lower() or "/confirmation" in (g.job_url or "").lower())
        if not is_generic:
            continue
        peers = _find_matching_job_ids(all_jobs, url=g.job_url, company=g.company, role=g.role, lookup=lookup)
        has_named_peer = any(
            pid != g.job_id
            and all_jobs[pid].status == JobStatus.APPLIED.value
            and (all_jobs[pid].company or "").strip().lower() not in ("", "company", "hiring team")
            for pid in peers
        )
        if has_named_peer:
            stub_ids.add(g.job_id)
    if stub_ids:
        for sid in stub_ids:
            all_jobs.pop(sid, None)
        dirty = True
        if APPLICATIONS_FILE.exists():
            kept_lines = []
            for line in APPLICATIONS_FILE.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                    if row.get("job_id") in stub_ids:
                        continue
                except Exception:
                    pass
                kept_lines.append(line)
            APPLICATIONS_FILE.write_text("\n".join(kept_lines) + ("\n" if kept_lines else ""), encoding="utf-8")
            log = ApplicationLog(APPLICATIONS_FILE)

    # 4. Strip false browser-run closures (e.g. LLM HTTP 410), then propagate
    #    verified closed/unavailable detections from applications.jsonl -> jobs.csv
    for job in all_jobs.values():
        if _strip_false_browser_closures(job):
            dirty = True
    for jid, entry in latest.items():
        if entry.get("result") != COULDNT:
            continue
        reason = entry.get("reason") or ""
        if _is_closed_reason(reason):
            attempt_at = entry.get("at") or entry.get("ts") or ""
            if _mark_siblings_closed(all_jobs, entry.get("url") or "", reason, job_id=jid, lookup=lookup, attempt_at=attempt_at):
                dirty = True
    for jid, job in list(all_jobs.items()):
        if job.source == "linkedin":
            clean_loc = _sanitize_linkedin_location(job.location, job.company)
            if clean_loc != (job.location or ""):
                job.location = clean_loc
                job.touch()
                dirty = True
        if job.status != JobStatus.APPLIED.value and job.verification not in (Verification.OPEN.value, Verification.CLOSED.value, Verification.EXPIRED.value):
            notes = job.notes or ""
            if notes.startswith("[couldnt]") and _is_closed_reason(notes[len("[couldnt]"):].strip()):
                if _mark_siblings_closed(all_jobs, job.job_url, notes[len("[couldnt]"):].strip(), job_id=jid, lookup=lookup):
                    dirty = True

    if dirty:
        csv_store.save(all_jobs)
        _invalidate_jobs_cache()
        SqliteStore(JOBS_DB).rebuild(all_jobs)
    if DRAFTS_DIR.exists():
        refresh_applied(DRAFTS_DIR, report_data(all_jobs, log))
        _sync_report_card_marks(DRAFTS_DIR, all_jobs)


def _sync_to_workspace(opp: dict) -> dict:
    company = (opp.get("company") or "Company").strip()
    role = (opp.get("title") or "Role").strip()
    url = (opp.get("url") or "").strip()
    raw_li = str(opp.get("jobId") or opp.get("li_job_id") or "").strip()
    if not raw_li and str(opp.get("id") or "").startswith("li-"):
        raw_li = str(opp.get("id") or "")[3:]
    li_id = _extract_linkedin_id(url) or (raw_li if re.fullmatch(r"\d{6,}", raw_li) else "")
    if not url and li_id:
        url = f"https://www.linkedin.com/jobs/view/{li_id}/"
    location = _sanitize_linkedin_location(opp.get("location") or "", company)
    is_special = bool(opp.get("specialMention", False))
    is_applied = opp.get("status") == "APPLIED"
    matched_skills = opp.get("matchedSkills") or []
    skills_str = ", ".join(str(s) for s in matched_skills if s)
    try:
        match_score = int(str(opp.get("matchScore") or (92 if is_special else 75)).rstrip("%"))
    except ValueError:
        match_score = 92 if is_special else 75

    csv_store = CsvStore(JOBS_CSV)
    existing_all = csv_store.load()
    matched_ids = _find_matching_job_ids(existing_all, url=url)
    job_id = matched_ids[0] if matched_ids else make_job_id(company, role, url)

    if is_special:
        reason = f"⭐ SPECIAL MENTION (LinkedIn Top Match {match_score}%): {skills_str or 'Matches profile'}"
        notes = "⭐ SPECIAL MENTION — High-match opportunity saved from LinkedIn"
    elif opp.get("easyApply"):
        reason = "LinkedIn Easy Apply"
        notes = "LinkedIn Easy Apply via Autopilot Extension"
    else:
        reason = "Discovered via LinkedIn Search"
        notes = "LinkedIn External Apply via Autopilot Extension"

    job = Job(
        job_id=job_id,
        company=company,
        role=role,
        source="linkedin",
        job_url=url,
        location=location,
        description=(opp.get("description") or "").strip(),
        score=match_score,
        rule_score=match_score,
        decision=Decision.APPLY.value,
        reason=reason,
        matched_skills=skills_str,
        experience=opp.get("experienceVerdict") or "0-1 yrs / Entry Level",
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
    if is_applied and url:
        _mark_siblings_applied(all_jobs, url, "linkedin extension", job_id=job_id)
    if dupe_count and is_special:
        stored.reason = reason
        stored.notes = notes
        stored.score = max(stored.score, match_score)
        stored.decision = Decision.APPLY.value
        stored.touch()

    csv_store.save(all_jobs)
    _invalidate_jobs_cache()
    _schedule_sqlite_rebuild()

    if is_applied:
        try:
            from updater.sync_jobs import resolve_easy_apply_issue

            resolve_easy_apply_issue(job_id=job_id, li_job_id=li_id, url=url)
        except Exception:
            pass
        log = ApplicationLog(APPLICATIONS_FILE)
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
            _sync_report_card_marks(DRAFTS_DIR, all_jobs)

    return {
        "saved": True,
        "job_id": job_id,
        "new": new_count > 0,
        "special_mention": is_special,
        "applied": is_applied,
        "total_jobs": len(all_jobs),
    }


def _harvest_linkedin_job(payload: dict) -> dict:
    """Save a LinkedIn job from the extension, generate its tailored one-page
    resume PDF, and regenerate the full HTML report — no `jobhunt run` needed.

    Called for LinkedIn jobs that are NOT Easy Apply: the extension saves the
    posting, then the backend tailors a resume and injects the job into the
    report's New today / Uncertain sections automatically.
    """
    # 1. Save to jobs.csv / jobs.db (same as /api/save_job).
    save_result = _sync_to_workspace(payload)

    job_id = save_result.get("job_id") or ""
    resume_path = ""

    # 2. Load the job back so we can tailor a resume for it.
    csv_store = CsvStore(JOBS_CSV)
    all_jobs = csv_store.load()
    job = all_jobs.get(job_id)
    if job is None:
        return {
            "saved": True,
            "job_id": job_id,
            "resume": "",
            "applied": save_result.get("applied", False),
            "error": "job not found after save",
        }

    # 3. Generate the tailored one-page PDF (same builder as `jobhunt resume <id> --build`).
    if _ResumeImported and job.description:
        try:
            bank = FactBank.load(WORKSPACE_ROOT / "resume" / "facts.json")
            if bank is not None:
                rec = _pick_resume(job, bank, WORKSPACE_ROOT / "resumes")
                lib = None
                try:
                    from resume import library as _content_library

                    lib = _content_library.load(bank, WORKSPACE_ROOT / "resume" / "facts.json")
                except Exception:  # noqa: BLE001
                    lib = None

                doc = _tailor_resume(job, bank, rec, library=lib, llm=None)
                path = _write_resume(
                    job, doc, WORKSPACE_ROOT / "drafts" / "tailored-resumes", rec=rec, bank=bank
                )
                job.tailored_resume = str(path)
                job.resume_variant, job.resume_file = rec.variant, rec.file
                job.touch()
                csv_store.save(all_jobs)
                _invalidate_jobs_cache()
                SqliteStore(JOBS_DB).rebuild(all_jobs)

                if validated_resume(job):
                    resume_path = str(Path(path).resolve())
        except Exception:  # noqa: BLE001
            # Resume generation must never block the harvest.
            pass

    # 4. Regenerate the full HTML report so the job appears in New today /
    #    Uncertain sections automatically.
    try:
        result = RunResult(
            sources=[],
            collected=1,
            new=1 if save_result.get("new") else 0,
            duplicates=0,
            cross_duplicates=0,
            filtered_out=0,
            scored=1,
            drafted=1 if resume_path else 0,
            verified_open=1 if job.verification == Verification.OPEN.value else 0,
            uncertain=1 if job.verification != Verification.OPEN.value else 0,
            closed=0,
            expired=0,
            pdfs_generated=1 if resume_path else 0,
            errors=[],
        )

        log = ApplicationLog(APPLICATIONS_FILE)
        applied = report_data(all_jobs, log)

        write_report(
            all_jobs,
            result,
            [],  # source_rows
            out_dir=DRAFTS_DIR,
            employers=None,
            rotation=None,
            notes=None,
            applied=applied,
            ticks_key="",
        )
    except Exception:  # noqa: BLE001
        # Report refresh failure should not block the harvest.
        pass

    return {
        "saved": True,
        "job_id": job_id,
        "resume": resume_path,
        "applied": save_result.get("applied", False),
        "special_mention": save_result.get("special_mention", False),
        "total_jobs": save_result.get("total_jobs", 0),
    }


def _linkedin_workspace_defaults() -> dict:
    """Non-secret defaults from .env/config and apply_answers.json for the extension."""
    defaults: dict = {
        "default_queries": [
            "business analyst",
            "data analyst",
            "associate business analyst",
            "product analyst",
            "bi analyst",
        ],
        "all_queries": [],
        "location": "India",
        "max_experience": 1,
        "profile": {},
        "answers": [],
    }
    try:
        from config import load_settings as load_jobhunt_settings

        s = load_jobhunt_settings()
        if s.search_queries:
            defaults["all_queries"] = list(s.search_queries)
            defaults["default_queries"] = list(s.search_queries[:5])
        if s.jooble_location:
            defaults["location"] = s.jooble_location
        defaults["max_experience"] = s.profile.max_experience
        defaults["profile"] = {
            "name": s.profile.name,
            "email": s.profile.email,
            "headline": s.profile.headline,
            "github": s.profile.github,
            "linkedin": s.profile.linkedin,
        }
    except Exception:
        pass
    if ANSWERS_FILE.exists():
        try:
            ans_data = json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))
            if isinstance(ans_data.get("answers"), list):
                defaults["answers"] = ans_data["answers"]
        except Exception:
            pass
    return defaults


def _handle_easy_apply_outcome(payload: dict) -> dict:
    is_applied = bool(payload.get("applied")) or str(payload.get("status") or "").upper() == "APPLIED"
    if is_applied:
        res = _sync_to_workspace({**payload, "easyApply": True, "status": "APPLIED"})
        return {**res, "outcome": "applied"}

    from updater.sync_jobs import record_easy_apply_issue

    res = record_easy_apply_issue(payload, write_csv=True, inject=True)
    _schedule_sqlite_rebuild()
    return {**res, "outcome": "issue", "applied": False}


def _record_feed_outcome(payload: dict) -> dict:
    result = payload.get("result") or NOT_FINISHED
    if result not in OUTCOMES:
        result = NOT_FINISHED

    req_job_id = (payload.get("job_id") or "").strip()
    company = (payload.get("company") or "Company").strip()
    role = (payload.get("role") or "Role").strip()
    url = (payload.get("url") or "").strip()
    reason = (payload.get("reason") or "").strip()
    how = (payload.get("how") or "chrome-extension verified submission").strip()
    if result != APPLIED and _ALREADY_APPLIED_RX.search(reason):
        result = APPLIED
        if not payload.get("how"):
            how = "chrome-extension verified (already submitted)"
    resume = (payload.get("resume") or "").strip()
    unanswered = payload.get("unanswered") or []
    filled = payload.get("filled") or []

    csv_store = CsvStore(JOBS_CSV)
    all_jobs = csv_store.load()
    matched_ids = _find_matching_job_ids(all_jobs, job_id=req_job_id, url=url, company=company, role=role)
    job_id = matched_ids[0] if matched_ids else (req_job_id or make_job_id(company, role, url))

    job = all_jobs.get(job_id)
    if job is None:
        job = Job(
            job_id=job_id,
            company=company,
            role=role,
            source=payload.get("site") or "browser",
            job_url=url,
            location=payload.get("location") or "",
            decision=Decision.APPLY.value,
            score=int(payload.get("score") or 80),
        )
        all_jobs[job_id] = job

    if payload.get("extracted_description") and len(payload["extracted_description"]) > len(job.description or ""):
        job.description = payload["extracted_description"]
    if payload.get("extracted_location") and not job.location:
        job.location = payload["extracted_location"]

    # Update status strictly when submission confirmation was actually verified.
    if result == APPLIED:
        job.status = JobStatus.APPLIED.value
        if (job.notes or "").startswith(("[couldnt]", "[not_finished]")):
            job.notes = how or "Applied via Chrome Agent"
        record_mark(DATA_DIR, job_id, JobStatus.APPLIED.value, "chrome extension verified")
        _mark_siblings_applied(all_jobs, url or job.job_url, "chrome extension verified sibling", job_id=job_id)
    elif result == COULDNT and _is_closed_reason(reason):
        job.verification = Verification.CLOSED.value
        job.notes = f"Closed/Expired during browser run: {reason}"[:400]
        _mark_siblings_closed(all_jobs, url or job.job_url, reason, job_id=job_id)
    elif reason:
        job.notes = f"[{result}] {reason}"[:400]

    job.touch()
    csv_store.save(all_jobs)
    _invalidate_jobs_cache()
    _schedule_sqlite_rebuild()

    log = ApplicationLog(APPLICATIONS_FILE)
    log.add(
        job,
        result=result,
        reason=reason,
        how=how,
        unanswered=unanswered,
        filled=filled,
        resume=resume,
    )
    if DRAFTS_DIR.exists():
        refresh_applied(DRAFTS_DIR, report_data(all_jobs, log))
        _sync_report_card_marks(DRAFTS_DIR, all_jobs)

    return {"recorded": True, "job_id": job_id, "result": result}


class SyncHandler(BaseHTTPRequestHandler):
    def _set_cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept")
        self.send_header("Access-Control-Allow-Private-Network", "true")

    def _send_json(self, code: int, data: dict):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self._set_cors_headers()
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _send_html(self, code: int, body: bytes):
        try:
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._set_cors_headers()
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self._set_cors_headers()
        self.end_headers()

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)

        if parsed.path == "/api/status":
            if not _WARMUP_DONE.is_set():
                self._send_json(200, {
                    "status": "online",
                    "ready": False,
                    "warmup_error": _WARMUP_ERROR,
                    "total_jobs": 0,
                    "queued_feed": 0,
                    "direct_no_login": 0,
                    "resumes_total": len(_CATALOG_CACHE["items"]),
                    "tailored_resumes": 0,
                    "base_resumes": 0,
                    "capabilities": _SERVER_CAPABILITIES,
                    "started_at": _SERVER_STARTED_AT,
                })
                return
            catalog = _build_resume_catalog()
            csv_mtime = JOBS_CSV.stat().st_mtime if JOBS_CSV.exists() else 0.0
            app_mtime = APPLICATIONS_FILE.stat().st_mtime if APPLICATIONS_FILE.exists() else 0.0
            cache_key = (str(JOBS_CSV), csv_mtime, str(APPLICATIONS_FILE), app_mtime, len(catalog))
            with _STATUS_CACHE_LOCK:
                if _STATUS_CACHE["key"] == cache_key and _STATUS_CACHE["data"] is not None:
                    self._send_json(200, _STATUS_CACHE["data"])
                    return
            with _STATE_LOCK:
                all_jobs = _load_jobs_cached()
                latest = ApplicationLog(APPLICATIONS_FILE).latest()
                all_queued = _active_feed_jobs(limit=None, direct_only=False, all_jobs=all_jobs, latest=latest)
                queued_feed = len(all_queued)
                direct_no_login = sum(1 for j in all_queued if is_direct_no_login_job(j))
            tailored_count = sum(1 for x in catalog if x["kind"] == "tailored")
            status_body = {
                "status": "online",
                "ready": True,
                "warmup_error": _WARMUP_ERROR,
                "total_jobs": len(all_jobs),
                "queued_feed": queued_feed,
                "direct_no_login": direct_no_login,
                "resumes_total": len(catalog),
                "tailored_resumes": tailored_count,
                "base_resumes": len(catalog) - tailored_count,
                "capabilities": _SERVER_CAPABILITIES,
                "started_at": _SERVER_STARTED_AT,
            }
            with _STATUS_CACHE_LOCK:
                _STATUS_CACHE["key"] = cache_key
                _STATUS_CACHE["data"] = status_body
            self._send_json(200, status_body)
            return

        if parsed.path == "/health":
            self._send_json(200, {
                "status": "online",
                "ready": _WARMUP_DONE.is_set(),
                "source": "jobhunt-sync-server",
                "capabilities": _SERVER_CAPABILITIES,
                "started_at": _SERVER_STARTED_AT,
            })
            return

        if parsed.path == "/api/linkedin/providers":
            try:
                from updater import llm_verify

                providers = llm_verify.provider_status()
                error = ""
            except Exception as exc:  # noqa: BLE001 - provider status must never break the server
                providers = []
                error = str(exc)
            self._send_json(200, {"providers": providers, "error": error})
            return

        if parsed.path == "/api/linkedin/settings":
            try:
                from updater.sync_jobs import load_settings

                self._send_json(200, {
                    "settings": load_settings(),
                    "defaults": _linkedin_workspace_defaults(),
                })
            except Exception as exc:  # noqa: BLE001
                self._send_json(200, {"settings": {}, "defaults": _linkedin_workspace_defaults(), "error": str(exc)})
            return

        if parsed.path == "/report":
            report = DRAFTS_DIR / "REPORT-latest.html"
            if not report.exists():
                self._send_json(404, {"error": "Report not found"})
                return
            self._send_html(200, report.read_bytes())
            return

        if parsed.path == "/api/resumes":
            q = (params.get("q") or [""])[0].strip().lower()
            try:
                limit = max(1, min(1000, int((params.get("limit") or ["750"])[0])))
            except ValueError:
                limit = 750
            catalog = _build_resume_catalog()
            tailored_count = sum(1 for x in catalog if x["kind"] == "tailored")
            filtered = [
                {k: v for k, v in item.items() if k != "clean_url"}
                for item in catalog
                if not q or q in item["filename"].lower() or q in item["company"].lower() or q in item["role"].lower() or any(q in kw.lower() for kw in item["keywords"])
            ][:limit]
            self._send_json(200, {
                "total": len(catalog),
                "tailored_count": tailored_count,
                "base_count": len(catalog) - tailored_count,
                "count": len(filtered),
                "resumes": filtered,
            })
            return

        if parsed.path == "/api/feed":
            _WARMUP_DONE.wait(timeout=15.0)
            try:
                limit = max(1, min(100, int((params.get("limit") or ["25"])[0])))
            except ValueError:
                limit = 25
            direct_flag = (params.get("direct_only") or ["1"])[0].lower() not in ("0", "false", "no")
            with _STATE_LOCK:
                all_jobs = _load_jobs_cached()
                latest = ApplicationLog(APPLICATIONS_FILE).latest()
                all_queued = _active_feed_jobs(limit=None, direct_only=False, all_jobs=all_jobs, latest=latest)
                direct_queued = [j for j in all_queued if is_direct_no_login_job(j)]
                jobs = (direct_queued if direct_flag else all_queued)[:limit]
            answers = {}
            if ANSWERS_FILE.exists():
                try:
                    answers = json.loads(ANSWERS_FILE.read_text(encoding="utf-8"))
                except Exception:
                    answers = {}
            payload = {
                "direct_only": direct_flag,
                "direct_total": len(direct_queued),
                "queued_total": len(all_queued),
                "jobs": [
                    {
                        "job_id": j.job_id,
                        "company": j.company,
                        "role": j.role,
                        "score": j.score,
                        "location": j.location,
                        "job_url": j.job_url,
                        "form_url": form_url(j.job_url, site_of(j.job_url)),
                        "ats_site": site_of(j.job_url) or urlparse(j.job_url).netloc.lower(),
                        "source": j.source,
                        "reason": j.reason,
                        "experience": j.experience,
                        "matched_skills": j.matched_skills,
                        "tailored_resume": j.tailored_resume,
                        "resume_file": j.resume_file,
                        "description": (j.description or "")[:1500],
                    }
                    for j in jobs
                ],
                "answers": answers.get("answers", []),
                "default_resume": str(DEFAULT_RESUME) if DEFAULT_RESUME.exists() else "",
            }
            self._send_json(200, payload)
            return

        if parsed.path == "/api/resume":
            with _STATE_LOCK:
                res_path, reason, meta = _resolve_resume_details(
                    job_id=(params.get("job_id") or [""])[0],
                    raw_path=(params.get("path") or [""])[0],
                    url=(params.get("url") or [""])[0],
                    tab_url=(params.get("tab_url") or [""])[0],
                    company=(params.get("company") or [""])[0],
                    role=(params.get("role") or [""])[0],
                    skills=(params.get("skills") or [""])[0],
                    filename=(params.get("filename") or [""])[0],
                )
            if not res_path:
                self._send_json(404, {"error": "Resume PDF not found"})
                return
            data_b64 = base64.b64encode(res_path.read_bytes()).decode("ascii")
            self._send_json(200, {
                "filename": res_path.name,
                "mimeType": "application/pdf",
                "base64": data_b64,
                "path": str(res_path),
                "kind": meta.get("kind", ""),
                "company": meta.get("company", ""),
                "role": meta.get("role", ""),
                "match_reason": reason,
            })
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        raw_len = self.headers.get("Content-Length")
        try:
            content_length = int(raw_len or 0)
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return
        if content_length < 0:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return
        body = self.rfile.read(content_length)
        try:
            payload = json.loads(body.decode("utf-8"))
        except Exception as e:
            self._send_json(400, {"error": f"Invalid JSON: {e}"})
            return

        if parsed.path == "/api/linkedin/check":
            try:
                from updater.sync_jobs import check_payload

                with _STATE_LOCK:
                    result = check_payload(payload)
                self._send_json(200, result)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path in ("/api/linkedin/recommended", "/api/linkedin/sync"):
            try:
                from updater.sync_jobs import sync_payload

                with _STATE_LOCK:
                    result = sync_payload(payload, dry_run=bool(payload.get("dry_run")))
                print(
                    f"[LinkedIn] added={result['added']} duplicates={result['duplicates']} "
                    f"rejected={result['rejected']} dry_run={result.get('dry_run')} "
                    f"report={result['report_path']}"
                )
                self._send_json(200, result)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path == "/api/save_job":
            try:
                with _STATE_LOCK:
                    result = _sync_to_workspace(payload)
                print(
                    f"[Sync] {payload.get('title')} at {payload.get('company')} -> jobs.csv/jobs.db "
                    f"(Special: {result['special_mention']})"
                )
                self._send_json(200, result)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path == "/api/linkedin/harvest":
            try:
                with _STATE_LOCK:
                    result = _harvest_linkedin_job(payload)
                print(
                    f"[Harvest] {payload.get('title')} at {payload.get('company')} -> "
                    f"resume={bool(result.get('resume'))} applied={result.get('applied')}"
                )
                self._send_json(200, result)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path == "/api/linkedin/easy_apply_outcome":
            try:
                with _STATE_LOCK:
                    result = _handle_easy_apply_outcome(payload)
                print(
                    f"[EasyApply] {payload.get('title')} at {payload.get('company')} -> "
                    f"{result.get('outcome')} ({result.get('reason') or 'submitted'})"
                )
                self._send_json(200, result)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        if parsed.path == "/api/record_outcome":
            try:
                with _STATE_LOCK:
                    result = _record_feed_outcome(payload)
                print(f"[Outcome] {payload.get('role')} at {payload.get('company')} -> {result['result']}")
                self._send_json(200, result)
            except Exception as e:
                self._send_json(400, {"error": str(e)})
            return

        self._send_json(404, {"error": "Not found"})

    def log_message(self, format, *args):
        return


class _SyncHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = sys.platform != "win32"


def _startup_warmup() -> None:
    global _WARMUP_ERROR
    try:
        catalog = _build_resume_catalog(force=True)
        _reconcile_applied_state_on_startup()
        print(f"Sync server ready ({len(catalog)} resumes indexed)")
    except Exception as exc:
        _WARMUP_ERROR = str(exc)
        print(f"[Warmup Error] {exc}", file=sys.stderr)
    finally:
        _WARMUP_DONE.set()


def main():
    _WARMUP_DONE.clear()
    try:
        server = _SyncHTTPServer((HOST, PORT), SyncHandler)
    except OSError as exc:
        print(
            f"Cannot bind http://{HOST}:{PORT} ({exc}). "
            "Is tools/sync_server.py already running?",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc

    print(f"🚀 Jobhunt Sync Server listening on http://{HOST}:{PORT} (warming up index in background...)")
    threading.Thread(target=_startup_warmup, name="sync-warmup", daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping sync server.")
        server.server_close()


if __name__ == "__main__":
    main()
