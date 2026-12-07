"""Tests for the LinkedIn recommended openings collector."""

from __future__ import annotations

import json
from pathlib import Path

from collectors.linkedin import LinkedInCollector
from core.models import Job


def test_not_configured_when_store_missing(tmp_path):
    settings = _settings(tmp_path)
    settings.linkedin_store_path = tmp_path / "missing.json"
    collector = LinkedInCollector(settings)
    assert collector.not_configured()


def test_fetch_converts_store_records_to_jobs(tmp_path):
    store = tmp_path / "linkedin_recommended.json"
    store.write_text(
        json.dumps(
            {
                "jobs": [
                    {
                        "job_id": "abc123",
                        "company": "Google",
                        "title": "Data Analyst",
                        "canonical_url": "https://www.linkedin.com/jobs/view/1234567890/",
                        "location": "Bengaluru, Karnataka, India",
                        "work_mode": "Hybrid",
                        "posted_at": "2026-11-28T00:00:00+00:00",
                        "description": "SQL and Python.",
                        "trust_score": 95,
                        "trust": "Verified MNC",
                        "easy_apply": True,
                        "li_job_id": "1234567890",
                        "fetched_at": "2026-11-28T05:00:00+00:00",
                        "experience": "0-2 years",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = _settings(tmp_path)
    settings.linkedin_store_path = store
    collector = LinkedInCollector(settings)
    assert not collector.not_configured()
    jobs = collector.fetch(None)
    assert len(jobs) == 1
    job = jobs[0]
    assert isinstance(job, Job)
    assert job.company == "Google"
    assert job.role == "Data Analyst"
    assert job.source == "linkedin_opening"
    assert job.job_url == "https://www.linkedin.com/jobs/view/1234567890/"
    assert job.job_id == "abc123"
    assert job.score == 95
    assert job.remote is False


def test_fetch_skips_records_without_company_or_title(tmp_path):
    store = tmp_path / "linkedin_recommended.json"
    store.write_text(
        json.dumps({"jobs": [{"company": "Google"}, {"title": "Analyst"}, {}]}),
        encoding="utf-8",
    )
    settings = _settings(tmp_path)
    settings.linkedin_store_path = store
    collector = LinkedInCollector(settings)
    assert collector.fetch(None) == []


def _settings(tmp_path):
    from types import SimpleNamespace

    return SimpleNamespace(linkedin_store_path=tmp_path / "linkedin_recommended.json")
