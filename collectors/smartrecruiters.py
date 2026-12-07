"""SmartRecruiters collector.

Public API, no auth. Used by a slice of Indian product companies and by some
global firms for their India hiring.

    GET https://api.smartrecruiters.com/v1/companies/{id}/postings?country=in

The list endpoint gives titles and locations but no description, so the agent
fetches detail only for postings whose title already looks relevant. That
keeps a board with 400 openings from costing 400 requests.

Configure with company identifiers, which are the slug in the public careers
URL jobs.smartrecruiters.com/SLUG:

    SMARTRECRUITERS_BOARDS=Visa,Bosch
"""

from __future__ import annotations

import httpx

from collectors.base import Collector, clip, looks_remote, strip_html
from core.models import Job

LIST = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
DETAIL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{pid}"

# Cheap prefilter so we only pay for details on plausible roles.
RELEVANT = (
    "analyst", "analytics", "consultant", "consulting", "business intelligence",
    "data", "insight", "reporting", "strategy", "operations", "research",
)

MAX_DETAILS_PER_BOARD = 25


class SmartRecruitersCollector(Collector):
    name = "smartrecruiters"

    @property
    def boards(self) -> list[str]:
        return getattr(self.settings, "smartrecruiters_boards", []) or []

    def _detail(self, client: httpx.Client, slug: str, pid: str) -> str:
        # Posting text rarely changes; a repeat run reuses it for three weeks.
        cache = self.runtime.cache if self.runtime is not None else None
        key = DETAIL.format(slug=slug, pid=pid)
        if cache is not None:
            hit = cache.get("details", key)
            if hit is not None:
                return hit.get("desc", "")
        text = self._detail_fetch(client, slug, pid)
        if cache is not None and text:
            cache.put("details", key, {"desc": text[:6000]})
        return text

    def _detail_fetch(self, client: httpx.Client, slug: str, pid: str) -> str:
        try:
            resp = client.get(DETAIL.format(slug=slug, pid=pid))
            resp.raise_for_status()
            data = resp.json() or {}
        except Exception:  # noqa: BLE001
            return ""
        ad = (data.get("jobAd") or {}).get("sections") or {}
        parts = []
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
            section = ad.get(key) or {}
            text = section.get("text") or ""
            if text:
                parts.append(strip_html(text))
        return " ".join(parts)

    def fetch_one(self, client: httpx.Client, slug: str) -> list[Job]:
        resp = client.get(
            LIST.format(slug=slug), params={"limit": 100, "country": "in"}
        )
        resp.raise_for_status()
        payload = resp.json() or {}
        postings = payload.get("content") or []

        out: list[Job] = []
        details_used = 0
        for item in postings:
            if not isinstance(item, dict):
                continue
            title = item.get("name") or ""
            if not title:
                continue

            loc = item.get("location") or {}
            location = ", ".join(
                x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x
            )

            description = ""
            if any(k in title.lower() for k in RELEVANT) and details_used < MAX_DETAILS_PER_BOARD:
                description = self._detail(client, slug, str(item.get("id") or ""))
                details_used += 1

            company = (item.get("company") or {}).get("name") or slug
            out.append(
                Job(
                    company=company,
                    role=title,
                    source=self.name,
                    job_url=f"https://jobs.smartrecruiters.com/{slug}/{item.get('id')}",
                    description=clip(description or f"{title}. {location}"),
                    location=location,
                    remote=bool(loc.get("remote")) or looks_remote(location, title),
                    posted_at=item.get("releasedDate") or "",
                )
            )
        return out

    def fetch(self, client: httpx.Client) -> list[Job]:
        # Different employers, so a few run at once; each board's own requests stay sequential.
        jobs, errors = self.each_target(self.boards, lambda slug: self.fetch_one(client, slug), workers=6)
        self.last_warnings = errors
        if errors and not jobs:
            raise RuntimeError("all SmartRecruiters boards failed: " + ", ".join(errors))
        return jobs
