"""Trusted fallback URLs for listings the agent cannot verify.

When a posting link cannot be opened or confirmed (an aggregator such as
LinkedIn or Naukri, a bot check, a rate-limited Workday tenant), the report
still has to give the reader a way forward: a link to the employer's own
careers page with the search term already filled in.

The URL is built only from sources that are known to belong to the employer:

  1. the job's own link, when it is on a job system the agent can read
  2. the Workday boards configured in WORKDAY_BOARDS
  3. COMPANY_DOMAINS in .env
  4. data/employers/priority_employers.csv
  5. data/employers/reference_companies.csv
  6. data/employers/company_portals.csv, with your own my_careers_links.xlsx
  7. the LLM, as a last resort, for the company's official domain only

The last step is deliberately last and deliberately bounded: a domain the
model guessed is labelled as unverified, and only a few calls are made
(FALLBACK_LLM_MAX_CALLS, 10 by default).

The URL shapes are the ones the job systems themselves use, not a guess:

  Workday         https://<tenant>.wdN.myworkdayjobs.com/<site>?q=<terms>
  Greenhouse      https://job-boards.greenhouse.io/<board>?keyword=<terms>
  Lever           https://jobs.lever.co/<slug>?query=<terms>
  Ashby           https://jobs.ashbyhq.com/<slug>?q=<terms>
  SmartRecruiters https://jobs.smartrecruiters.com/<org>?search=<terms>
  anything else   https://www.bing.com/search?q=site:<domain>+<terms>
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote_plus, urlparse

from core.employers import norm

# Hosts that only ever list other people's vacancies. A link to one of these
# is not an answer to "where does this employer hire?", so they are never used
# as a fallback domain, whatever the LLM or a data file says.
NO_FALLBACK_HOSTS = frozenset({
    "linkedin.com", "naukri.com", "indeed.com", "jooble.org", "jooble.com",
    "adzuna.in", "adzuna.com", "glassdoor.co.in", "glassdoor.com",
    "monsterindia.com", "foundit.in", "shine.com", "jobright.ai",
    "unstop.com", "cutshort.io", "internshala.com", "wellfound.com",
    "apna.co", "jobstreet.com", "timesjobs.com", "careerjet.com",
    "ziprecruiter.com", "simplyhired.com", "dice.com", "angel.co",
    "freshteam.com", "hire.zoominfo.com",
})

# Domains the model is allowed to suggest: a dot and a real top-level domain.
_DOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*\.[a-z]{2,24}$")
_LOCALE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2})?$")
_WORKDAY_HOST = re.compile(r"^([\w-]+)\.(wd\d+)\.myworkdayjobs\.com$")

ATS_KINDS = ("workday", "greenhouse", "lever", "ashby", "smartrecruiters")


@dataclass(frozen=True)
class FallbackTarget:
    """Where the fallback link should point, and how that board searches."""

    kind: str      # workday|greenhouse|lever|ashby|smartrecruiters|generic|search
    host: str      # host or domain the link is built on
    board: str     # board, site or slug; the full URL when kind is "search"
    param: str     # query parameter the board searches with
    source: str    # where this target came from, shown to the reader


# -- small helpers -----------------------------------------------------------------------

def _host(url: str) -> str:
    """Hostname of a URL, lower case, without the www prefix."""
    text = str(url or "").strip()
    if not text:
        return ""
    if "//" not in text:
        text = "https://" + text
    try:
        host = (urlparse(text).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def is_blocked_host(host: str) -> bool:
    """True for aggregators, which never make a useful fallback domain."""
    host = (host or "").lower().strip()
    if not host:
        return True
    return any(host == h or host.endswith("." + h) for h in NO_FALLBACK_HOSTS)


def _valid_domain(host: str) -> bool:
    return bool(host) and not is_blocked_host(host) and bool(_DOMAIN.match(host))


def _looks_like_url(text: str) -> bool:
    text = (text or "").strip().lower()
    return text.startswith("http://") or text.startswith("https://")


def _segments(path: str) -> list[str]:
    return [s for s in (path or "").split("/") if s]


def _company_matches(left: str, right: str) -> bool:
    """True when two employer names are the same company, loosely."""
    a, b = norm(left), norm(right)
    if not a or not b:
        return False
    return a == b or a.startswith(b + " ") or b.startswith(a + " ")


def _query_terms(job) -> str:
    """The words a reader would type on the employer's own search box."""
    role = " ".join((getattr(job, "role", "") or "").split())
    if not role:
        role = " ".join((getattr(job, "company", "") or "").split())
    return role or "jobs"


