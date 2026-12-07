"""Offline fixture tests for LinkedIn Search sync behavior.

Exercises updater/sync_jobs.py::sync_payload with local fixtures. Does not
touch real data/ or drafts/ folders; every path is redirected to tmp_path.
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
        "<div class='card' data-id='existing00000001' data-mark='referral'>"
        "<h3>1. Acme Corp: Product Analyst</h3><div class='mark'></div></div>"
        "</section></body></html>"
    )
    for name in ("REPORT-latest.html", f"REPORT-{sj.ist_date()}.html"):
        (drafts / name).write_text(html, encoding="utf-8")
    return data, drafts


def _make_pre_existing_referral(tmp_path, data_dir):
    """Create a jobs.csv row for Acme Corp Product Analyst marked Referral."""
    from core.models import Job, JobStatus, Verification

    job = Job(
        company="Acme Corp",
        role="Product Analyst",
        job_url="https://www.linkedin.com/jobs/view/4000000007/",
        source="linkedin",
        status=JobStatus.REFERRAL.value,
        verification=Verification.OPEN.value,
    )
    (data_dir / "jobs.csv").write_text(
        "job_id,company,role,job_url,source,status,verification\n"
        f"{job.job_id},Acme Corp,Product Analyst,https://www.linkedin.com/jobs/view/4000000007/,linkedin,referral,open\n",
        encoding="utf-8",
    )
    return job


# ---- individual fixture tests ----

def test_external_link_preserves_query_parameter(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    job = {
        "jobId": "4000000001",
        "title": "Data Analyst",
        "company": "Contoso Ltd",
        "location": "Bengaluru, Karnataka, India",
        "work_mode": "Hybrid",
        "posted": "3 days ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "external_apply_url": "https://careers.contoso.com/apply/12345?utm_source=linkedin&campaign=da",
        "company_url": "https://www.linkedin.com/company/contoso-ltd/",
        "company_verified": True,
        "employee_count": "1001-5000 employees",
        "followers": "12K followers",
        "industry": "Software Development",
        "description": "We are hiring a Data Analyst with SQL and Power BI experience. 0-2 years.",
        "source": "linkedin_search",
    }
    result = sj.sync_payload({"jobs": [job]}, write_csv=False)
    assert result["added"] == 1
    assert result["duplicates"] == 0
    rec = result["results"][0]
    # Verify external_apply_url preserved query parameter.
    stored = sj._load_store()
    stored_rec = stored["jobs"][0]
    assert "utm_source=linkedin" in stored_rec["external_apply_url"]
    assert "campaign=da" in stored_rec["external_apply_url"]


def test_easy_apply_classified(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    job = {
        "jobId": "4000000002",
        "title": "BI Analyst",
        "company": "Fabrikam Inc",
        "location": "Remote, India",
        "work_mode": "Remote",
        "posted": "1 day ago",
        "easy_apply": True,
        "apply_method": "easy_apply",
        "external_apply_url": "",
        "company_url": "https://www.linkedin.com/company/fabrikam-inc/",
        "company_verified": True,
        "employee_count": "5001-10000 employees",
        "followers": "50K followers",
        "industry": "Software Development",
        "description": "BI Analyst role. Easy Apply only.",
        "source": "linkedin_search",
    }
    ev = sj.evaluate_job(job, cfg)
    assert ev["easy_apply"] is True
    assert ev["apply_method"] == "easy_apply"


def test_missing_button_is_unknown_not_external(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    job = {
        "jobId": "4000000003",
        "title": "Data Analyst",
        "company": "Mystery Co",
        "location": "Pune, Maharashtra, India",
        "work_mode": "On-site",
        "posted": "5 days ago",
        "easy_apply": False,
        "apply_method": "unknown",
        "external_apply_url": "",
        "company_url": "https://www.linkedin.com/company/mystery-co/",
        "company_verified": False,
        "employee_count": "11-50 employees",
        "followers": "500 followers",
        "industry": "Information Technology",
        "description": "Data Analyst role. No apply button visible on the page.",
        "source": "linkedin_search",
    }
    ev = sj.evaluate_job(job, cfg)
    assert ev["verdict"] == "reject"
    assert ev["apply_method"] == "unknown"


def test_stale_pane_falls_back_to_card(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    job = {
        "jobId": "4000000004",
        "title": "Data Analyst",
        "company": "Stale Corp",
        "location": "Chennai, Tamil Nadu, India",
        "work_mode": "Hybrid",
        "posted": "2 days ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "external_apply_url": "https://stalecorp.example.com/careers/job/999?ref=li",
        "company_url": "https://www.linkedin.com/company/stale-corp/",
        "company_verified": False,
        "employee_count": "201-500 employees",
        "followers": "2K followers",
        "industry": "Software Development",
        "description": "Data Analyst role at Stale Corp.",
        "source": "linkedin_search",
    }
    ev = sj.evaluate_job(job, cfg)
    # Small unverified employer -> reject.
    assert ev["verdict"] == "reject"


def test_same_employer_title_different_vacancy_ids(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    jobs = [
        {
            "jobId": "4000000005",
            "title": "Business Analyst",
            "company": "Globex Corp",
            "location": "Bengaluru, Karnataka, India",
            "work_mode": "Hybrid",
            "posted": "1 day ago",
            "easy_apply": False,
            "apply_method": "confirmed_external",
            "external_apply_url": "https://globex.example.com/apply/aaaa?utm_source=linkedin",
            "company_url": "https://www.linkedin.com/company/globex-corp/",
            "company_verified": True,
            "employee_count": "10001+ employees",
            "followers": "100K followers",
            "industry": "Software Development",
            "description": "Business Analyst role. Requirement A.",
            "source": "linkedin_search",
        },
        {
            "jobId": "4000000006",
            "title": "Business Analyst",
            "company": "Globex Corp",
            "location": "Bengaluru, Karnataka, India",
            "work_mode": "Hybrid",
            "posted": "1 day ago",
            "easy_apply": False,
            "apply_method": "confirmed_external",
            "external_apply_url": "https://globex.example.com/apply/bbbb?utm_source=linkedin",
            "company_url": "https://www.linkedin.com/company/globex-corp/",
            "company_verified": True,
            "employee_count": "10001+ employees",
            "followers": "100K followers",
            "industry": "Software Development",
            "description": "Business Analyst role. Requirement B.",
            "source": "linkedin_search",
        },
    ]
    result = sj.sync_payload({"jobs": jobs}, write_csv=False)
    assert result["added"] == 2
    assert result["duplicates"] == 0


def test_rediscovery_preserves_referral_status(monkeypatch, tmp_path):
    data, drafts = _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    # Pre-existing Referral job in jobs.csv.
    _make_pre_existing_referral(tmp_path, data)

    job = {
        "jobId": "4000000007",
        "title": "Product Analyst",
        "company": "Acme Corp",
        "location": "Hyderabad, Telangana, India",
        "work_mode": "Remote",
        "posted": "4 days ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "external_apply_url": "https://acme.example.com/careers/product-analyst?source=linkedin",
        "company_url": "https://www.linkedin.com/company/acme-corp/",
        "company_verified": True,
        "employee_count": "5001-10000 employees",
        "followers": "30K followers",
        "industry": "Software Development",
        "description": "Product Analyst role. SQL, Python, A/B testing.",
        "source": "linkedin_search",
    }
    result = sj.sync_payload({"jobs": [job]}, write_csv=True)
    assert result["added"] == 0
    assert result["duplicates"] == 1
    # Same LinkedIn job ID => duplicate. Referral status preserved in CSV.
    from storage.csv_store import CsvStore
    store = CsvStore(data / "jobs.csv")
    jobs = store.load()
    matched = [j for j in jobs.values() if j.company == "Acme Corp" and j.role == "Product Analyst"]
    assert matched, "Referral job should still exist in jobs.csv"
    assert matched[0].status == "referral", f"Expected referral, got {matched[0].status}"
    # Report has LinkedIn Search badge.
    report = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert "LinkedIn Search" in report


def test_verified_employer_without_employee_count_is_kept(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    job = {
        "jobId": "4000000008",
        "title": "Data Analyst",
        "company": "Northwind Traders",
        "location": "Bengaluru, Karnataka, India",
        "work_mode": "Hybrid",
        "posted": "2 days ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "external_apply_url": "https://northwind.example.com/apply/8",
        "company_url": "https://www.linkedin.com/company/northwind-traders/",
        "company_verified": True,
        "employee_count": "",
        "followers": "",
        "industry": "Software Development",
        "description": "Data Analyst role with SQL and Power BI.",
        "source": "linkedin_search",
    }
    ev = sj.evaluate_job(job, cfg)
    assert ev["verdict"] == "keep", ev["reject_reasons"]
    assert ev["trust_score"] >= 70


def test_duplicate_refreshes_csv_description(monkeypatch, tmp_path):
    data, _drafts = _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    base = {
        "jobId": "4000000009",
        "title": "Business Analyst",
        "company": "Globex Corp",
        "location": "Pune, Maharashtra, India",
        "work_mode": "Hybrid",
        "posted": "1 day ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "external_apply_url": "https://globex.example.com/apply/9",
        "company_url": "https://www.linkedin.com/company/globex-corp/",
        "company_verified": True,
        "employee_count": "10001+ employees",
        "followers": "100K followers",
        "industry": "Software Development",
        "description": "Short description.",
        "source": "linkedin_search",
    }
    first = sj.sync_payload({"jobs": [base]}, write_csv=True)
    assert first["added"] == 1

    longer = "Business Analyst role. " + ("Full requirements and responsibilities. " * 40)
    second = sj.sync_payload({"jobs": [{**base, "description": longer}]}, write_csv=True)
    assert second["duplicates"] == 1
    assert second["added"] == 0

    from storage.csv_store import CsvStore

    jobs = CsvStore(data / "jobs.csv").load()
    matched = [j for j in jobs.values() if j.company == "Globex Corp" and j.role == "Business Analyst"]
    assert matched
    assert "Full requirements and responsibilities." in matched[0].description
    stored = sj._load_store()["jobs"][0]
    assert "Full requirements and responsibilities." in stored["description"]


def test_full_description_reaches_report(monkeypatch, tmp_path):
    _data, drafts = _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    tail = "TAIL_MARKER_THE_END_OF_THE_POSTING"
    description = ("Job duties and requirements. " * 600) + tail
    assert len(description) > 8000
    job = {
        "jobId": "4000000010",
        "title": "Data Analyst",
        "company": "Globex Corp",
        "location": "Hyderabad, Telangana, India",
        "work_mode": "Remote",
        "posted": "1 day ago",
        "easy_apply": False,
        "apply_method": "confirmed_external",
        "external_apply_url": "https://globex.example.com/apply/10",
        "company_url": "https://www.linkedin.com/company/globex-corp/",
        "company_verified": True,
        "employee_count": "10001+ employees",
        "followers": "100K followers",
        "industry": "Software Development",
        "description": description,
        "source": "linkedin_search",
    }
    result = sj.sync_payload({"jobs": [job]}, write_csv=False)
    assert result["added"] == 1
    report = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert tail in report


def test_run_exceeding_200_records_truncated(monkeypatch, tmp_path):
    _prepare_workspace(monkeypatch, tmp_path)
    cfg = _cfg()
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    jobs = []
    for i in range(250):
        jobs.append({
            "jobId": f"40001{i:04d}",
            "title": f"Analyst Role {i}",
            "company": "Bulk Corp",
            "location": "Bengaluru, Karnataka, India",
            "work_mode": "Remote",
            "posted": "1 day ago",
            "easy_apply": False,
            "apply_method": "confirmed_external",
            "external_apply_url": f"https://bulk.example.com/apply/{i}?q=1",
            "company_url": "https://www.linkedin.com/company/bulk-corp/",
            "company_verified": True,
            "employee_count": "10001+ employees",
            "followers": "100K followers",
            "industry": "Software Development",
            "description": f"Analyst role number {i}.",
            "source": "linkedin_search",
        })
    result = sj.sync_payload({"jobs": jobs}, write_csv=False)
    assert result["truncated"] is True
    assert result["truncated_count"] == 50
    assert result["added"] + result["duplicates"] + result["rejected"] <= 200
