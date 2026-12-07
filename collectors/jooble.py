"""Jooble collector. Broad India coverage through a documented API.

Jooble aggregates listings from job boards and company career sites across
India and exposes them through a free REST API. Like Adzuna, it finds
employers you never named, which the ATS collectors cannot do.

    POST https://jooble.org/api/{JOOBLE_KEY}
    {"keywords": "business analyst", "location": "India", "page": "1"}

Request a key at https://jooble.org/api/about and put it in .env as
JOOBLE_KEY. The key is sent in the URL path, so it is registered for
redaction and never appears in logs or error messages.

What Jooble cannot give you is proof the vacancy is still open: its job
links point at jooble.org pages that refuse automated requests, not at the
employer. So every Jooble listing starts as "uncertain". It is promoted to
verified only when the same vacancy is also found on the employer's own
applicant tracking system (see core/dedupe.py). The `source` field Jooble
returns (for example careers-inc.nttdata.com) is kept so you can see where
it was originally listed.
"""

from __future__ import annotations

import httpx

from collectors.base import Collector, clip, looks_remote, register_secret, request, strip_html
from core.clock import parse_when
from core.models import Job

API = "https://jooble.org/api/{key}"


class JoobleCollector(Collector):
    name = "jooble"

    @property
    def key(self) -> str:
        k = getattr(self.settings, "jooble_key", "") or ""
        register_secret(k)
        return k

    @property
    def queries(self) -> list[str]:
        return list(getattr(self.settings, "search_queries", None) or ["business analyst", "data analyst"])

    @property
    def pages(self) -> int:
        return int(getattr(self.settings, "jooble_pages", 1) or 1)

    @property
    def location(self) -> str:
        return getattr(self.settings, "jooble_location", "") or "India"

    def _search(self, client: httpx.Client, term: str, page: int) -> list[Job]:
        resp = request(
            client, "POST", API.format(key=self.key),
            json={"keywords": term, "location": self.location, "page": str(page)},
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        payload = resp.json() or {}
        out: list[Job] = []
        for item in payload.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            title = strip_html(item.get("title") or "")
            link = item.get("link") or ""
            if not title or not link:
                continue
            location = item.get("location") or ""
            snippet = strip_html(item.get("snippet") or "")
            kind = item.get("type") or ""
            salary = item.get("salary") or ""
            updated = item.get("updated") or ""
            when = parse_when(updated)
            out.append(
                Job(
                    company=(item.get("company") or "").strip() or "Unknown",
                    role=title,
                    source=self.name,
                    job_url=link,
                    description=clip(f"{snippet} {kind} {salary}".strip()),
                    location=location,
                    remote=looks_remote(location, title, snippet),
                    # Jooble's date is when the aggregator last saw it, not a
                    # date the employer published, so it is never "verified".
                    posted_at=when.isoformat(timespec="seconds") if when else "",
                    posted_verified=False,
                    original_source=(item.get("source") or "").strip(),
                    req_id="",
                )
            )
        return out

    def fetch(self, client: httpx.Client) -> list[Job]:
        if not self.key:
            raise RuntimeError(
                "not configured: set JOOBLE_KEY in .env "
                "(free key at https://jooble.org/api/about)"
            )
        jobs: dict[str, Job] = {}
        errors: list[str] = []
        for term in self.queries:
            for page in range(1, self.pages + 1):
                try:
                    batch = self._search(client, term, page)
                except httpx.HTTPStatusError as exc:
                    code = exc.response.status_code
                    errors.append(f"'{term}' p{page} (HTTP {code})")
                    if code in (401, 403):
                        # Bad or revoked key: every other query will fail too.
                        self.last_warnings = errors
                        raise RuntimeError(f"Jooble rejected the key (HTTP {code})") from None
                    break
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"'{term}' p{page} ({type(exc).__name__})")
                    break
                for job in batch:
                    jobs.setdefault(job.job_id, job)
                if len(batch) < 20:
                    break
        self.last_warnings = errors
        if errors and not jobs:
            raise RuntimeError("all Jooble queries failed: " + ", ".join(errors[:4]))
        return list(jobs.values())
