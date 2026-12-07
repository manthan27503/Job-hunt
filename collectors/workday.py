"""Workday collector.

Deloitte, EY, KPMG, PwC, Accenture, ZS and most large consulting, banking and
enterprise employers in India run their careers site on Workday, and none of
them appear on Greenhouse or Lever.

Workday exposes a public JSON search behind every careers site:

    POST https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
    {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": "analyst"}

and a detail endpoint per posting, used by verification:

    GET  https://{tenant}.wd{N}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{externalPath}

The detail answer carries canApply, the real start date, the requisition id
and the country, which is what makes a Workday listing verifiable.

Configure it by pasting the careers URL straight from your browser, optionally
prefixed with the employer name so the report does not say "Ms" or "Db":

    WORKDAY_BOARDS=Morgan Stanley=https://ms.wd5.myworkdayjobs.com/External

A wrong site name answers HTTP 422 (or 500 on the landing page), not 404.
`jobhunt probe --detail` shows which boards answer.
"""

from __future__ import annotations

import re
import threading
import time
from datetime import date
from urllib.parse import urlparse

import httpx

from collectors.base import Collector, clip, is_challenge_response, looks_remote, redact, request, strip_html
from core.models import Job
from core.runtime import TargetHealth

HOST = re.compile(r"^([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com$", re.I)
_REQ = re.compile(r"\b([A-Z]{1,4}[-_ ]?\d{4,8}(?:[-_]\d+)?)\b")


def split_named(entry: str) -> tuple[str, str]:
    """'Morgan Stanley=https://...' -> ('Morgan Stanley', 'https://...').
    A bare URL returns ('', url)."""
    entry = (entry or "").strip()
    name, sep, rest = entry.partition("=")
    if sep and "/" not in name and ":" not in name and rest.strip():
        return name.strip(), rest.strip()
    return "", entry


def parse_board(url: str) -> tuple[str, str, str] | None:
    """Turn a careers URL into (tenant, wd, site). Returns None if it is not
    a Workday URL, so a typo is skipped rather than crashing the run."""
    _name, url = split_named(url)
    try:
        parts = urlparse(url if "//" in url else "https://" + url)
    except ValueError:
        return None
    m = HOST.match((parts.netloc or "").lower())
    if not m:
        return None
    tenant, wd = m.group(1), m.group(2).lower()
    segments = [s for s in (parts.path or "").split("/") if s]
    # Strip locale segments like en-US that sit before the site name.
    segments = [s for s in segments if not re.fullmatch(r"[a-z]{2}(-[A-Za-z]{2})?", s)]
    if not segments:
        return None
    return tenant, wd, segments[0]


def detail_api(job_url: str) -> str | None:
    """Map a public posting URL to its JSON detail endpoint."""
    parsed = parse_board(job_url)
    if parsed is None:
        return None
    tenant, wd, site = parsed
    path = urlparse(job_url).path
    idx = path.find(f"/{site}/")
    if idx < 0:
        return None
    ext = path[idx + len(site) + 1:]
    if not ext.startswith("/job/"):
        return None
    return f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}{ext}"


