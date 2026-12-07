"""Hacker News "Ask HN: Who is hiring?" via the public Algolia API.

Worth its own file because it behaves differently from every other source and
is unusually valuable for your workflow: these posts are written by the hiring
engineer, not a recruiter, and they very often contain a direct email address.
Since you are sending manually, a real human address is the difference between
a reply and a black hole.

Format of a comment is loose. The convention is
    Company | Role | Location | Remote | Salary | contact@company.com
but real posts reorder it freely ("Lateral | Berlin, Germany | Onsite",
"Roblox | San Mateo, CA | Full Time | Engineers"). So the header is split on
pipes and each segment is classified by what it looks like: a place, a work
arrangement, an employment type, a salary, a URL, or a job title. Position
is only a tie breaker.

Disabled in .env for this search: it returns mostly US software roles. The
parser is kept correct anyway.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

import httpx

from collectors.base import Collector, clip, looks_remote, strip_html
from core.models import Job

SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
ITEM = "https://hn.algolia.com/api/v1/items/{id}"

# --- header segment classification -----------------------------------------

_WORK_MODE = re.compile(
    r"^\s*(?:\(?\s*)?(remote|onsite|on-site|on site|hybrid|in[- ]office|wfh|"
    r"remote[- ]friendly|remote ok|remote only|fully remote|no remote|"
    r"remote \([^)]*\)|onsite \([^)]*\)|hybrid \([^)]*\))\s*\)?\s*$",
    re.I,
)
_EMPLOYMENT = re.compile(
    r"^\s*(full[- ]?time|part[- ]?time|contract(or)?|contract[- ]to[- ]hire|"
    r"freelance|internships?|intern|permanent|temporary|ft|pt|"
    r"full[- ]?time and contract|full[- ]?time, contract)\s*$",
    re.I,
)
_SALARY_SEG = re.compile(r"(\$|€|£|₹|\busd\b|\beur\b|\binr\b|\b\d{2,3}k\b|\bequity\b|\bsalary\b)", re.I)
_URL_SEG = re.compile(r"(https?://|www\.|\.(com|io|ai|co|org|net|dev)\b)", re.I)
_EMAIL_SEG = re.compile(r"@")
_VISA = re.compile(r"\b(visa|sponsorship|relocation)\b", re.I)

_PLACE_WORDS = (
    "remote", "usa", "us only", "u.s.", "united states", "canada", "uk", "united kingdom",
    "europe", "eu", "emea", "apac", "latam", "americas", "germany", "france", "netherlands",
    "india", "singapore", "australia", "japan", "spain", "portugal", "poland", "sweden",
    "switzerland", "ireland", "israel", "brazil", "mexico", "anywhere", "worldwide",
    "global", "bay area", "nyc", "sf", "london", "berlin", "paris", "amsterdam",
    "new york", "san francisco", "seattle", "boston", "austin", "chicago", "denver",
    "los angeles", "toronto", "vancouver", "dublin", "munich", "zurich", "stockholm",
    "bangalore", "bengaluru", "mumbai", "pune", "hyderabad", "delhi", "tel aviv",
    "sydney", "melbourne", "tokyo", "san mateo", "palo alto", "mountain view",
    "menlo park", "redwood city", "oakland", "cambridge", "washington", "atlanta",
    "miami", "philadelphia", "pittsburgh", "portland", "salt lake", "dc",
)
# "Berlin, Germany", "San Mateo, CA", "Austin, TX", "Remote (US)"
_CITY_REGION = re.compile(r"^[A-Z][A-Za-z .'-]+,\s*([A-Z]{2}|[A-Z][a-z]+(?: [A-Z][a-z]+)*)\b")

_ROLE_WORDS = re.compile(
    r"\b(engineer|engineers|developer|developers|scientist|analyst|analysts|designer|"
    r"manager|lead|head|director|architect|sre|devops|founding|staff|senior|junior|"
    r"intern|recruiter|product|marketing|sales|operations|ops|support|consultant|"
    r"researcher|writer|accountant|associate|specialist|administrator|technician|"
    r"full[- ]?stack|front[- ]?end|back[- ]?end|backend|frontend|ml|ai|data|"
    r"mobile|ios|android|qa|security|infrastructure|platform|roles|positions|multiple)\b",
    re.I,
)


def classify_segment(seg: str) -> str:
    """Label one pipe-separated header segment.

    Returns one of: email, url, salary, mode, employment, visa, location,
    role, other. Work mode and employment type are checked before location,
    so "Onsite" and "Full Time" can never be stored as a location or a role.
    """
    s = seg.strip()
    low = s.lower()
    if not s:
        return "other"
    if _EMAIL_SEG.search(s):
        return "email"
    if _URL_SEG.search(s) and " " not in s.strip():
        return "url"
    if _WORK_MODE.match(s):
        return "mode"
    if _EMPLOYMENT.match(s):
        return "employment"
    if _SALARY_SEG.search(s) and re.search(r"\d", s):
        return "salary"
    if _VISA.search(s) and not _ROLE_WORDS.search(s):
        return "visa"
    padded = f" {re.sub(r'[^a-z0-9.]+', ' ', low)} "
    place_hit = any(f" {w} " in padded for w in _PLACE_WORDS)
    looks_city = bool(_CITY_REGION.match(s))
    role_hit = bool(_ROLE_WORDS.search(s))
    if (place_hit or looks_city) and not role_hit:
        return "location"
    if role_hit:
        return "role"
    if looks_city:
        return "location"
    return "other"


def parse_header(head: str) -> tuple[str, str, str, list[str]]:
    """Split a 'Company | ... | ...' header into (company, role, location, extras).

    The first segment is the company. Every later segment is classified on
    its own merits, so the order of role and location no longer matters.
    Work mode (Onsite, Remote, Hybrid) is kept in extras and also folded into
    the location when it is the only location information available, because
    "Remote" is a meaningful answer to "where is this job".
    """
    parts = [p.strip() for p in head.split("|") if p.strip()]
    if not parts:
        return "", "", "", []
    company = parts[0]
    roles: list[str] = []
    locations: list[str] = []
    modes: list[str] = []
    extras: list[str] = []
    for seg in parts[1:]:
        kind = classify_segment(seg)
        if kind == "role":
            roles.append(seg)
        elif kind == "location":
            locations.append(seg)
        elif kind == "mode":
            modes.append(seg)
            extras.append(seg)
        else:
            extras.append(seg)
    location = "; ".join(locations)
    if modes and not location:
        location = modes[0]
    elif modes and any("remote" in m.lower() for m in modes) and "remote" not in location.lower():
        location = f"{location} ({modes[0]})"
    role = roles[0] if roles else ""
    return company, role, location, extras

# Domain labels must have real characters so a sentence-ending period is not
# captured as part of the address.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
SALARY = re.compile(r"(?:\$|usd|inr|eur|₹|£)\s?([\d][\d,.]*)\s?(k|m)?", re.I)


def _money(text: str) -> tuple[int, int]:
    """Pull a rough salary range out of free text. Best effort only; a wrong
    guess here just means the salary rule abstains."""
    found: list[int] = []
    for amount, suffix in SALARY.findall(text or ""):
        try:
            n = float(amount.replace(",", ""))
        except ValueError:
            continue
        if suffix and suffix.lower() == "k":
            n *= 1_000
        elif suffix and suffix.lower() == "m":
            n *= 1_000_000
        if 1_000 <= n <= 100_000_000:
            found.append(int(n))
    if not found:
        return 0, 0
    return min(found), max(found)


class HackerNewsCollector(Collector):
    name = "hackernews"

    def _latest_thread_id(self, client: httpx.Client) -> int | None:
        """Find the most recent monthly hiring thread.

        The threads are all posted by the `whoishiring` bot account, so
        filtering on the author is far more reliable than title matching.
        """
        # search_by_date, not search: the relevance-ranked endpoint returned
        # a March 2020 thread, which is where all 470 earlier records came from.
        resp = client.get(
            SEARCH,
            params={
                "tags": "story,author_whoishiring",
                "hitsPerPage": 10,
            },
        )
        resp.raise_for_status()
        hits = (resp.json() or {}).get("hits") or []
        best, best_time = None, -1
        for hit in hits:
            title = (hit.get("title") or "").lower()
            if "who is hiring" not in title and "who's hiring" not in title:
                continue
            # Exclude "Who wants to be hired" and freelancer threads.
            if "wants to be hired" in title or "freelancer" in title:
                continue
            ts = hit.get("created_at_i") or 0
            if ts > best_time:
                best, best_time = hit.get("objectID"), ts
        return int(best) if best else None

    def _parse_comment(self, text: str, comment_id: str, when: int) -> Job | None:
        clean = strip_html(text)
        if len(clean) < 60:
            return None

        # The header is the first paragraph of the raw HTML. strip_html
        # collapses newlines, so splitting the cleaned text on "\n" used to
        # return the first 300 characters of the whole post.
        head = strip_html(re.split(r"<p>|\n", text, maxsplit=1)[0])[:300]
        parts = [p.strip() for p in head.split("|") if p.strip()]

        if len(parts) >= 2:
            company, role, location, _extras = parse_header(head)
        else:
            # No pipe convention. Take the leading phrase as the company and
            # leave the role unknown rather than inventing one.
            company = re.split(r"[–\-:,(]", head)[0].strip()[:60]
            role = ""
            location = ""

        if not company or len(company) > 80:
            return None

        email_match = EMAIL.search(clean)
        lo, hi = _money(clean)
        posted = ""
        if when:
            try:
                posted = datetime.fromtimestamp(when, tz=timezone.utc).isoformat(
                    timespec="seconds"
                )
            except (OverflowError, OSError, ValueError):
                posted = ""

        return Job(
            company=company,
            role=role or "See posting",
            source=self.name,
            job_url=f"https://news.ycombinator.com/item?id={comment_id}" if comment_id else "",
            description=clip(clean),
            location=location,
            remote=looks_remote(head, clean[:600]),
            salary_min=lo,
            salary_max=hi,
            contact_email=email_match.group(0) if email_match else "",
            posted_at=posted,
        )

    def fetch(self, client: httpx.Client) -> list[Job]:
        thread_id = self._latest_thread_id(client)
        if not thread_id:
            return []

        resp = client.get(ITEM.format(id=thread_id), timeout=60.0)
        resp.raise_for_status()
        thread = resp.json() or {}

        jobs: list[Job] = []
        for child in thread.get("children") or []:
            if not isinstance(child, dict):
                continue
            text = child.get("text")
            if not text:  # deleted or dead comment
                continue
            job = self._parse_comment(
                text, str(child.get("id") or ""), child.get("created_at_i") or 0
            )
            if job is None:
                continue
            jobs.append(job)
        return jobs