# -- targets from a single URL or feed ----------------------------------------------------

def _target_from_workday(host: str, path: str, source: str) -> FallbackTarget | None:
    m = _WORKDAY_HOST.match(host)
    if not m:
        return None
    segments = [s for s in _segments(path) if not _LOCALE.match(s)]
    if not segments:
        return None
    return FallbackTarget("workday", f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com",
                          segments[0], "q", source)


def _target_from_path(kind: str, host: str, path: str, source: str) -> FallbackTarget | None:
    segments = _segments(path)
    if not segments:
        return None
    board = segments[0]
    if kind == "greenhouse":
        return FallbackTarget("greenhouse", "job-boards.greenhouse.io", board.lower(), "keyword", source)
    if kind == "lever":
        return FallbackTarget("lever", "jobs.lever.co", board.lower(), "query", source)
    if kind == "ashby":
        return FallbackTarget("ashby", "jobs.ashbyhq.com", board.lower(), "q", source)
    if kind == "smartrecruiters":
        return FallbackTarget("smartrecruiters", "jobs.smartrecruiters.com", board, "search", source)
    return None


def _target_from_url(url: str, source: str) -> FallbackTarget | None:
    """A target for one careers or posting URL, when that URL is trustworthy."""
    text = (url or "").strip()
    if not text:
        return None
    if not _looks_like_url(text):
        text = "https://" + text
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if not host or is_blocked_host(host):
        return None
    path = parsed.path or ""
    bare = host[4:] if host.startswith("www.") else host
    target = _target_from_workday(bare, path, source)
    if target:
        return target
    if bare.endswith("greenhouse.io"):
        return _target_from_path("greenhouse", bare, path, source)
    if bare == "jobs.lever.co" or bare.endswith(".lever.co"):
        return _target_from_path("lever", bare, path, source)
    if bare == "jobs.ashbyhq.com" or bare.endswith(".ashbyhq.com"):
        return _target_from_path("ashby", bare, path, source)
    if bare.endswith("smartrecruiters.com"):
        return _target_from_path("smartrecruiters", bare, path, source)
    if not _valid_domain(bare):
        return None
    return FallbackTarget("generic", bare, "", "", source)


def _target_from_feed(feed: str, source: str) -> FallbackTarget | None:
    """A target for an "kind:target" agent feed, e.g. "greenhouse:capco"."""
    feed = (feed or "").strip()
    if not feed:
        return None
    kind, _, rest = feed.partition(":")
    kind, rest = kind.strip().lower(), rest.strip()
    if not rest:
        return None
    if kind == "workday":
        return _target_from_url(rest, source)
    if kind in ("greenhouse", "lever", "ashby", "smartrecruiters"):
        slug = rest.rstrip("/").split("/")[0]
        if not slug or is_blocked_host(slug):
            return None
        return _target_from_path(kind, "", f"/{slug}", source)
    if _looks_like_url(rest):
        return _target_from_url(rest, source)
    return None


# -- company sources ---------------------------------------------------------------------

_index_memo: dict = {}


def _read_rows(path) -> list[dict]:
    """CSV rows, re-read only when the file changed."""
    p = Path(path) if path else None
    if not p or not p.exists():
        return []
    try:
        stamp = p.stat().st_mtime
    except OSError:
        return []
    memo = _index_memo.get(str(p))
    if memo and memo[0] == stamp:
        return memo[1]
    try:
        with p.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        rows = []
    _index_memo[str(p)] = (stamp, rows)
    return rows


def _index_for(path) -> dict[str, list[tuple[str, dict]]]:
    """Rows of a company file, bucketed by the first word of the company name."""
    buckets: dict[str, list[tuple[str, dict]]] = {}
    for row in _read_rows(path):
        company = (row.get("Company") or "").strip()
        key = norm(company)
        if not key:
            continue
        buckets.setdefault(key.split()[0], []).append((key, row))
    return buckets


def _lookup(index: dict, company: str) -> dict | None:
    """The row of a company file that matches this employer, best match first."""
    key = norm(company)
    if not key:
        return None
    best: tuple[str, dict] | None = None
    for candidate, row in index.get(key.split()[0], []):
        if candidate == key:
            return row
        if key.startswith(candidate + " ") or candidate.startswith(key + " "):
            if best is None or len(candidate) > len(best[0]):
                best = (candidate, row)
    return best[1] if best else None


