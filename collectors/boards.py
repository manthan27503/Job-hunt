"""Aggregator boards: RemoteOK and Arbeitnow.

Both publish an open JSON feed with no auth and no rate limit worth worrying
about. Between them you get a wide net of remote and Europe/global roles.
"""

from __future__ import annotations

from datetime import datetime, timezone

import httpx

from collectors.base import Collector, clip, looks_remote, strip_html
from core.models import Job


def _epoch_to_iso(value) -> str:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return ""
    if n > 10_000_000_000:  # milliseconds
        n //= 1000
    try:
        return datetime.fromtimestamp(n, tz=timezone.utc).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return ""


class RemoteOkCollector(Collector):
    name = "remoteok"
    URL = "https://remoteok.com/api"

    def fetch(self, client: httpx.Client) -> list[Job]:
        resp = client.get(self.URL)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            return []

        jobs: list[Job] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            # The first element of this feed is a legal/licence notice, not a
            # job. It has no position field, which is how we drop it.
            role = item.get("position") or item.get("title") or ""
            company = item.get("company") or ""
            if not role or not company:
                continue

            tags = item.get("tags") or []
            tag_text = " ".join(str(t) for t in tags if t)
            desc = strip_html(item.get("description") or "")
            url = item.get("url") or item.get("apply_url") or ""
            if url and url.startswith("/"):
                url = "https://remoteok.com" + url

            jobs.append(
                Job(
                    company=company,
                    role=role,
                    source=self.name,
                    job_url=url,
                    description=clip(f"{desc}\n\nTags: {tag_text}".strip()),
                    location=item.get("location") or "Remote",
                    remote=True,  # the whole board is remote by definition
                    salary_min=int(item.get("salary_min") or 0),
                    salary_max=int(item.get("salary_max") or 0),
                    salary_currency="USD",
                    posted_at=item.get("date") or _epoch_to_iso(item.get("epoch")),
                )
            )
        return jobs


class ArbeitnowCollector(Collector):
    name = "arbeitnow"
    URL = "https://www.arbeitnow.com/api/job-board-api"

    # Feed is paginated. Two pages is plenty for a daily run; going deeper
    # mostly returns older postings you have already seen.
    PAGES = 2

    def fetch(self, client: httpx.Client) -> list[Job]:
        jobs: list[Job] = []
        url = self.URL
        for _ in range(self.PAGES):
            resp = client.get(url)
            resp.raise_for_status()
            payload = resp.json() or {}
            data = payload.get("data") or []
            for item in data:
                if not isinstance(item, dict):
                    continue
                role = item.get("title") or ""
                company = item.get("company_name") or ""
                if not role or not company:
                    continue

                tags = item.get("tags") or []
                job_types = item.get("job_types") or []
                desc = strip_html(item.get("description") or "")
                extra = " ".join(str(t) for t in list(tags) + list(job_types) if t)
                location = item.get("location") or ""

                jobs.append(
                    Job(
                        company=company,
                        role=role,
                        source=self.name,
                        job_url=item.get("url") or "",
                        description=clip(f"{desc}\n\nTags: {extra}".strip()),
                        location=location or ("Remote" if item.get("remote") else ""),
                        remote=bool(item.get("remote")) or looks_remote(location, extra),
                        posted_at=_epoch_to_iso(item.get("created_at")),
                    )
                )

            nxt = (payload.get("links") or {}).get("next")
            if not nxt:
                break
            url = nxt
        return jobs
