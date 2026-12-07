"""Configuration. Everything the agent knows about you lives here.

Loaded once from .env at import time. No module should read os.environ
directly; they all take a Settings object so the whole thing stays testable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    def load_dotenv(*_a, **_k):
        return False

ROOT = Path(__file__).resolve().parent
# utf-8-sig tolerates a byte order mark, which Windows PowerShell 5.1 adds
# when a file is rewritten with Out-File or Set-Content -Encoding utf8.
load_dotenv(ROOT / ".env", encoding="utf-8-sig")

# Role-title variants searched on the aggregator APIs (Jooble, Adzuna) and on
# Workday boards when SEARCH_QUERIES is not set in .env. Ordered by how often
# they produce entry-level India vacancies, so a capped run spends its request
# budget on the productive ones first.
DEFAULT_SEARCH_QUERIES = (
    "business analyst,associate business analyst,junior business analyst,"
    "data analyst,associate data analyst,junior data analyst,"
    "business analytics,analytics associate,business intelligence analyst,"
    "reporting analyst,mis analyst,product analyst,business operations analyst,"
    "strategy analyst,strategy and operations analyst,consulting analyst,"
    "associate consultant,analytics consultant,management consulting analyst,"
    "technology consulting analyst,business research analyst,market research analyst,"
    "operations analyst,revenue analyst,graduate analyst,management trainee analytics,"
    "business analyst fresher,data analyst fresher"
)

# Shorter set for Workday boards, which are searched once per term per board.
DEFAULT_WORKDAY_TERMS = (
    "analyst,analytics,associate consultant,consulting analyst,"
    "business intelligence,graduate,trainee"
)


# Job lists published on GitHub that were checked on 2026-10-23: refreshed
# daily, with an apply link per row. jobright-ai lists are mostly US roles;
# the India filter drops those, and they cost no API calls to read.
DEFAULT_GITHUB_SHEETS = (
    "ruturaj1265/my-job-alerts:job_log.csv,"
    "adi0205/fresher-jobs:data/jobs.json,"
    "adi0205/fresher-jobs:data/manual-jobs.json,"
    "hedaprateek/fresher-jobs:jobs.json,"
    "ChaitanyaKhanna14/job-radar:docs/data/jobs.json,"
    "Athul-S-369/Placement_Pulse:categories/fresher-job/README.md,"
    "BASF=ZR-JT/BASF-Jobs_INDIA:data/basf_jobs_india.json,"
    "jobright-ai/2026-Business-Analyst-New-Grad:README.md,"
    "jobright-ai/2026-Data-Analysis-New-Grad:README.md,"
    "jobright-ai/2026-Consultant-New-Grad:README.md,"
    "jobright-ai/2026-Product-Management-New-Grad:README.md"
)
DEFAULT_GITHUB_QUERIES = (
    "business analyst jobs india,data analyst jobs india,fresher jobs india,"
    "off campus jobs india,analyst openings india"
)


def _list(name: str, default: str = "") -> list[str]:
    raw = os.getenv(name, default) or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def _lower_list(name: str, default: str = "") -> list[str]:
    return [p.lower() for p in _list(name, default)]


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


def _bool(name: str, default: bool = False) -> bool:
    raw = (os.getenv(name, "") or "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "y", "on"}


def _path(name: str, default: str) -> Path:
    p = Path(os.getenv(name, "") or default)
    return p if p.is_absolute() else (ROOT / p).resolve()


def _pairs(name: str) -> dict[str, str]:
    """Parse `a=1,b=2` into a dict. Used for COMPANY_DOMAINS."""
    out: dict[str, str] = {}
    for chunk in _list(name):
        if "=" not in chunk:
            continue
        key, _, value = chunk.partition("=")
        key, value = key.strip().lower(), value.strip()
        if key and value:
            out[key] = value
    return out


@dataclass
class Profile:
    """You, as the scorer and the LLM see you."""

    name: str = ""
    email: str = ""
    headline: str = ""
    github: str = ""
    linkedin: str = ""
    portfolio: str = ""
    resume_path: str = ""
    pitch: str = ""

    target_roles: list[str] = field(default_factory=list)
    exclude_roles: list[str] = field(default_factory=list)
    target_locations: list[str] = field(default_factory=list)
    min_experience: int = 0
    max_experience: int = 1
    core_skills: list[str] = field(default_factory=list)
    bonus_skills: list[str] = field(default_factory=list)
    dealbreakers: list[str] = field(default_factory=list)
    min_salary: int = 0
    salary_currency: str = "INR"

    def summary(self) -> str:
        """Compact profile blob handed to the LLM. Keep it short, it goes in
        every single prompt and long context makes local models wander."""
        bits = [
            f"Name: {self.name or 'the candidate'}",
            f"Focus: {self.headline}",
            f"Experience target: {self.min_experience}-{self.max_experience} years",
            f"Core skills: {', '.join(self.core_skills)}",
            f"Also knows: {', '.join(self.bonus_skills)}",
            f"Wants roles like: {', '.join(self.target_roles)}",
            f"Locations: {', '.join(self.target_locations)}",
        ]
        if self.pitch:
            bits.append(f"In their words: {self.pitch}")
        return "\n".join(b for b in bits if b.split(": ", 1)[-1].strip())


@dataclass
class Settings:
    profile: Profile

    enabled_collectors: list[str] = field(default_factory=list)
    greenhouse_boards: list[str] = field(default_factory=list)
    lever_boards: list[str] = field(default_factory=list)
    ashby_boards: list[str] = field(default_factory=list)
    workday_boards: list[str] = field(default_factory=list)
    smartrecruiters_boards: list[str] = field(default_factory=list)
    # "Company=kind:target" for Oracle, SuccessFactors, Phenom, iCIMS, Zoho, Keka,
    # Workable, BambooHR, Breezy, Jobvite, Teamtailor and Freshteam boards.
    other_feeds: list[str] = field(default_factory=list)
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    adzuna_country: str = "in"
    adzuna_queries: list[str] = field(default_factory=list)
    adzuna_max_days_old: int = 14
    jooble_key: str = ""
    jooble_location: str = "India"
    jooble_pages: int = 1
    search_queries: list[str] = field(default_factory=list)
    workday_terms: list[str] = field(default_factory=list)

    # GitHub job sheets (collectors/sheets.py)
    github_sheets: list[str] = field(default_factory=list)
    gemini_sheet_url: str = ""
    github_token: str = ""
    github_discover: bool = False
    github_search_queries: list[str] = field(default_factory=list)
    github_discover_max: int = 6

    # Priority employer list (core/employers.py, built by tools/build_priority_list.py)
    priority_employers_file: Path = ROOT / "data" / "employers" / "priority_employers.csv"
    reference_companies_file: Path = ROOT / "data" / "employers" / "reference_companies.csv"
    company_portals_file: Path = ROOT / "data" / "employers" / "company_portals.csv"
    my_careers_links_file: Path = ROOT / "data" / "employers" / "my_careers_links.xlsx"
    employer_rotation: bool = True
    # How long a run waits for a dropped internet connection before finishing
    # with what it has (the next run resumes the rest).
    net_wait_minutes: int = 10

    # Verification and freshness
    max_posting_age_days: int = 45
    verify_max_per_run: int = 60
    max_tailored_per_run: int = 0        # 0 = a tailored PDF for every job in the report

    blocked_companies: list[str] = field(default_factory=list)
    company_domains: dict = field(default_factory=dict)

    resume_dir: Path = ROOT / "resumes"
    resume_facts: Path = ROOT / "resume" / "facts.json"
    tailor_resumes: bool = True
    resume_library: bool = True        # write tailored resumes from the evidence-checked content library
    history_keep: int = 180

    apply_threshold: int = 70
    later_threshold: int = 50
    watch_threshold: int = 30
    llm_band_low: int = 40
    llm_band_high: int = 80

    ollama_host: str = "http://localhost:11434"
    ollama_model: str = "llama3.1:8b"
    ollama_timeout: int = 120
    llm_enabled: bool = True

    # NVIDIA NIM is the primary brain. Ollama settings above are kept only so
    # older .env files and callers do not break.
    nvidia_api_key: str = ""
    nvidia_api_url: str = "https://integrate.api.nvidia.com/v1/chat/completions"
    nvidia_fast_model: str = ""      # empty -> built-in fast tier
    nvidia_deep_model: str = ""      # empty -> built-in deep tier
    nvidia_timeout: int = 90
    llm_max_calls_per_run: int = 150
    fallback_llm_max_calls: int = 10
    llm_cache_file: Path = ROOT / "data" / "cache" / "llm_cache.json"
    llm_cache_enabled: bool = True
    auto_review: bool = False
    careers_llm_extract_max: int = 10

    draft_dir: Path = ROOT / "drafts"
    data_dir: Path = ROOT / "data"
    log_dir: Path = ROOT / "logs"
    max_drafts_per_run: int = 10
    rescore_after_days: int = 14

    # runtime flags, set by the CLI not by .env
    dry_run: bool = False
    verbose: bool = False

    @property
    def csv_path(self) -> Path:
        return self.data_dir / "jobs.csv"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jobs.db"

    @property
    def state_path(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def tailored_dir(self) -> Path:
        return self.draft_dir / "tailored-resumes"

    def ensure_dirs(self) -> None:
        for d in (self.draft_dir, self.data_dir, self.log_dir, self.tailored_dir,
                  Path(self.llm_cache_file).parent):
            d.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    profile = Profile(
        name=os.getenv("YOUR_NAME", "").strip(),
        email=os.getenv("YOUR_EMAIL", "").strip(),
        headline=os.getenv("YOUR_HEADLINE", "").strip(),
        github=os.getenv("YOUR_GITHUB", "").strip(),
        linkedin=os.getenv("YOUR_LINKEDIN", "").strip(),
        portfolio=os.getenv("YOUR_PORTFOLIO", "").strip(),
        resume_path=os.getenv("RESUME_PATH", "").strip(),
        pitch=os.getenv("YOUR_PITCH", "").strip(),
        target_roles=_list("TARGET_ROLES"),
        exclude_roles=_list("EXCLUDE_ROLES"),
        target_locations=_list("TARGET_LOCATIONS"),
        min_experience=_int("MIN_EXPERIENCE", 0),
        max_experience=_int("MAX_EXPERIENCE", 1),
        core_skills=_list("CORE_SKILLS"),
        bonus_skills=_list("BONUS_SKILLS"),
        dealbreakers=_list("DEALBREAKERS"),
        min_salary=_int("MIN_SALARY", 0),
        salary_currency=os.getenv("SALARY_CURRENCY", "INR").strip(),
    )

    s = Settings(
        profile=profile,
        enabled_collectors=_lower_list(
            "ENABLED_COLLECTORS",
            "workday,greenhouse,lever,ashby,smartrecruiters,hackernews",
        ),
        greenhouse_boards=_lower_list("GREENHOUSE_BOARDS"),
        lever_boards=_lower_list("LEVER_BOARDS"),
        ashby_boards=_lower_list("ASHBY_BOARDS"),
        workday_boards=_list("WORKDAY_BOARDS"),
        smartrecruiters_boards=_list("SMARTRECRUITERS_BOARDS"),
        other_feeds=_list("OTHER_FEEDS"),
        adzuna_app_id=os.getenv("ADZUNA_APP_ID", "").strip(),
        adzuna_app_key=os.getenv("ADZUNA_APP_KEY", "").strip(),
        adzuna_country=os.getenv("ADZUNA_COUNTRY", "in").strip().lower(),
        adzuna_queries=_list("ADZUNA_QUERIES"),
        adzuna_max_days_old=_int("ADZUNA_MAX_DAYS_OLD", 14),
        jooble_key=os.getenv("JOOBLE_KEY", "").strip().strip('"').strip("'"),
        jooble_location=os.getenv("JOOBLE_LOCATION", "India").strip() or "India",
        jooble_pages=max(1, _int("JOOBLE_PAGES", 1)),
        search_queries=_list("SEARCH_QUERIES", DEFAULT_SEARCH_QUERIES),
        workday_terms=_list("WORKDAY_TERMS", DEFAULT_WORKDAY_TERMS),
        github_sheets=_list("GITHUB_SHEETS", DEFAULT_GITHUB_SHEETS),
        gemini_sheet_url=os.getenv("GEMINI_SHEET_URL", "").strip().strip('"').strip("'"),
        github_token=os.getenv("GITHUB_TOKEN", "").strip().strip('"').strip("'"),
        github_discover=_bool("GITHUB_DISCOVER", True),
        github_search_queries=_list("GITHUB_SEARCH_QUERIES", DEFAULT_GITHUB_QUERIES),
        github_discover_max=_int("GITHUB_DISCOVER_MAX", 6),
        priority_employers_file=_path("PRIORITY_EMPLOYERS", "./data/employers/priority_employers.csv"),
        reference_companies_file=_path("REFERENCE_COMPANIES", "./data/employers/reference_companies.csv"),
        company_portals_file=_path("COMPANY_PORTALS", "./data/employers/company_portals.csv"),
        my_careers_links_file=_path("MY_CAREERS_LINKS", "./data/employers/my_careers_links.xlsx"),
        employer_rotation=_bool("EMPLOYER_ROTATION", True),
        net_wait_minutes=_int("NET_WAIT_MINUTES", 10),
        max_posting_age_days=_int("MAX_POSTING_AGE_DAYS", 45),
        verify_max_per_run=_int("VERIFY_MAX_PER_RUN", 60),
        max_tailored_per_run=_int("MAX_TAILORED_PER_RUN", 0),
        blocked_companies=_list("BLOCKED_COMPANIES"),
        company_domains=_pairs("COMPANY_DOMAINS"),
        resume_dir=_path("RESUME_DIR", "./resumes"),
        resume_facts=_path("RESUME_FACTS", "./resume/facts.json"),
        tailor_resumes=_bool("TAILOR_RESUMES", True),
        resume_library=_bool("RESUME_CONTENT_LIBRARY", True),
        history_keep=_int("HISTORY_KEEP", 180),
        apply_threshold=_int("APPLY_THRESHOLD", 70),
        later_threshold=_int("LATER_THRESHOLD", 50),
        watch_threshold=_int("WATCH_THRESHOLD", 30),
        llm_band_low=_int("LLM_BAND_LOW", 40),
        llm_band_high=_int("LLM_BAND_HIGH", 80),
        ollama_host=os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/"),
        ollama_model=os.getenv("OLLAMA_MODEL", "llama3.1:8b"),
        ollama_timeout=_int("OLLAMA_TIMEOUT", 120),
        llm_enabled=_bool("LLM_ENABLED", True),
        nvidia_api_key=os.getenv("NVIDIA_API_KEY", "").strip().strip('"').strip("'"),
        nvidia_api_url=os.getenv(
            "NVIDIA_API_URL", "https://integrate.api.nvidia.com/v1/chat/completions"
        ).strip() or "https://integrate.api.nvidia.com/v1/chat/completions",
        nvidia_fast_model=os.getenv("NVIDIA_FAST_MODEL", "").strip(),
        nvidia_deep_model=os.getenv("NVIDIA_DEEP_MODEL", "").strip(),
        nvidia_timeout=_int("NVIDIA_TIMEOUT", 90),
        llm_max_calls_per_run=_int("LLM_MAX_CALLS_PER_RUN", 150),
        fallback_llm_max_calls=_int("FALLBACK_LLM_MAX_CALLS", 10),
        llm_cache_file=_path("LLM_CACHE_FILE", "./data/cache/llm_cache.json"),
        llm_cache_enabled=_bool("LLM_CACHE", True),
        auto_review=_bool("AUTO_REVIEW", False),
        careers_llm_extract_max=_int("CAREERS_LLM_EXTRACT_MAX", 10),

        draft_dir=_path("DRAFT_DIR", "./drafts"),
        data_dir=_path("DATA_DIR", "./data"),
        log_dir=_path("LOG_DIR", "./logs"),
        max_drafts_per_run=_int("MAX_DRAFTS_PER_RUN", 10),
        rescore_after_days=_int("RESCORE_AFTER_DAYS", 14),
    )
    return s


def config_problems(s: Settings) -> list[str]:
    """Things that will make the agent useless if left unset. Surfaced by
    `jobhunt doctor` rather than crashing mid-pipeline."""
    out = []
    p = s.profile
    if not p.name:
        out.append("YOUR_NAME is empty, drafts will be unsigned")
    if not p.email:
        out.append("YOUR_EMAIL is empty, drafts will have no reply address")
    if not p.core_skills:
        out.append("CORE_SKILLS is empty, skill scoring will always return 0")
    if not p.target_roles:
        out.append("TARGET_ROLES is empty, role scoring will always return 0")
    if not p.target_locations:
        out.append("TARGET_LOCATIONS is empty, every job will lose location points")
    if not s.enabled_collectors:
        out.append("ENABLED_COLLECTORS is empty, nothing will be collected")
    if p.resume_path and not Path(p.resume_path).expanduser().exists():
        out.append(f"RESUME_PATH points at a missing file: {p.resume_path}")
    if not s.resume_facts.exists():
        out.append(
            f"RESUME_FACTS missing at {s.resume_facts}; resume matching and "
            f"tailoring will be disabled"
        )
    if s.tailor_resumes:
        from resume.latex import find_tectonic

        if find_tectonic() is None:
            out.append(
                "Tectonic (the LaTeX engine for tailored resumes) not found at "
                "tools/tectonic/tectonic.exe; set TECTONIC or tailored PDFs will be skipped"
            )
    if "adzuna" in s.enabled_collectors and not (s.adzuna_app_id and s.adzuna_app_key):
        out.append(
            "adzuna is enabled but ADZUNA_APP_ID/ADZUNA_APP_KEY are unset; "
            "get a free key at https://developer.adzuna.com/"
        )
    if "jooble" in s.enabled_collectors and not s.jooble_key:
        out.append(
            "jooble is enabled but JOOBLE_KEY is unset; request a free key at "
            "https://jooble.org/api/about"
        )
    if "github_sheets" in s.enabled_collectors and not (s.github_sheets or s.github_discover):
        out.append("github_sheets is enabled but GITHUB_SHEETS is empty and GITHUB_DISCOVER is off")
    if "gemini_sheet" in s.enabled_collectors and not s.gemini_sheet_url:
        out.append("gemini_sheet is enabled but GEMINI_SHEET_URL is empty")
    if not s.blocked_companies:
        out.append("BLOCKED_COMPANIES is empty; your current employer will not be filtered")
    elif not any("predis" in b.lower() for b in s.blocked_companies):
        out.append("BLOCKED_COMPANIES does not include Predis.ai, your current employer")
    # Kinds the priority employer list feeds through its rotation count as configured.
    from_list: set[str] = set()
    if s.employer_rotation:
        try:
            from core.employers import EmployerList

            from core.employers import load_portal_rows

            from_list = {e.feed.split(":", 1)[0] for e in
                         EmployerList.load_all(s.priority_employers_file, s.reference_companies_file).employers if e.feed}
            from_list |= {r["Agent feed"].split(":", 1)[0] for r in load_portal_rows(s.company_portals_file)
                          if r.get("Agent feed")}
        except Exception:  # noqa: BLE001
            from_list = set()
    if s.employer_rotation and not s.priority_employers_file.exists():
        out.append(f"PRIORITY_EMPLOYERS file not found at {s.priority_employers_file}; employer rotation is off")
    boardless = [
        name for name, boards in (
            ("workday", s.workday_boards),
            ("greenhouse", s.greenhouse_boards),
            ("lever", s.lever_boards),
            ("ashby", s.ashby_boards),
            ("smartrecruiters", s.smartrecruiters_boards),
        )
        if name in s.enabled_collectors and not boards and name not in from_list
    ]
    if boardless:
        out.append(
            f"enabled but with no boards configured, so they return nothing: "
            f"{', '.join(boardless)}"
        )
    if s.later_threshold >= s.apply_threshold:
        out.append("LATER_THRESHOLD must be below APPLY_THRESHOLD")
    if s.watch_threshold >= s.later_threshold:
        out.append("WATCH_THRESHOLD must be below LATER_THRESHOLD")
    return out
