"""Applicant tracking system boards: Greenhouse, Lever, Ashby.

This is the highest signal source in the whole agent and the reason it beats
scraping LinkedIn. You name the companies you actually want to work at in
.env, and these endpoints give you their real openings, straight from the
system the company posts into, the moment they go live. No middleman, no
stale reposts, no recruiter spam.

Find a slug from the careers URL:
  job-boards.greenhouse.io/SLUG      -> GREENHOUSE_BOARDS
  jobs.lever.co/SLUG                 -> LEVER_BOARDS
  jobs.ashbyhq.com/SLUG              -> ASHBY_BOARDS
"""

from __future__ import annotations

import html
import re as _re
from datetime import datetime, timezone

import httpx

from collectors.base import Collector, clip, looks_remote, request, strip_html
from core.models import Job


def _iso(value) -> str:
    """Accept the three date shapes these APIs use and normalise to ISO."""
    if not value:
        return ""
    if isinstance(value, (int, float)):
        n = int(value)
        if n > 10_000_000_000:
            n //= 1000
        try:
            return datetime.fromtimestamp(n, tz=timezone.utc).isoformat(
                timespec="seconds"
            )
        except (OverflowError, OSError, ValueError):
            return ""
    return str(value)


def board_token(value: str) -> str:
    """Accept either a bare slug or a pasted careers URL.

    Hand-typing a slug is the single biggest source of 404s, because the slug
    is often not the company name. Pasting the URL from the browser removes
    the guesswork, so both forms are allowed:

        postman
        https://job-boards.greenhouse.io/postman
        https://boards.greenhouse.io/postman/jobs/123456
        https://jobs.lever.co/atlan
        https://jobs.ashbyhq.com/linear
    """
    raw = (value or "").strip().strip("/")
    if not raw:
        return ""
    if "//" not in raw and "/" not in raw and "." not in raw:
        return raw.lower()

    from urllib.parse import urlparse

    try:
        parts = urlparse(raw if "//" in raw else "https://" + raw)
    except ValueError:
        return raw.lower()

    segments = [s for s in (parts.path or "").split("/") if s]
    # Drop locale and the trailing /jobs/<id> that a posting URL carries.
    segments = [s for s in segments if not _re.fullmatch(r"[a-z]{2}(-[A-Za-z]{2})?", s)]
    if not segments:
        return raw.lower()
    return segments[0].lower()


class _BoardCollector(Collector):
    """Shared shape: loop over slugs, one request each, never let a single bad
    slug take down the rest."""

    slug_attr = ""
    PROBE_URL = ""

    @property
    def slugs(self) -> list[str]:
        raw = getattr(self.settings, self.slug_attr, []) or []
        return [t for t in (board_token(x) for x in raw) if t]

    def targets(self) -> list[str]:
        return self.slugs

    def probe_one(self, client: httpx.Client, target: str) -> tuple[int, str]:
        jobs = self.fetch_one(client, target)
        return len(jobs), "ok" if jobs else "reachable but no openings listed"

    def fetch_one(self, client: httpx.Client, slug: str) -> list[Job]:
        raise NotImplementedError

    def fetch(self, client: httpx.Client) -> list[Job]:
        # Each slug is a different company board, so a few run at once. A typo'd
        # slug is a 404: it is noted and the rest carry on.
        jobs, errors = self.each_target(self.slugs, lambda slug: self.fetch_one(client, slug), workers=6)
        self.last_warnings = errors
        if errors and not jobs:
            raise RuntimeError("all boards failed: " + ", ".join(errors))
        return jobs


class GreenhouseCollector(_BoardCollector):
    name = "greenhouse"
    slug_attr = "greenhouse_boards"
    URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"

    def fetch_one(self, client: httpx.Client, slug: str) -> list[Job]:
        resp = request(client, "GET", self.URL.format(slug=slug))
        payload = resp.json() or {}
        out: list[Job] = []
        for item in payload.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            role = (item.get("title") or "").strip()
            if not role:
                continue
            location = ((item.get("location") or {}) or {}).get("name") or ""
            # Greenhouse double-encodes the content field.
            content = strip_html(html.unescape(item.get("content") or ""))
            # first_published is when it went live; updated_at moves on every
            # edit and made old postings look new.
            posted = item.get("first_published") or item.get("updated_at")
            out.append(
                Job(
                    company=(item.get("company_name") or slug.replace("-", " ").title()).strip(),
                    role=role,
                    source=self.name,
                    job_url=item.get("absolute_url") or "",
                    description=clip(content),
                    location=location,
                    remote=looks_remote(location, role),
                    posted_at=_iso(posted),
                    posted_verified=bool(posted),
                    req_id=str(item.get("requisition_id") or item.get("internal_job_id") or ""),
                )
            )
        return out