class WorkdayCollector(Collector):
    name = "workday"

    PAGE_SIZE = 20
    MAX_PAGES = 2
    PACE_SECONDS = 0.8

    @property
    def boards(self) -> list[str]:
        return getattr(self.settings, "workday_boards", []) or []

    @property
    def terms(self) -> list[str]:
        return getattr(self.settings, "workday_terms", None) or [
            "analyst", "analytics", "consultant", "business intelligence",
        ]

    def _search(
        self, client: httpx.Client, tenant: str, wd: str, site: str, term: str,
        company: str = "",
    ) -> list[Job]:
        base = f"https://{tenant}.{wd}.myworkdayjobs.com"
        api = f"{base}/wday/cxs/{tenant}/{site}/jobs"
        out: list[Job] = []

        for page in range(self.MAX_PAGES):
            # A short pause per request keeps one employer's site well under
            # its rate limit (Accenture answered 429 without it).
            time.sleep(self.PACE_SECONDS)
            body = {
                "appliedFacets": {},
                "limit": self.PAGE_SIZE,
                "offset": page * self.PAGE_SIZE,
                "searchText": term,
            }
            resp = request(
                client, "POST", api, json=body,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
            payload = resp.json() or {}
            postings = payload.get("jobPostings") or []
            if not postings:
                break

            for item in postings:
                if not isinstance(item, dict):
                    continue
                title = (item.get("title") or "").strip()
                if not title:
                    continue
                ext = item.get("externalPath") or ""
                url = f"{base}/{site}{ext}" if ext else base
                location = item.get("locationsText") or ""
                bullets = [str(b) for b in (item.get("bulletFields") or [])]
                req = next((b for b in bullets if _REQ.fullmatch(b.strip())), "")
                posted_at, exact = _posted(item.get("postedOn") or "")

                out.append(
                    Job(
                        company=company or tenant.replace("-", " ").title(),
                        role=title,
                        source=self.name,
                        job_url=url,
                        description=clip(strip_html(f"{title}. {location}. {' '.join(bullets)}")),
                        location=location,
                        remote=looks_remote(location, title),
                        posted_at=posted_at,
                        posted_verified=exact,
                        req_id=req,
                    )
                )

            if len(postings) < self.PAGE_SIZE:
                break
        return out

    def targets(self) -> list[str]:
        return list(self.boards)

    def probe_one(self, client: httpx.Client, target: str) -> tuple[int, str]:
        parsed = parse_board(target)
        if parsed is None:
            return 0, "not a Workday careers URL"
        tenant, wd, site = parsed
        jobs = self._search(client, tenant, wd, site, "analyst")
        if jobs:
            return len(jobs), f"ok ({tenant}/{site})"
        return 0, f"reachable but no 'analyst' results ({tenant}/{site})"

    @staticmethod
    def _error_detail(exc: Exception) -> str:
        """Short, sanitized exception description for the report.

        The old form was only ``(TypeError)``, which lost the message that
        explains the failure. Keep the class plus a bounded, redacted
        message so a board can be diagnosed without dumping a traceback.
        """
        try:
            message = redact(str(exc)).strip()
        except Exception:  # noqa: BLE001 - redaction must never break collection
            message = ""
        message = " ".join(message.split())[:160]
        return f"{type(exc).__name__}: {message}" if message else type(exc).__name__

    def _fetch_board(self, client: httpx.Client, raw: str) -> tuple[list[Job], list[str]]:
        """All search terms against one board, one request at a time, so a
        single employer never sees parallel traffic from this agent."""
        company, _url = split_named(raw)
        parsed = parse_board(raw)
        if parsed is None:
            return [], [f"{raw[:40]} (not a Workday URL)"]
        tenant, wd, site = parsed
        found: list[Job] = []
        errors: list[str] = []
        for term in self.terms:
            try:
                found.extend(self._search(client, tenant, wd, site, term, company))
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                detail = ""
                if is_challenge_response(exc.response):
                    detail = ", challenge"
                errors.append(f"{tenant}/{site} '{term}' (HTTP {code}{detail})")
                if code in (404, 422, 429) or is_challenge_response(exc.response):
                    break  # wrong site name, rate-limit or anti-bot challenge; stop querying this board
            except Exception as exc:  # noqa: BLE001
                from core.runtime import is_network_error

                if is_network_error(exc) and not found and self.runtime is not None:
                    raise  # the connection dropped: let the run wait for it, then retry this board
                errors.append(f"{tenant}/{site} '{term}' ({self._error_detail(exc)})")
        return found, errors

    def fetch(self, client: httpx.Client) -> list[Job]:
        jobs: dict[str, Job] = {}
        lock = threading.Lock()

        # Rate-limit tracking is scoped to one Workday tenant host
        # (tenant.wdN.myworkdayjobs.com). A challenge on one employer's site
        # must never suppress the other employers' boards, so there is no
        # global edge cooldown any more.
        host_limits: dict[str, int] = {}
        host_skipped: dict[str, int] = {}
        HOST_LIMIT_THRESHOLD = 3  # skip the rest of one tenant's boards after this many challenges

        # Sort boards by health: recently healthy boards first
        # This ensures productive boards are tried before permanently blocked ones
        boards_to_fetch = self._sort_boards_by_health()

        def board(raw: str):
            company, _url = split_named(raw)
            parsed = parse_board(raw)
            if parsed is None:
                return [], [f"{raw[:40]} (not a Workday URL)"]
            tenant, wd, site = parsed
            host = f"{tenant}.{wd}.myworkdayjobs.com"

            with lock:
                if host_limits.get(host, 0) >= HOST_LIMIT_THRESHOLD:
                    host_skipped[host] = host_skipped.get(host, 0) + 1
                    return [], [f"{host} in cooldown after consecutive edge challenges"]

            found, errs = self._fetch_board(client, raw)

            with lock:
                has_limited = any(
                    "HTTP 429" in e
                    or ("HTTP 403" in e and "challenge" in e.lower())
                    or "HTTP 429" in e and "challenge" in e.lower()
                    for e in errs
                )
                if found:
                    host_limits[host] = 0  # reset on success
                elif has_limited:
                    host_limits[host] = host_limits.get(host, 0) + 1

            return found, ("" if found or not errs else "; ".join(errs[:2]))

        # Boards are different employers on different hosts; keep concurrency modest
        # so Workday's shared Cloudflare edge is not tripped by bursts.
        found, raw_errors = self.each_target(boards_to_fetch, board, workers=3, label=lambda raw: split_named(raw)[0] or raw[:50])

        # Filter out cooldown messages from errors (they're informational)
        errors = [e for e in raw_errors if "in cooldown" not in e]

        total_skipped = sum(host_skipped.values())
        if total_skipped:
            errors.insert(0, f"Workday rate-limited (HTTP 429/challenge) on {len(host_skipped)} tenant host(s); "
                             f"skipped {total_skipped} board(s) on those hosts only")

        for job in found:
            jobs.setdefault(job.job_id, job)
        self.last_warnings = errors

        # Only raise if NO boards worked at all (not just some challenged)
        if errors and not jobs:
            # Check if failures are only edge challenges - don't trip circuit breaker for those
            edge_challenged = any("HTTP 429" in e or "challenge" in e.lower() for e in errors if e)
            if edge_challenged:
                # Log but don't raise - this source is temporarily challenged, not broken
                self.last_warnings = [
                    f"Workday: all boards temporarily rate-limited; skipped {total_skipped} "
                    f"board(s) on challenged tenant hosts, will retry next run"
                ]
                return []
            raise RuntimeError("all Workday boards failed: " + ", ".join(errors[:5]))
        return list(jobs.values())

    def _sort_boards_by_health(self) -> list[str]:
        """Sort boards so recently healthy ones are tried first.
        
        Boards that worked recently (have last_ok within 3 days) come first,
        then boards with no health data (new), then failing boards.
        This prevents a few permanently blocked boards at the top of the list
        from consuming the entire run's budget before healthy boards are tried.
        """
        if self.runtime is None or not hasattr(self.runtime, 'health'):
            return list(self.boards)
        
        health = self.runtime.health
        today = date.today()
        
        def board_sort_key(raw: str) -> tuple[int, int]:
            parsed = parse_board(raw)
            if parsed is None:
                return (4, 0)  # invalid boards last
            tenant, wd, site = parsed
            host = f"{tenant}.{wd}.myworkdayjobs.com"
            key = TargetHealth.key("workday", raw)
            record = health.rows.get(key)
            
            if not record:
                return (1, 0)  # no health data = middle priority
            
            # Recently successful boards first
            last_ok = record.get("last_ok")
            if last_ok:
                try:
                    days_since_ok = (today - date.fromisoformat(last_ok)).days
                    if days_since_ok <= 3:
                        return (0, days_since_ok)  # healthy recently = highest priority
                    return (2, days_since_ok)  # worked before, but not recently
                except ValueError:
                    pass
            
            # Failing boards last
            fail_days = record.get("fail_days", 0)
            return (3, -fail_days)  # more failing = lower priority
        
        sorted_boards = sorted(self.boards, key=board_sort_key)
        return sorted_boards

    @staticmethod
    def detail(client: httpx.Client, job_url: str) -> dict | None:
        """Fetch jobPostingInfo for one posting. Returns None when the URL is
        not a Workday posting. Raises HTTPStatusError on 404 (gone)."""
        api = detail_api(job_url)
        if api is None:
            return None
        resp = request(client, "GET", api, headers={"Accept": "application/json"})
        return (resp.json() or {}).get("jobPostingInfo") or {}


def _posted(value: str) -> tuple[str, bool]:
    """Workday list results say 'Posted 5 Days Ago', not a date.

    Returns (iso_date, exact). 'Today', 'Yesterday' and 'N Days Ago' are
    converted and treated as exact to the day. '30+ Days Ago' only says the
    posting is at least 30 days old, so it is marked inexact; verification
    replaces it with the real start date from the detail endpoint.
    """
    from datetime import timedelta

    from core.clock import now_utc

    if not value:
        return "", False
    text = value.lower()
    now = now_utc()
    if "today" in text or "just posted" in text:
        return now.date().isoformat(), True
    if "yesterday" in text:
        return (now - timedelta(days=1)).date().isoformat(), True
    m = re.search(r"(\d+)(\+?)\s*(day|week|month)", text)
    if m:
        n = int(m.group(1))
        days = n * {"day": 1, "week": 7, "month": 30}[m.group(3)]
        return (now - timedelta(days=days)).date().isoformat(), not m.group(2)
    return "", False
