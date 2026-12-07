"""Tests for the LinkedIn Recommended openings filter and report injector.

These tests never touch the real data/ or drafts/ folders: every path is
redirected to pytest's tmp_path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from updater import sync_jobs as sj


def _cfg(**overrides):
    cfg = sj.load_config()
    cfg["settings"] = {**cfg["settings"], "llm_verify_ambiguous": False, **overrides}
    return cfg


def _job(**overrides):
    base = {
        "jobId": "1234567890",
        "title": "Data Analyst",
        "company": "Google",
        "location": "Bengaluru, Karnataka, India",
        "work_mode": "Hybrid",
        "posted": "2 hours ago",
        "easy_apply": True,
        "company_verified": True,
        "employee_count": "10,001+ employees",
        "followers": "5M followers",
        "industry": "Software Development",
        "description": "Hiring a data analyst with SQL, Python and Power BI. 0-2 years.",
        "company_url": "https://www.linkedin.com/company/google/",
    }
    base.update(overrides)
    return base


def _prepare_workspace(monkeypatch, tmp_path: Path):
    data = tmp_path / "data"
    drafts = tmp_path / "drafts"
    data.mkdir()
    drafts.mkdir()
    monkeypatch.setattr(sj, "DATA_DIR", data)
    monkeypatch.setattr(sj, "DRAFTS_DIR", drafts)
    monkeypatch.setattr(sj, "JOBS_CSV", data / "jobs.csv")
    monkeypatch.setattr(sj, "STORE_FILE", data / "linkedin_recommended.json")
    monkeypatch.setattr(sj, "BACKUP_DIR", tmp_path / "backups" / "linkedin-opening")
    html = (
        "<!doctype html><html><head><title>Report</title></head><body>"
        "<section class='tab' id='tab-jobs'>"
        "<h2>New today: verified open</h2>"
        "<div class='card' data-id='existing00000001' data-mark='applied'>"
        "<h3>1. Existing Co: Data Analyst</h3><div class='mark'></div></div>"
        "</section></body></html>"
    )
    for name in ("REPORT-latest.html", f"REPORT-{sj.ist_date()}.html"):
        (drafts / name).write_text(html, encoding="utf-8")
    return data, drafts


def test_trusted_mnc_is_kept_with_verified_label():
    ev = sj.evaluate_job(_job(), _cfg())
    assert ev["verdict"] == "keep"
    assert ev["trust"] == "Verified MNC"
    assert ev["easy_apply"] is True
    assert ev["canonical_url"] == "https://www.linkedin.com/jobs/view/1234567890/"


def test_training_institute_is_rejected():
    ev = sj.evaluate_job(_job(company="Besant Technologies", jobId="2234567890"), _cfg())
    assert ev["verdict"] == "reject"
    assert any("Blacklisted company" in reason for reason in ev["reject_reasons"])


def test_company_name_training_flag_is_rejected():
    ev = sj.evaluate_job(_job(company="Fake Training Academy", jobId="3234567890"), _cfg())
    assert ev["verdict"] == "reject"
    assert any("training/placement" in reason for reason in ev["reject_reasons"])


def test_description_training_trap_is_rejected():
    ev = sj.evaluate_job(
        _job(
            company="Quick Career Analytics",
            jobId="4234567890",
            company_verified=False,
            employee_count="11-50 employees",
            description=(
                "Training cum placement. Pay after placement. Registration fee applicable. "
                "100% placement guarantee. Stipend based training for 3 months."
            ),
        ),
        _cfg(),
    )
    assert ev["verdict"] == "reject"
    assert ev["red_flags"]
    assert any("pay-after-placement" in flag for flag in ev["red_flags"])


def test_edtech_role_is_rejected_but_tier1_exception_is_kept():
    rejected = sj.evaluate_job(
        _job(company="Some Coaching Institute", jobId="5234567890", industry="E-Learning"),
        _cfg(),
    )
    assert rejected["verdict"] == "reject"

    kept = sj.evaluate_job(
        _job(company="Unacademy", jobId="6234567890", industry="E-Learning", title="Software Engineer"),
        _cfg(),
    )
    assert kept["verdict"] == "keep"
    assert kept["trust"] == "Verified EdTech"


def test_unknown_small_employer_is_rejected():
    ev = sj.evaluate_job(
        _job(
            company="Tiny Unknown Labs",
            jobId="7234567890",
            company_verified=False,
            employee_count="11-50 employees",
            followers="",
            description="Data analyst role. 1-3 years.",
        ),
        _cfg(),
    )
    assert ev["verdict"] == "reject"


def test_relative_posted_date_is_parsed():
    parsed = sj._parse_relative_posted("3 days ago", "2026-11-28T00:00:00+00:00")
    assert parsed.startswith("2026-11-25")


def test_sync_dedupes_and_injects_cards(monkeypatch, tmp_path):
    data, drafts = _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    first = sj.sync_payload({"jobs": [_job()]}, write_csv=False)
    assert first["added"] == 1
    assert first["duplicates"] == 0
    assert (data / "linkedin_recommended.json").exists()

    report = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert sj.SECTION_START in report
    assert "LinkedIn Opening" in report
    assert "Easy Apply" in report
    assert "Verified MNC" in report
    assert "https://www.linkedin.com/jobs/view/1234567890/" in report
    assert "data-li-job-id='1234567890'" in report
    assert (tmp_path / "backups" / "linkedin-opening").exists()

    second = sj.sync_payload({"jobs": [_job()]}, write_csv=False)
    assert second["added"] == 0
    assert second["duplicates"] == 1
    assert second["rejected"] == 0


def test_sync_rejects_blacklisted_and_keeps_section(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    result = sj.sync_payload(
        {"jobs": [_job(company="QSpiders", jobId="8234567890")]},
        write_csv=False,
    )
    assert result["added"] == 0
    assert result["rejected"] == 1
    assert result["results"][0]["status"] == "rejected"


def test_reinjection_preserves_existing_marks(monkeypatch, tmp_path):
    data, drafts = _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)
    sj.sync_payload({"jobs": [_job()]}, write_csv=False)

    report_path = drafts / "REPORT-latest.html"
    report = report_path.read_text(encoding="utf-8")
    job_id = sj.make_job_id("Google", "Data Analyst", "https://www.linkedin.com/jobs/view/1234567890/")
    report = report.replace(
        f"data-id='{job_id}' data-mark='unchecked'",
        f"data-id='{job_id}' data-mark='applied'",
        1,
    )
    report_path.write_text(report, encoding="utf-8")

    sj.inject_saved_into_reports(drafts)
    updated = report_path.read_text(encoding="utf-8")
    assert f"data-id='{job_id}' data-mark='applied'" in updated


def test_duplicate_against_existing_csv_row(monkeypatch, tmp_path):
    data, _ = _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    from core.models import Job

    existing = Job(
        company="Google",
        role="Data Analyst",
        job_url="https://www.linkedin.com/jobs/view/1234567890/",
        source="linkedin",
    )
    (data / "jobs.csv").write_text(
        "job_id,company,role,job_url,source\n"
        f"{existing.job_id},Google,Data Analyst,https://www.linkedin.com/jobs/view/1234567890/,linkedin\n",
        encoding="utf-8",
    )

    result = sj.sync_payload({"jobs": [_job()]}, write_csv=False)
    assert result["added"] == 0
    assert result["duplicates"] == 1