class LeverCollector(_BoardCollector):
    name = "lever"
    slug_attr = "lever_boards"
    URL = "https://api.lever.co/v0/postings/{slug}?mode=json"

    def fetch_one(self, client: httpx.Client, slug: str) -> list[Job]:
        resp = request(client, "GET", self.URL.format(slug=slug))
        payload = resp.json()
        if not isinstance(payload, list):
            return []
        out: list[Job] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            role = item.get("text") or ""
            if not role:
                continue
            cats = item.get("categories") or {}
            location = cats.get("location") or ""
            # descriptionPlain is already clean text when present.
            desc = item.get("descriptionPlain") or strip_html(
                item.get("description") or ""
            )
            # The structured "lists" hold requirements and responsibilities,
            # which is exactly the keyword-rich text scoring wants.
            for blk in item.get("lists") or []:
                if isinstance(blk, dict):
                    desc += f"\n\n{blk.get('text', '')}: {strip_html(blk.get('content', ''))}"
            team = cats.get("team") or ""
            commitment = cats.get("commitment") or ""
            desc += _lever_pay(item)
            out.append(
                Job(
                    company=slug.replace("-", " ").title(),
                    role=role,
                    source=self.name,
                    job_url=item.get("hostedUrl") or item.get("applyUrl") or "",
                    description=clip(f"{desc}\n\n{team} {commitment}".strip()),
                    location=location,
                    remote=looks_remote(location, commitment, role)
                    or (item.get("workplaceType") == "remote"),
                    posted_at=_iso(item.get("createdAt")),
                    posted_verified=bool(item.get("createdAt")),
                    req_id=str(item.get("id") or ""),
                )
            )
        return out


def _lever_pay(item: dict) -> str:
    """Lever's own pay fields, written out as text so the pay reader sees
    them with their period. Empty when the employer filled in nothing."""
    out = ""
    rng = item.get("salaryRange") or {}
    if isinstance(rng, dict) and (rng.get("min") or rng.get("max")):
        per = {"per-year-salary": "per year", "per-month-salary": "per month",
               "per-hour-wage": "per hour"}.get(str(rng.get("interval") or ""), "per year")
        lo, hi = rng.get("min") or rng.get("max"), rng.get("max") or rng.get("min")
        cur = str(rng.get("currency") or "").upper()
        if cur:
            out += f"\n\nSalary: {cur} {lo} - {hi} {per}"
    plain = item.get("salaryDescriptionPlain") or ""
    if plain.strip():
        out += f"\n\nSalary: {plain.strip()}"
    return out


class AshbyCollector(_BoardCollector):
    name = "ashby"
    slug_attr = "ashby_boards"
    URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"

    def fetch_one(self, client: httpx.Client, slug: str) -> list[Job]:
        resp = request(client, "GET", self.URL.format(slug=slug))
        payload = resp.json() or {}
        out: list[Job] = []
        for item in payload.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            role = item.get("title") or ""
            if not role:
                continue
            if item.get("isListed") is False:
                continue
            location = item.get("location") or ""
            extra = [
                (s.get("location") or "") for s in (item.get("secondaryLocations") or [])
                if isinstance(s, dict)
            ]
            if extra:
                location = ", ".join([location, *extra]).strip(", ")
            desc = item.get("descriptionPlain") or strip_html(
                item.get("descriptionHtml") or ""
            )
            comp = item.get("compensation") or {}
            summary = comp.get("compensationTierSummary") or ""
            out.append(
                Job(
                    company=item.get("organizationName")
                    or slug.replace("-", " ").title(),
                    role=role,
                    source=self.name,
                    job_url=item.get("jobUrl") or item.get("applyUrl") or "",
                    description=clip(f"{desc}\n\n{summary}".strip()),
                    location=location,
                    remote=bool(item.get("isRemote")) or looks_remote(location),
                    posted_at=_iso(item.get("publishedAt") or item.get("updatedAt")),
                    posted_verified=bool(item.get("publishedAt")),
                    req_id=str(item.get("id") or ""),
                )
            )
        return out