def _from_workday_boards(settings, company: str) -> FallbackTarget | None:
    for entry in getattr(settings, "workday_boards", []) or []:
        text = str(entry).strip()
        if not text:
            continue
        name, sep, rest = text.partition("=")
        url = rest.strip() if sep and _looks_like_url(rest) else text
        if sep and rest.strip() and not _looks_like_url(rest):
            continue
        if name.strip() and not _company_matches(name, company):
            continue
        target = _target_from_url(url, "the Workday board in your WORKDAY_BOARDS list")
        if target and target.kind == "workday":
            return target
    return None


def _from_company_domains(settings, company: str) -> FallbackTarget | None:
    domains = getattr(settings, "company_domains", {}) or {}
    for name, value in domains.items():
        if not _company_matches(str(name), company):
            continue
        raw = str(value or "").strip()
        if not raw:
            continue
        host = _host(raw) or raw.lower()
        if not _valid_domain(host):
            continue
        return FallbackTarget("generic", host, "", "", "the domain in your COMPANY_DOMAINS list")
    return None


def _from_priority(settings, company: str) -> FallbackTarget | None:
    row = _lookup(_index_for(getattr(settings, "priority_employers_file", None)), company)
    if not row:
        return None
    target = _target_from_feed(row.get("Agent feed") or "", "the priority employer list")
    if target:
        return target
    target = _target_from_url(row.get("Verified official career portal") or "",
                              "the verified career portal in the priority employer list")
    if target:
        return target
    return _target_from_url(row.get("Official website") or "",
                            "the official website in the priority employer list")


def _from_reference(settings, company: str) -> FallbackTarget | None:
    row = _lookup(_index_for(getattr(settings, "reference_companies_file", None)), company)
    if not row:
        return None
    return _target_from_feed(row.get("Agent feed") or "", "the reference company list")


def _from_portals(settings, company: str) -> FallbackTarget | None:
    try:
        from core.portals import merged_portal_rows

        rows = merged_portal_rows(settings)
    except Exception:  # noqa: BLE001 - a broken link file must not stop a run
        rows = []
    buckets: dict[str, list[tuple[str, dict]]] = {}
    for row in rows:
        key = norm((row.get("Company") or "").strip())
        if key:
            buckets.setdefault(key.split()[0], []).append((key, row))
    row = _lookup(buckets, company)
    if not row:
        return None
    target = _target_from_feed(row.get("Agent feed") or "", "the company portal list")
    if target:
        return target
    target = _target_from_url(row.get("Careers portal") or "",
                              "the careers portal in the company portal list")
    if target:
        return target
    return _target_from_url(row.get("Official website") or "",
                            "the official website in the company portal list")


def company_target(job, settings) -> FallbackTarget | None:
    """The employer's own careers board, from the files and settings you own."""
    company = getattr(job, "company", "") or ""
    for finder in (_from_workday_boards, _from_company_domains, _from_priority,
                   _from_reference, _from_portals):
        try:
            target = finder(settings, company)
        except Exception:  # noqa: BLE001 - one broken source must not stop the rest
            target = None
        if target:
            return target
    return None


def resolve_employer_target(job, settings) -> FallbackTarget | None:
    """The best trusted target for this job, without asking the model."""
    own = _target_from_url(getattr(job, "job_url", "") or "",
                           "the employer's own job board, from the listing link")
    if own and own.kind in ATS_KINDS:
        return own
    return company_target(job, settings)


def resolve_employer_domain(job, settings) -> str:
    """The host of the employer's own careers page, or "" when unknown."""
    target = resolve_employer_target(job, settings)
    return target.host if target else ""


# -- URL building -------------------------------------------------------------------------

