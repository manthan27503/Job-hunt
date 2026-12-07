"""Adzuna collector. Broad India coverage, legitimately.

Every other collector in this agent only sees companies you name. This one
does not: Adzuna aggregates listings from across the Indian market and
exposes them through a documented public API with a free developer tier. It
is the closest legitimate equivalent to the broad search you would otherwise
do on Naukri or LinkedIn, and unlike scraping those, it will not get your
account restricted.

Get a free key in about two minutes at https://developer.adzuna.com/ , then
put both values in .env:

    ADZUNA_APP_ID=your_app_id
    ADZUNA_APP_KEY=your_app_key

Without a key this collector reports that it is unconfigured and the rest of
the run carries on normally.

The free tier is rate limited, so the agent searches a handful of terms
rather than the full target-role list, and caps pages per term. Edit
ADZUNA_QUERIES in .env to change what it looks for.
"""

from __future__ import annotations

import httpx

from collectors.base import Collector, clip, looks_remote, register_secret, request, strip_html
from core.models import Job

API = "https://api.adzuna.com/v1/api/jobs/{country}/search/{page}"


class AdzunaCollector(Collector):
    name = "adzuna"

    RESULTS_PER_PAGE = 50
    MAX_PAGES = 2

    @property
    def app_id(self) -> str:
        return getattr(self.settings, "adzuna_app_id", "") or ""

    @property
    def app_key(self) -> str:
        return getattr(self.settings, "adzuna_app_key", "") or ""

    @property
    def country(self) -> str:
        return (getattr(self.settings, "adzuna_country", "") or "in").lower()

    @property
    def queries(self) -> list[str]:
        configured = getattr(self.settings, "adzuna_queries", None)
        if configured:
            return configured
        shared = getattr(self.settings, "search_queries", None)
        if shared:
            return list(shared)[:10]  # free tier is rate limited
        # Deliberately short. Each one costs requests against a free tier,
        # and these four cover the bulk of your target families.
        return [
            "business analyst",
            "data analyst",
            "analytics associate",
            "consulting analyst",
        ]

    @property
    def max_days_old(self) -> int:
        return int(getattr(self.settings, "adzuna_max_days_old", 14) or 14)

    def _search(self, client: httpx.Client, term: str, page: int) -> list[Job]:
        params = {
            "app_id": self.app_id,
            "app_key": self.app_key,
            "results_per_page": self.RESULTS_PER_PAGE,
            "what": term,
            "max_days_old": self.max_days_old,
            "content-type": "application/json",
        }
        # Adzuna treats an empty `where` as the whole country, which is what
        # we want when the user listed many Indian cities.
        register_secret(self.app_key)
        resp = request(
            client, "GET", API.format(country=self.country, page=page), params=params
        )
        payload = resp.json() or {}

        out: list[Job] = []
        for item in payload.get("results") or []:
            if not isinstance(item, dict):
                continue
            title = item.get("title") or ""
            if not title:
                continue
            company = ((item.get("company") or {}) or {}).get("display_name") or ""
            location = ((item.get("location") or {}) or {}).get("display_name") or ""
            # Adzuna search results carry a truncated description. It is
            # enough for keyword scoring; the full text is behind the link.
            description = strip_html(item.get("description") or "")
            contract = item.get("contract_time") or item.get("contract_type") or ""

            out.append(
                Job(
                    company=company or "Unknown",
                    role=strip_html(title),
                    source=self.name,
                    job_url=item.get("redirect_url") or "",
                    description=clip(f"{description} {contract}".strip()),
                    location=location,
                    remote=looks_remote(location, title, description),
                    salary_min=int(item.get("salary_min") or 0),
                    salary_max=int(item.get("salary_max") or 0),
                    salary_currency="INR" if self.country == "in" else "",
                    posted_at=item.get("created") or "",
                )
            )
        return out

    def fetch(self, client: httpx.Client) -> list[Job]:
        if not self.app_id or not self.app_key:
            raise RuntimeError(
                "not configured: set ADZUNA_APP_ID and ADZUNA_APP_KEY in .env "
                "(free key at https://developer.adzuna.com/)"
            )

        jobs: list[Job] = []
        errors: list[str] = []
        for term in self.queries:
            for page in range(1, self.MAX_PAGES + 1):
                try:
                    batch = self._search(client, term, page)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{term} p{page} ({type(exc).__name__})")
                    break
                jobs.extend(batch)
                if len(batch) < self.RESULTS_PER_PAGE:
                    break

        self.last_warnings = errors
        if errors and not jobs:
            raise RuntimeError("all Adzuna queries failed: " + ", ".join(errors[:4]))
        return jobs
