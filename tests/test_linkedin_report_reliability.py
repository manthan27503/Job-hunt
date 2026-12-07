"""Persistence regressions for LinkedIn Search saves and HTML injection."""

from __future__ import annotations

from pathlib import Path

from updater import sync_jobs as sj


def _workspace(monkeypatch, tmp_path: Path, *, report: bool = True):
    data = tmp_path / "data"
    drafts = tmp_path / "drafts"
    data.mkdir()
    drafts.mkdir()
    monkeypatch.setattr(sj, "DATA_DIR", data)
    monkeypatch.setattr(sj, "DRAFTS_DIR", drafts)
    monkeypatch.setattr(sj, "JOBS_CSV", data / "jobs.csv")
    monkeypatch.setattr(sj, "STORE_FILE", data / "linkedin_recommended.json")
    monkeypatch.setattr(sj, "BACKUP_DIR", tmp_path / "backups" / "linkedin-opening")
    if report:
        html = (
            "<!doctype html><html><head><title>Report</title></head><body>"
            "<section class='tab' id='tab-jobs'><h2>New today: verified open</h2>"
            "</section></body></html>"
        )
        for name in ("REPORT-latest.html", f"REPORT-{sj.ist_date()}.html"):
            (drafts / name).write_text(html, encoding="utf-8")
    cfg = sj.load_config()
    cfg["settings"] = {**cfg["settings"], "llm_verify_ambiguous": False}
    monkeypatch.setattr(sj, "load_config", lambda: cfg)
    return data, drafts


def _job(**overrides):
    job = {
        "jobId": "1234567890",
        "title": "Data Analyst",
        "company": "Google",
        "location": "Bengaluru, Karnataka, India",
        "posted": "2 hours ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "company_verified": True,
        "employee_count": "10,001+ employees",
        "followers": "5M followers",
        "industry": "Software Development",
        "description": "Hiring a data analyst with SQL, Python and Power BI. 0-2 years.",
        "source": "linkedin_search",
    }
    job.update(overrides)
    return job


def test_sync_creates_latest_report_when_no_report_exists(monkeypatch, tmp_path):
    _data, drafts = _workspace(monkeypatch, tmp_path, report=False)
    result = sj.sync_payload({"jobs": [_job()]}, write_csv=False)
    report = drafts / "REPORT-latest.html"
    assert result["added"] == 1
    assert report.exists()
    assert str(report) in result["reports_changed"]
    text = report.read_text(encoding="utf-8")
    assert "data-li-job-id='1234567890'" in text
    assert "Hiring a data analyst" in text


def test_report_does_not_truncate_a_long_stored_description(monkeypatch, tmp_path):
    _data, drafts = _workspace(monkeypatch, tmp_path)
    tail = "TAIL_AFTER_TWENTY_THOUSAND_CHARACTERS"
    description = ("Complete responsibility and qualification text. " * 500) + tail
    assert len(description) > 20000
    result = sj.sync_payload(
        {"jobs": [_job(description=description)]}, write_csv=False
    )
    assert result["added"] == 1
    report = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert tail in report


def test_full_report_regeneration_restores_saved_linkedin_cards(monkeypatch, tmp_path):
    from core.models import RunResult
    from core.report import write_report

    _data, drafts = _workspace(monkeypatch, tmp_path)
    tail = "LINKEDIN_DESCRIPTION_SURVIVES_FULL_REPORT_REBUILD"
    result = sj.sync_payload(
        {"jobs": [_job(description=f"Full LinkedIn description. {tail}")]},
        write_csv=False,
    )
    assert result["added"] == 1

    write_report({}, RunResult(), [], drafts)
    for name in ("REPORT-latest.html", f"REPORT-{sj.ist_date()}.html"):
        report = (drafts / name).read_text(encoding="utf-8")
        assert "data-li-job-id='1234567890'" in report
        assert tail in report
