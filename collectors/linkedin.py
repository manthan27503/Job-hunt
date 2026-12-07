"""Collector for LinkedIn Recommended openings harvested by the Chrome extension.

LinkedIn is deliberately never fetched over HTTP (see `collectors.base.NO_FETCH_HOSTS`).
Instead, the extension reads the page you are already logged into and posts the
batch to the local receiver, which stores it in `data/linkedin_recommended.json`.
This collector simply reads that store and turns the kept openings into normal
`Job` objects, so a `jobhunt run` picks them up for scoring, dedupe and the
report alongside every other source.

Enable it by adding `linkedin` (or `linkedin_opening`) to ENABLED_COLLECTORS in
`.env`. It is optional and degrades gracefully: with no store yet it reports
"not configured" instead of failing.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from collectors.base import Collector
from config import Settings
from core.clock import now_utc
from core.models import Job, make_job_id
from updater.sync_jobs import STORE_FILE, _load_store, SOURCE


class LinkedInCollector(Collector):
    name = "extension_jobs"

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self.store_path = getattr(settings, "linkedin_store_path", None) or STORE_FILE

    def not_configured(self) -> str:
        path = Path(self.store_path)
        if not path.exists():
            return "no LinkedIn recommended store yet (run the Chrome extension scan first)"
        try:
            store = _load_store() if path == STORE_FILE else json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return "LinkedIn recommended store is unreadable"
        if not (store.get("jobs") if isinstance(store, dict) else None):
            return "LinkedIn recommended store is empty (run the Chrome extension scan first)"
        return ""

    def targets(self) -> list[str]:
        return ["linkedin_recommended"]

    def fetch(self, client) -> list[Job]:
        path = Path(self.store_path)
        if not path.exists():
            return []
        try:
            store = _load_store() if path == STORE_FILE else json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        records = store.get("jobs") if isinstance(store, dict) else None
        if not isinstance(records, list):
            return []

        out: list[Job] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            company = str(rec.get("company") or "").strip()
            title = str(rec.get("title") or "").strip()
            if not company or not title:
                continue
            url = str(rec.get("canonical_url") or rec.get("url") or "").strip()
            job_id = str(rec.get("job_id") or make_job_id(company, title, url))
            location = str(rec.get("location") or "").strip()
            remote = "remote" in f"{location} {rec.get('work_mode', '')}".lower()
            posted = str(rec.get("posted_at") or rec.get("posted") or "").strip()
            score = int(rec.get("trust_score") or 0)
            easy = bool(rec.get("easy_apply"))
            notes = (
                f"[linkedin-opening] easy_apply={easy}; trust={rec.get('trust', '')}; "
                f"li_job_id={rec.get('li_job_id', '')}; fetched={rec.get('fetched_at', '')}"
            )
            job = Job(
                company=company,
                role=title,
                source=SOURCE,
                job_url=url,
                description=str(rec.get("description") or ""),
                location=location,
                remote=remote,
                posted_at=posted,
                job_id=job_id,
                score=score,
                rule_score=score,
                decision="WATCH",
                reason=f"LinkedIn Recommended: {rec.get('trust', 'Verified Employer')} (trust {score}/100)",
                experience=str(rec.get("experience") or ""),
                eligibility="eligible",
                verification="open",
                status="scored",
                notes=notes,
            )
            out.append(job)
        return out

    def probe_one(self, client, target: str) -> tuple[int, str]:
        try:
            jobs = self.fetch(client)
            return len(jobs), ""
        except Exception as exc:  # noqa: BLE001
            return 0, str(exc)
