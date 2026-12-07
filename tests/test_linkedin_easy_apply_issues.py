"""Tests for unified LinkedIn Easy Apply issue reporting, coexistence with
LinkedIn Recommended Openings, resolution on apply, and safe settings defaults.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import httpx
import pytest

from core.marks import apply_tick
from core.models import JobStatus, RunResult
from core.report import write_report
from storage.csv_store import CsvStore
from tools import sync_server as ts
from updater import sync_jobs as sj


@pytest.fixture()
def isolated_receiver(monkeypatch, tmp_path: Path):
    data = tmp_path / "data"
    drafts = tmp_path / "drafts"
    data.mkdir()
    drafts.mkdir()

    for mod in (sj, ts):
        monkeypatch.setattr(mod, "DATA_DIR", data)
        monkeypatch.setattr(mod, "DRAFTS_DIR", drafts)
        monkeypatch.setattr(mod, "JOBS_CSV", data / "jobs.csv")
        monkeypatch.setattr(mod, "APPLICATIONS_FILE", data / "applications.jsonl")

    monkeypatch.setattr(sj, "STORE_FILE", data / "linkedin_recommended.json")
    monkeypatch.setattr(sj, "EASY_APPLY_ISSUES_FILE", data / "linkedin_easy_apply_issues.json")
    monkeypatch.setattr(sj, "BACKUP_DIR", tmp_path / "backups" / "linkedin-opening")
    monkeypatch.setattr(ts, "JOBS_DB", data / "jobs.db")
    monkeypatch.setattr(ts, "ANSWERS_FILE", data / "apply_answers.json")

    cfg = sj.load_config()
    cfg["settings"] = {**cfg["settings"], "llm_verify_ambiguous": False}
    monkeypatch.setattr(sj, "load_config", lambda: cfg)

    ts._WARMUP_DONE.set()
    server = ts._SyncHTTPServer(("127.0.0.1", 0), ts.SyncHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield base, data, drafts
    finally:
        server.shutdown()
        server.server_close()
        ts._WARMUP_DONE.clear()


def test_easy_apply_issue_creates_report_heading_and_coexists_with_external(isolated_receiver):
    base, data, drafts = isolated_receiver

    with httpx.Client(timeout=20) as client:
        # 1. Record an Easy Apply failure (no pre-existing report yet)
        ea_resp = client.post(
            f"{base}/api/linkedin/easy_apply_outcome",
            json={
                "jobId": "5000000001",
                "title": "Data Analyst",
                "company": "Flipkart",
                "location": "Bengaluru, India",
                "work_mode": "Hybrid",
                "posted": "1 day ago",
                "applied": False,
                "status": "NEEDS_YOU",
                "step": "Step 2 (50%)",
                "reason": "Blocked on Step 2 (50%): unanswered required field(s) — Years of Looker Studio",
                "unanswered": ["Years of Looker Studio"],
                "validation_errors": ["Enter a whole number between 0 and 50"],
                "description": "Full JD for Flipkart Data Analyst role.",
            },
        )
        assert ea_resp.status_code == 200
        ea_data = ea_resp.json()
        assert ea_data["saved"] is True
        assert ea_data["outcome"] == "issue"
        assert ea_data["issue_kind"] == "needs_you"

        # 2. Save a non-Easy-Apply (external) job just like earlier
        ext_resp = client.post(
            f"{base}/api/linkedin/recommended",
            json={
                "jobs": [{
                    "jobId": "5000000002",
                    "title": "Business Analyst",
                    "company": "Google",
                    "location": "Bengaluru, India",
                    "posted": "2 hours ago",
                    "easy_apply": False,
                    "apply_method": "confirmed_external",
                    "external_apply_url": "https://careers.google.com/jobs/123",
                    "company_verified": True,
                    "employee_count": "10,001+ employees",
                    "industry": "Software Development",
                    "description": "SQL and Python analyst role.",
                    "source": "linkedin_search",
                }]
            },
        )
        assert ext_resp.status_code == 200
        assert ext_resp.json()["added"] == 1

    latest_html = drafts / "REPORT-latest.html"
    latest_md = drafts / "REPORT-latest.md"
    assert latest_html.exists()
    assert latest_md.exists()

    html_text = latest_html.read_text(encoding="utf-8")
    assert sj.EA_SECTION_START in html_text
    assert sj.SECTION_START in html_text
    assert "LinkedIn Easy Apply &mdash; Needs Manual Action" in html_text
    assert "LinkedIn Recommended Openings" in html_text
    assert "Flipkart: Data Analyst" in html_text
    assert "Years of Looker Studio" in html_text
    assert "Enter a whole number between 0 and 50" in html_text
    assert "Google: Business Analyst" in html_text
    assert "data-li-job-id='5000000001'" in html_text
    assert "data-li-job-id='5000000002'" in html_text

    md_text = latest_md.read_text(encoding="utf-8")
    assert "## LinkedIn Easy Apply - Needs Manual Action" in md_text
    assert "## LinkedIn Recommended Openings" in md_text
    assert "Years of Looker Studio" in md_text

    # 3. Full write_report regeneration preserves BOTH LinkedIn headings
    all_jobs = CsvStore(data / "jobs.csv").load()
    write_report(all_jobs, RunResult(), [], drafts)
    rebuilt_html = latest_html.read_text(encoding="utf-8")
    assert "LinkedIn Easy Apply &mdash; Needs Manual Action" in rebuilt_html
    assert "LinkedIn Recommended Openings" in rebuilt_html
    assert "Flipkart: Data Analyst" in rebuilt_html
    assert "Google: Business Analyst" in rebuilt_html


def test_easy_apply_issue_clears_when_applied_or_marked(isolated_receiver, tmp_path: Path):
    base, data, drafts = isolated_receiver

    with httpx.Client(timeout=20) as client:
        r1 = client.post(
            f"{base}/api/linkedin/easy_apply_outcome",
            json={
                "jobId": "6000000001",
                "title": "Product Analyst",
                "company": "Swiggy",
                "location": "Bengaluru, India",
                "applied": False,
                "status": "COULDNT",
                "reason": "Paused at Review/Submit step (Auto-Submit is turned off)",
            },
        )
        assert r1.status_code == 200
        job_id = r1.json()["job_id"]
        assert "Swiggy: Product Analyst" in (drafts / "REPORT-latest.html").read_text(encoding="utf-8")

        # Mark as applied via a subsequent successful Easy Apply outcome
        r2 = client.post(
            f"{base}/api/linkedin/easy_apply_outcome",
            json={
                "jobId": "6000000001",
                "title": "Product Analyst",
                "company": "Swiggy",
                "location": "Bengaluru, India",
                "applied": True,
                "status": "APPLIED",
            },
        )
        assert r2.status_code == 200
        assert r2.json()["applied"] is True

    updated_html = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert sj.EA_SECTION_START not in updated_html
    assert CsvStore(data / "jobs.csv").load()[job_id].status == JobStatus.APPLIED.value

    # Now test clearing via report radio tick (`apply_tick`)
    with httpx.Client(timeout=20) as client:
        r3 = client.post(
            f"{base}/api/linkedin/easy_apply_outcome",
            json={
                "jobId": "6000000002",
                "title": "BI Analyst",
                "company": "Zomato",
                "location": "Gurugram, India",
                "applied": False,
                "status": "NEEDS_YOU",
                "reason": "Missing answer for relocation",
                "unanswered": ["Relocation preference"],
            },
        )
        jid2 = r3.json()["job_id"]

    class _SettingsStub:
        data_dir = data
        draft_dir = drafts

    code, _ = apply_tick(_SettingsStub(), jid2, "applied")
    assert code == 200
    after_tick_html = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert "Zomato: BI Analyst" not in after_tick_html.split("<!--applied:start-->")[0]


def test_settings_defaults_and_fast_blacklist_check(isolated_receiver):
    base, _, _ = isolated_receiver
    with httpx.Client(timeout=15) as client:
        s_resp = client.get(f"{base}/api/linkedin/settings")
        assert s_resp.status_code == 200
        body = s_resp.json()
        assert "defaults" in body
        assert len(body["defaults"]["default_queries"]) >= 3
        serialized = json.dumps(body)
        assert "nvapi-" not in serialized
        assert "API_KEY" not in serialized

        # Fast blacklist check rejects Besant Technologies, allows normal small startup
        blk = client.post(
            f"{base}/api/linkedin/check",
            json={"fast": True, "job": {"jobId": "7000000001", "title": "Data Analyst", "company": "Besant Technologies", "easy_apply": True}},
        )
        assert blk.status_code == 200
        assert blk.json()["hard_reject"] is True

        startup = client.post(
            f"{base}/api/linkedin/check",
            json={"fast": True, "job": {"jobId": "7000000002", "title": "Data Analyst", "company": "Small Legit Startup", "easy_apply": True, "employee_count": "11-50 employees"}},
        )
        assert startup.status_code == 200
        assert startup.json()["hard_reject"] is False


def test_scan_error_skipped_job_is_recorded_in_report(isolated_receiver):
    base, _data, drafts = isolated_receiver
    with httpx.Client(timeout=20) as client:
        resp = client.post(
            f"{base}/api/linkedin/easy_apply_outcome",
            json={
                "jobId": "8000000001",
                "title": "Business Analyst",
                "company": "Acme Corp",
                "location": "Pune, India",
                "applied": False,
                "status": "SCAN_ERROR",
                "issue_kind": "scan_error",
                "reason": "Skipped after error: Detached DOM element while reading detail pane",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["saved"] is True
        assert data["issue_kind"] == "scan_error"

    html_text = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert "Skipped (Error)" in html_text
    assert "Skipped — Error During Scan" in html_text
    assert "Acme Corp: Business Analyst" in html_text
    assert "Detached DOM element while reading detail pane" in html_text


def test_needs_review_issue_kind_preserved_and_logged_as_needs_you(isolated_receiver):
    base, data, drafts = isolated_receiver
    with httpx.Client(timeout=20) as client:
        resp = client.post(
            f"{base}/api/linkedin/easy_apply_outcome",
            json={
                "jobId": "8100000001",
                "title": "Product Analyst",
                "company": "PhonePe",
                "location": "Bengaluru, India",
                "applied": False,
                "status": "NEEDS_YOU",
                "issue_kind": "needs_review",
                "reason": "Flagged for manual review before applying",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["saved"] is True
        assert body["issue_kind"] == "needs_review"

    html_text = (drafts / "REPORT-latest.html").read_text(encoding="utf-8")
    assert "Needs Review" in html_text
    assert "PhonePe: Product Analyst" in html_text

    apps_lines = [
        json.loads(line)
        for line in (data / "applications.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(row["job_id"] == body["job_id"] and row["result"] == "needs_you" for row in apps_lines)


def test_record_easy_apply_issue_reuses_existing_csv_row_by_li_id_and_canonical_url(monkeypatch, tmp_path: Path):
    from core.models import Decision, Job, Verification

    data = tmp_path / "data"
    drafts = tmp_path / "drafts"
    data.mkdir()
    drafts.mkdir()

    monkeypatch.setattr(sj, "DATA_DIR", data)
    monkeypatch.setattr(sj, "DRAFTS_DIR", drafts)
    monkeypatch.setattr(sj, "JOBS_CSV", data / "jobs.csv")
    monkeypatch.setattr(sj, "APPLICATIONS_FILE", data / "applications.jsonl")
    monkeypatch.setattr(sj, "EASY_APPLY_ISSUES_FILE", data / "linkedin_easy_apply_issues.json")
    monkeypatch.setattr(sj, "STORE_FILE", data / "linkedin_recommended.json")
    monkeypatch.setattr(sj, "BACKUP_DIR", tmp_path / "backups" / "linkedin-opening")

    existing_li = Job(
        job_id="existing_li_row1",
        company="Flipkart Internet Private Limited",
        role="Senior Data Analyst - Growth",
        source="linkedin",
        job_url="https://www.linkedin.com/jobs/search/?currentJobId=9123456789&trk=public",
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    existing_ext = Job(
        job_id="existing_ext_row",
        company="Acme Corp",
        role="BI Analyst",
        source="linkedin",
        job_url="https://careers.acme.example/jobs/42?utm_source=linkedin",
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    CsvStore(data / "jobs.csv").save({existing_li.job_id: existing_li, existing_ext.job_id: existing_ext})

    res_li = sj.record_easy_apply_issue(
        {
            "jobId": "9123456789",
            "title": "Senior Data Analyst",
            "company": "Flipkart",
            "url": "https://www.linkedin.com/jobs/view/9123456789/",
            "issue_kind": "needs_you",
            "unanswered": ["Expected CTC"],
        },
        write_csv=True,
        inject=False,
    )
    assert res_li["job_id"] == existing_li.job_id

    res_ext = sj.record_easy_apply_issue(
        {
            "title": "Business Intelligence Analyst",
            "company": "Acme",
            "url": "https://careers.acme.example/jobs/42/",
            "issue_kind": "needs_review",
            "reason": "Manual check required",
        },
        write_csv=True,
        inject=False,
    )
    assert res_ext["job_id"] == existing_ext.job_id

    reloaded = CsvStore(data / "jobs.csv").load()
    assert set(reloaded.keys()) == {existing_li.job_id, existing_ext.job_id}
    assert "Expected CTC" in reloaded[existing_li.job_id].notes
    assert "[needs_review]" in reloaded[existing_ext.job_id].notes


def test_standalone_sync_jobs_handler_status_and_easy_apply_outcome(monkeypatch, tmp_path: Path):
    import subprocess
    import sys

    # Verify fresh imports in both orders trigger no circular import errors.
    for stmt in (
        "import updater.sync_jobs, tools.sync_server",
        "import tools.sync_server, updater.sync_jobs",
    ):
        proc = subprocess.run(
            [sys.executable, "-c", stmt],
            cwd=str(Path(__file__).resolve().parent.parent),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr

    data = tmp_path / "data"
    drafts = tmp_path / "drafts"
    data.mkdir()
    drafts.mkdir()

    monkeypatch.setattr(sj, "DATA_DIR", data)
    monkeypatch.setattr(sj, "DRAFTS_DIR", drafts)
    monkeypatch.setattr(sj, "JOBS_CSV", data / "jobs.csv")
    monkeypatch.setattr(sj, "APPLICATIONS_FILE", data / "applications.jsonl")
    monkeypatch.setattr(sj, "STORE_FILE", data / "linkedin_recommended.json")
    monkeypatch.setattr(sj, "EASY_APPLY_ISSUES_FILE", data / "linkedin_easy_apply_issues.json")
    monkeypatch.setattr(sj, "BACKUP_DIR", tmp_path / "backups" / "linkedin-opening")

    server = sj._Server(("127.0.0.1", 0), sj.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with httpx.Client(timeout=20) as client:
            st = client.get(f"{base}/api/status")
            assert st.status_code == 200
            st_json = st.json()
            assert st_json["status"] == "online"
            assert "easy_apply_outcome" in st_json["capabilities"]
            assert "scan_error" in st_json["capabilities"]

            issue_resp = client.post(
                f"{base}/api/linkedin/easy_apply_outcome",
                json={
                    "jobId": "9200000001",
                    "title": "Analytics Engineer",
                    "company": "Razorpay",
                    "location": "Bengaluru, India",
                    "applied": False,
                    "status": "NEEDS_YOU",
                    "issue_kind": "needs_review",
                    "reason": "Review salary question",
                },
            )
            assert issue_resp.status_code == 200
            issue_data = issue_resp.json()
            assert issue_data["saved"] is True
            assert issue_data["outcome"] == "issue"
            assert issue_data["issue_kind"] == "needs_review"

            applied_resp = client.post(
                f"{base}/api/linkedin/easy_apply_outcome",
                json={
                    "jobId": "9200000001",
                    "title": "Analytics Engineer",
                    "company": "Razorpay",
                    "location": "Bengaluru, India",
                    "applied": True,
                    "status": "APPLIED",
                },
            )
            assert applied_resp.status_code == 200
            applied_data = applied_resp.json()
            assert applied_data["saved"] is True
            assert applied_data["applied"] is True
            assert applied_data["outcome"] == "applied"
            assert applied_data["job_id"] == issue_data["job_id"]

            save_resp = client.post(
                f"{base}/api/save_job",
                json={
                    "jobId": "9200000002",
                    "title": "Data Analyst",
                    "company": "Cred",
                    "url": "https://www.linkedin.com/jobs/view/9200000002/",
                    "easyApply": False,
                },
            )
            assert save_resp.status_code == 200
            assert save_resp.json()["saved"] is True
    finally:
        server.shutdown()
        server.server_close()

    csv_jobs = CsvStore(data / "jobs.csv").load()
    assert csv_jobs[issue_data["job_id"]].status == JobStatus.APPLIED.value
    assert save_resp.json()["job_id"] in csv_jobs
