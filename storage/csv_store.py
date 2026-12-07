"""CSV store. The human readable record of every job the agent has ever seen.

Upsert semantics keyed on job_id. Writes are atomic via a temp file so an
interrupted run can never leave you with a half written jobs.csv.
"""

from __future__ import annotations

import csv
import shutil
from datetime import datetime
from pathlib import Path

from core.models import FIELDNAMES, Job


def merge_seen(prior: Job, job: Job) -> None:
    """Refresh a known job from today's listing without losing anything you
    or an earlier verification recorded."""
    # A Workday list answer carries a thin description; keep the full text
    # that verification fetched from the detail page.
    if job.description and len(job.description) >= len(prior.description or "") * 0.8:
        prior.description = job.description
    # Verification may have replaced "2 Locations" with the real places.
    if job.location and not (prior.verification == "open" and prior.location and job.location.endswith("Locations")):
        prior.location = job.location
    prior.job_url = job.job_url or prior.job_url
    prior.salary_min = job.salary_min or prior.salary_min
    prior.salary_max = job.salary_max or prior.salary_max
    prior.contact_email = job.contact_email or prior.contact_email
    # Never replace a date the employer's system gave us with an estimate.
    if job.posted_at and (job.posted_verified or not prior.posted_verified):
        prior.posted_at = job.posted_at
        prior.posted_verified = job.posted_verified
    prior.req_id = prior.req_id or job.req_id
    prior.original_source = job.original_source or prior.original_source
    if job.experience and not prior.experience:
        prior.experience = job.experience
    if job.notes and job.notes.startswith("[gemini-sheet] "):
        extra_notes = [p.strip() for p in (prior.notes or "").split(" | ") if p.strip() and not p.strip().startswith("[gemini-sheet] ")]
        prior.notes = " | ".join([job.notes] + extra_notes)[:400]
    prior.last_seen = job.scraped_at
    if prior.verification == "closed":
        # It is listed again. Do not assume it is open; check it again.
        # (Expired is decided by the posting date, so it is left alone.)
        prior.verification = ""
        prior.closed_at = ""
        if "reappeared after closing" not in (prior.notes or ""):
            prior.notes = " | ".join(x for x in (prior.notes, "reappeared after closing") if x)[:400]
    prior.touch()


class CsvStore:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> dict[str, Job]:
        if not self.path.exists():
            return {}
        out: dict[str, Job] = {}
        with self.path.open("r", encoding="utf-8", newline="") as fh:
            for row in csv.DictReader(fh):
                job = Job.from_row(row)
                if job.job_id:
                    out[job.job_id] = job
        return out

    def save(self, jobs: dict[str, Job]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".csv.tmp")
        ordered = sorted(
            jobs.values(), key=lambda j: (-j.score, j.company.lower(), j.role.lower())
        )
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=FIELDNAMES, extrasaction="ignore")
            w.writeheader()
            for job in ordered:
                w.writerow(job.to_row())
        tmp.replace(self.path)

    def upsert(self, incoming: list[Job]) -> tuple[dict[str, Job], int, int]:
        """Merge new jobs into the existing record.

        Returns (all_jobs, new_count, duplicate_count). An existing job keeps
        its decision, draft path and notes; only the live posting fields get
        refreshed, so your own annotations are never clobbered by a re-run.
        """
        existing = self.load()
        new = dupes = 0
        for job in incoming:
            prior = existing.get(job.job_id)
            if prior is None:
                existing[job.job_id] = job
                new += 1
                continue
            dupes += 1
            merge_seen(prior, job)
        return existing, new, dupes

    def backup(self, backup_dir: Path) -> Path | None:
        if not self.path.exists():
            return None
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d")
        dest = backup_dir / f"jobs-{stamp}.csv"
        shutil.copy2(self.path, dest)
        return dest