def build_fallback_url(job, settings, target: FallbackTarget | None = None) -> str:
    """The search URL on the employer's own site for this job."""
    target = target or resolve_employer_target(job, settings)
    if not target:
        return ""
    terms = _query_terms(job)
    if target.kind == "workday":
        return f"https://{target.host}/{target.board}?q={quote_plus(terms)}"
    if target.kind == "greenhouse":
        return f"https://job-boards.greenhouse.io/{target.board}?keyword={quote_plus(terms)}"
    if target.kind == "lever":
        return f"https://jobs.lever.co/{target.board}?query={quote_plus(terms)}"
    if target.kind == "ashby":
        return f"https://jobs.ashbyhq.com/{target.board}?q={quote_plus(terms)}"
    if target.kind == "smartrecruiters":
        return f"https://jobs.smartrecruiters.com/{target.board}?search={quote_plus(terms)}"
    if target.kind == "search":
        url = target.board
        if target.param and terms:
            joiner = "&" if "?" in url else "?"
            url = f"{url}{joiner}{target.param}={quote_plus(terms)}"
        return url
    if not target.host:
        return ""
    return f"https://www.bing.com/search?q={quote_plus(f'site:{target.host} {terms}')}"


# -- the LLM, as a last resort ------------------------------------------------------------

def _llm_target(job, settings, client) -> FallbackTarget | None:
    """Ask the model for the employer's own careers domain, then trust it a little."""
    try:
        from intelligence.llm import llm_suggest_target

        answer = llm_suggest_target(job, settings, client=client)
    except Exception:  # noqa: BLE001 - the model is optional, never required
        return None
    if not isinstance(answer, dict):
        return None
    source = "a domain the model suggested (unverified)"
    careers = str(answer.get("careers_url") or "").strip()
    search = str(answer.get("search_url") or "").strip()
    careers_host = _host(careers)
    search_host = _host(search)
    # A search URL on the employer's own host is the best answer: it lands the
    # reader on the employer's page with the search box already filled.
    if search and _valid_domain(search_host) and search_host in (careers_host, ""):
        return FallbackTarget("search", search_host, search, "", source)
    if careers and _valid_domain(careers_host):
        target = _target_from_url(careers, source)
        if target:
            return target
        return FallbackTarget("generic", careers_host, "", "", source)
    if search and _valid_domain(search_host):
        return FallbackTarget("search", search_host, search, "", source)
    return None


class FallbackResolver:
    """Attaches fallback links to jobs, with a budget for the model calls."""

    def __init__(self, settings, llm=None):
        self.settings = settings
        self.llm = llm
        self.max_calls = max(0, int(getattr(settings, "fallback_llm_max_calls", 10) or 0))
        self.calls = 0
        self._company_cache: dict[str, FallbackTarget | None] = {}

    def _may_call(self) -> bool:
        if self.llm is None:
            return False
        if self.max_calls and self.calls >= self.max_calls:
            return False
        self.calls += 1
        return True

    def target(self, job) -> FallbackTarget | None:
        own = _target_from_url(getattr(job, "job_url", "") or "",
                               "the employer's own job board, from the listing link")
        if own and own.kind in ATS_KINDS:
            return own
        key = norm(getattr(job, "company", "") or "")
        if key in self._company_cache:
            return self._company_cache[key]
        target = company_target(job, self.settings)
        if target is None and self._may_call():
            target = _llm_target(job, self.settings, self.llm)
        self._company_cache[key] = target
        return target

    def apply(self, job) -> str:
        """Set job.fallback_url and job.fallback_note; returns the URL."""
        if getattr(job, "fallback_url", ""):
            return job.fallback_url
        target = self.target(job)
        if not target:
            return ""
        url = build_fallback_url(job, self.settings, target)
        if not url:
            return ""
        job.fallback_url = url
        job.fallback_note = target.source
        return url


def needs_fallback(job) -> bool:
    """True when this listing needs a search link on the employer's own site.

    A listing needs one when the agent could not confirm it with the employer
    (uncertain or unchecked), or when its link points at an aggregator that
    shows other people's vacancies.
    """
    if getattr(job, "fallback_url", ""):
        return False
    if getattr(job, "verification", "") in ("closed", "expired"):
        return False
    if getattr(job, "verification", "") in ("uncertain", ""):
        return True
    host = _host(getattr(job, "job_url", "") or "")
    return bool(host and is_blocked_host(host))


def record_fallback(job, settings, llm=None, evidence: str = "") -> str:
    """Give one job a trusted fallback URL and say where it came from."""
    resolver = FallbackResolver(settings, llm)
    url = resolver.apply(job)
    if url and evidence:
        job.fallback_note = f"{job.fallback_note} ({evidence})"
    return url


if __name__ == "__main__":
    from config import load_settings

    s = load_settings()
    resolver = FallbackResolver(s)
    print(f"blocked hosts: {len(NO_FALLBACK_HOSTS)}")
    print(f"fallback LLM calls allowed: {resolver.max_calls}")
