"""Tests for tools/sync_server.py startup, reconciliation, and HTTP endpoints."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

from applying.forms import APPLIED, ApplicationLog
from core.models import Decision, Job, JobStatus, Verification
from storage.csv_store import CsvStore
from tools import sync_server


def test_sync_report_card_marks_updates_applied_card_without_backtracking(tmp_path: Path):
    job = Job(
        job_id="abc123def4567890",
        company="Acme",
        role="Analyst",
        status=JobStatus.APPLIED.value,
    )
    html = (
        "<!doctype html><html><head><style>body{}</style></head><body>"
        "<div class='marks-bar'>Unchecked: <b data-count='unchecked'>1</b> &middot; Applied: <b data-count='applied'>0</b></div>"
        f"<div class='card' data-id='{job.job_id}' data-mark='unchecked'>"
        f"<div class='mark' role='radiogroup'><label><input type='radio' name='m-{job.job_id}' value='unchecked' checked>Not checked yet</label>"
        f"<label><input type='radio' name='m-{job.job_id}' value='applied'>Applied</label></div>"
        "</div></body></html>"
    )
    report = tmp_path / "REPORT-latest.html"
    report.write_text(html, encoding="utf-8")

    sync_server._sync_report_card_marks(tmp_path, {job.job_id: job})
    updated = report.read_text(encoding="utf-8")
    assert f"data-id='{job.job_id}' data-mark='applied'" in updated
    assert f"name='m-{job.job_id}' value='applied' checked>" in updated
    assert f"name='m-{job.job_id}' value='unchecked'>" in updated
    assert "<b data-count='applied'>1</b>" in updated
    assert "<b data-count='unchecked'>0</b>" in updated


def test_reconcile_and_http_endpoints(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    resumes_dir = tmp_path / "resumes"
    data_dir.mkdir()
    drafts_dir.mkdir()
    resumes_dir.mkdir()

    default_pdf = resumes_dir / "Manthanraj_resume-latest.pdf"
    default_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    job_applied = Job(
        job_id="1111222233334444",
        company="Acme",
        role="Data Analyst",
        source="greenhouse",
        job_url="https://boards.greenhouse.io/acme/jobs/123",
        score=90,
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    job_open = Job(
        job_id="5555666677778888",
        company="Beta",
        role="Product Analyst",
        source="lever",
        job_url="https://jobs.lever.co/beta/999",
        score=85,
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({job_applied.job_id: job_applied, job_open.job_id: job_open})

    apps_file = data_dir / "applications.jsonl"
    ApplicationLog(apps_file).add(job_applied, result=APPLIED, reason="Confirmed")

    monkeypatch.setattr(sync_server, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "TAILORED_DIR", drafts_dir / "tailored-resumes")
    monkeypatch.setattr(sync_server, "TAILORED_RECORDS_DIR", drafts_dir / "tailored-resumes" / "records")
    monkeypatch.setattr(sync_server, "BACKUP_RESUMES_DIR", tmp_path / "backups")
    monkeypatch.setattr(sync_server, "RESUMES_DIR", resumes_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", apps_file)
    monkeypatch.setattr(sync_server, "ANSWERS_FILE", data_dir / "apply_answers.json")
    monkeypatch.setattr(sync_server, "DEFAULT_RESUME", default_pdf)
    monkeypatch.setattr(sync_server, "_CATALOG_CACHE", {"ts": 0.0, "items": []})
    sync_server._WARMUP_DONE.clear()
    sync_server._WARMUP_ERROR = None

    server = sync_server._SyncHTTPServer(("127.0.0.1", 0), sync_server.SyncHandler)
    port = server.server_address[1]
    t_srv = threading.Thread(target=server.serve_forever, daemon=True)
    t_srv.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2) as resp:
            status_early = json.loads(resp.read().decode("utf-8"))
        assert status_early["status"] == "online"
        assert status_early["ready"] is False

        sync_server._startup_warmup()
        assert sync_server._WARMUP_DONE.is_set()
        assert sync_server._WARMUP_ERROR is None

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2) as resp:
            status_ready = json.loads(resp.read().decode("utf-8"))
        assert status_ready["ready"] is True
        assert status_ready["total_jobs"] == 2
        assert status_ready["queued_feed"] == 1

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/feed?limit=10&direct_only=1", timeout=2) as resp:
            feed = json.loads(resp.read().decode("utf-8"))
        assert [j["job_id"] for j in feed["jobs"]] == [job_open.job_id]
    finally:
        server.shutdown()
        server.server_close()


def test_reconcile_propagates_applied_to_dup_of_and_excludes_dups_from_feed(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    data_dir.mkdir()
    drafts_dir.mkdir()

    canonical = Job(
        job_id="aaaa111122223333",
        company="Connectionphase",
        role="Business Analyst Interns",
        source="smartrecruiters",
        job_url="https://jobs.smartrecruiters.com/Connectionphase/110381336",
        score=80,
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.APPLIED.value,
    )
    dup_job = Job(
        job_id="bbbb111122223333",
        company="Connectionphase",
        role="Business Analyst Interns",
        source="smartrecruiters",
        job_url="https://jobs.smartrecruiters.com/Connectionphase/109366787",
        dup_of=canonical.job_id,
        score=54,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({canonical.job_id: canonical, dup_job.job_id: dup_job})

    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", data_dir / "applications.jsonl")

    sync_server._reconcile_applied_state_locked()
    reloaded = CsvStore(jobs_csv).load()
    assert reloaded[dup_job.job_id].status == JobStatus.APPLIED.value
    assert sync_server._active_feed_jobs(limit=10, direct_only=True, all_jobs=reloaded, latest={}) == []


def test_smartrecruiters_distinct_job_ids_not_conflated(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    data_dir.mkdir()
    drafts_dir.mkdir()

    j_applied = Job(
        job_id="1111000011110001",
        company="NielsenIQ",
        role="Research Analyst",
        source="smartrecruiters",
        job_url="https://jobs.smartrecruiters.com/NielsenIQ/744000161729969",
        score=80,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
        status=JobStatus.APPLIED.value,
    )
    j_senior = Job(
        job_id="1111000011110002",
        company="NielsenIQ",
        role="Senior Research Analyst",
        source="smartrecruiters",
        job_url="https://jobs.smartrecruiters.com/NielsenIQ/744000161730769",
        score=20,
        decision=Decision.SKIP.value,
        status=JobStatus.SCORED.value,
    )
    j_other_req = Job(
        job_id="1111000011110003",
        company="NielsenIQ",
        role="Research Analyst",
        source="smartrecruiters",
        job_url="https://jobs.smartrecruiters.com/NielsenIQ/744000161731359",
        score=50,
        decision=Decision.APPLY_LATER.value,
        status=JobStatus.DRAFTED.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({j_applied.job_id: j_applied, j_senior.job_id: j_senior, j_other_req.job_id: j_other_req})

    apps_file = data_dir / "applications.jsonl"
    ApplicationLog(apps_file).add(j_applied, result=APPLIED, reason="Confirmed")

    from updater import sync_jobs as lj_sync
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", apps_file)
    monkeypatch.setattr(lj_sync, "STORE_FILE", data_dir / "linkedin_recommended.json")
    monkeypatch.setattr(lj_sync, "EASY_APPLY_ISSUES_FILE", data_dir / "linkedin_easy_apply_issues.json")

    sync_server._reconcile_applied_state_locked()
    reloaded = CsvStore(jobs_csv).load()
    assert reloaded[j_applied.job_id].status == JobStatus.APPLIED.value
    assert reloaded[j_senior.job_id].status == JobStatus.SCORED.value
    assert reloaded[j_other_req.job_id].status == JobStatus.DRAFTED.value

    # A generic SmartRecruiters oneclick-ui confirmation URL (without numeric job ID) still matches exact role.
    matched = sync_server._find_matching_job_ids(
        reloaded,
        url="https://jobs.smartrecruiters.com/oneclick-ui/company/NielsenIQ/publication/abc/confirmation",
        company="Hiring Team",
        role="Research Analyst",
    )
    assert j_applied.job_id in matched
    assert j_senior.job_id not in matched


def test_unavailable_jobs_marked_closed_and_removed_from_reports(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    data_dir.mkdir()
    drafts_dir.mkdir()

    j_deleted = Job(
        job_id="dddd111122223333",
        company="Signzy",
        role="Associate Business Analyst",
        source="keka",
        job_url="https://signzy.keka.com/careers/jobdetails/123",
        score=80,
        decision=Decision.APPLY.value,
        verification=Verification.UNCERTAIN.value,
        status=JobStatus.DRAFTED.value,
    )
    j_closed_ref = Job(
        job_id="eeee111122223333",
        company="Algoworks",
        role="AI Program Analyst",
        source="keka",
        job_url="https://algoworks.keka.com/careers/jobdetails/456",
        score=75,
        decision=Decision.APPLY.value,
        verification=Verification.CLOSED.value,
        status=JobStatus.REFERRAL.value,
    )
    j_open = Job(
        job_id="ffff111122223333",
        company="Acme",
        role="Data Analyst",
        source="greenhouse",
        job_url="https://boards.greenhouse.io/acme/jobs/789",
        score=90,
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({j_deleted.job_id: j_deleted, j_closed_ref.job_id: j_closed_ref, j_open.job_id: j_open})

    apps_file = data_dir / "applications.jsonl"
    ApplicationLog(apps_file).add(
        j_deleted,
        result="couldnt",
        reason="The job posting is not available anymore or has been deleted/hidden.",
    )

    html = (
        "<!doctype html><html><head><style>body{}</style></head><body>"
        "<div class='marks-bar'>Unchecked: <b data-count='unchecked'>2</b> &middot; Referral: <b data-count='referral'>1</b></div>"
        f"<div class='card' data-id='{j_open.job_id}' data-mark='unchecked'><h3>1. Acme</h3><div class='mark'></div></div>\n"
        f"<div class='card' data-id='{j_closed_ref.job_id}' data-mark='referral'><h3>2. Algoworks</h3><div class='mark'></div></div>\n"
        f"<table><tr data-id='{j_deleted.job_id}' data-mark='unchecked'><td>Signzy</td></tr></table>\n"
        "</body></html>"
    )
    (drafts_dir / "REPORT-latest.html").write_text(html, encoding="utf-8")
    (drafts_dir / "REPORT-latest.md").write_text(
        f"| {j_deleted.job_id[:8]} | Not checked yet | 80 | Signzy |\n"
        f"| {j_open.job_id[:8]} | Not checked yet | 90 | Acme |\n",
        encoding="utf-8",
    )

    from updater import sync_jobs as lj_sync
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", apps_file)
    monkeypatch.setattr(lj_sync, "STORE_FILE", data_dir / "linkedin_recommended.json")
    monkeypatch.setattr(lj_sync, "EASY_APPLY_ISSUES_FILE", data_dir / "linkedin_easy_apply_issues.json")

    sync_server._reconcile_applied_state_locked()
    reloaded = CsvStore(jobs_csv).load()
    assert reloaded[j_deleted.job_id].verification == Verification.CLOSED.value
    assert sync_server._active_feed_jobs(limit=10, direct_only=False, all_jobs=reloaded, latest={}) == [j_open]

    updated_html = (drafts_dir / "REPORT-latest.html").read_text(encoding="utf-8")
    assert j_deleted.job_id not in updated_html
    assert j_open.job_id in updated_html
    assert j_closed_ref.job_id in updated_html
    assert "<b data-count='unchecked'>1</b>" in updated_html
    assert "<b data-count='referral'>1</b>" in updated_html

    updated_md = (drafts_dir / "REPORT-latest.md").read_text(encoding="utf-8")
    assert j_deleted.job_id[:8] not in updated_md
    assert j_open.job_id[:8] in updated_md


def test_linkedin_junk_location_sanitized_on_sync_and_reconcile(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    data_dir.mkdir()
    drafts_dir.mkdir()
    jobs_csv = data_dir / "jobs.csv"
    junk = Job(
        job_id="1234abcd1234abcd",
        company="ZoomRx",
        role="Senior Associate",
        source="linkedin",
        job_url="https://www.linkedin.com/jobs/view/4492555218/",
        location="·",
        verification=Verification.OPEN.value,
        decision=Decision.APPLY.value,
        score=79,
    )
    CsvStore(jobs_csv).save({junk.job_id: junk})
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", data_dir / "applications.jsonl")

    sync_server._reconcile_applied_state_locked()
    reloaded = CsvStore(jobs_csv).load()
    assert reloaded[junk.job_id].location == "India"
    assert sync_server._sanitize_linkedin_location("Newgen Software", "Newgen Software") == "India"
    assert sync_server._sanitize_linkedin_location("Bengaluru, India", "Acme") == "Bengaluru, India"


def test_direct_feed_includes_custom_greenhouse_bamboohr_jazzhr_teamtailor_and_preserves_query_ids():
    stripe = Job(
        job_id="s1",
        company="Stripe",
        role="Finance and Strategy Data Analyst",
        source="greenhouse",
        job_url="https://stripe.com/jobs/search?gh_jid=8364868",
        score=55,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
    )
    stripe_other = Job(
        job_id="s2",
        company="Stripe",
        role="Processing Cost Analyst",
        source="greenhouse",
        job_url="https://stripe.com/jobs/search?gh_jid=8324207",
        score=40,
        decision=Decision.WATCH.value,
        status=JobStatus.APPLIED.value,
    )
    bamboohr = Job(
        job_id="b1",
        company="Envitia",
        role="Data Analyst",
        source="github_sheets",
        job_url="https://envitia.bamboohr.com/careers/187/",
        score=86,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
    )
    jazzhr = Job(
        job_id="j1",
        company="Marketbridge",
        role="Analyst, Marketing Analytics",
        source="github_sheets",
        job_url="https://marketbridge.applytojob.com/apply/oMZc1ebSpD/Analyst-Marketing-Analytics",
        score=84,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
    )
    teamtailor = Job(
        job_id="t1",
        company="Zeronorth",
        role="Vessel Optimisation Analyst",
        source="other_systems",
        original_source="Zeronorth job system (Teamtailor)",
        verify_evidence="listed today by the employer's own Teamtailor",
        job_url="https://careers.zeronorth.com/jobs/5396649-vessel-optimisation-analyst",
        score=53,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
    )
    workday = Job(
        job_id="w1",
        company="Mastercard",
        role="Associate Analyst",
        source="workday",
        job_url="https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Gurgaon/Associate_R-1",
        score=86,
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
    )

    # Distinct ?gh_jid= postings must not collide under _clean_url.
    assert sync_server._clean_url(stripe.job_url) != sync_server._clean_url(stripe_other.job_url)
    assert sync_server._clean_url("https://job-boards.greenhouse.io/celonis/jobs/8203121003?gh_jid=8203121003") == "job-boards.greenhouse.io/celonis/jobs/8203121003"

    all_jobs = {j.job_id: j for j in (stripe, stripe_other, bamboohr, jazzhr, teamtailor, workday)}
    direct = sync_server._active_feed_jobs(limit=None, direct_only=True, all_jobs=all_jobs, latest={})
    assert {j.job_id for j in direct} == {"s1", "b1", "j1", "t1"}


def test_http_410_llm_error_does_not_close_live_ats_jobs_and_recovers_false_closures(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    data_dir.mkdir()
    drafts_dir.mkdir()

    affirm = Job(
        job_id="aff1111122223333",
        company="Affirm",
        role="Analyst",
        source="github_sheets",
        job_url="https://job-boards.greenhouse.io/affirm/jobs/8039471003",
        score=64,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.CLOSED.value,
        verified_at="2026-11-29 19:23 IST",
        verify_evidence="greenhouse job API lists this posting as live",
        notes="Closed/Expired during browser run: HTTP 410 | reappeared after closing",
        status=JobStatus.DRAFTED.value,
    )
    neurohire = Job(
        job_id="neu1111122223333",
        company="neurohire.ai",
        role="Business Data Analyst",
        source="github_sheets",
        job_url="https://apply.workable.com/neurohire-dot-a-i/j/516C3CF516/apply",
        score=92,
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
        verified_at="2026-11-29 19:23 IST",
        verify_evidence="Workable posting API lists this posting as live",
        status=JobStatus.DRAFTED.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({affirm.job_id: affirm, neurohire.job_id: neurohire})

    apps_file = data_dir / "applications.jsonl"
    apps_file.write_text(
        json.dumps({"at": "2026-11-28 19:36 IST", "job_id": affirm.job_id, "company": "Affirm", "role": "Analyst", "site": "greenhouse", "url": affirm.job_url, "result": "couldnt", "reason": "HTTP 410"}) + "\n"
        + json.dumps({"at": "2026-11-28 19:36 IST", "job_id": neurohire.job_id, "company": "neurohire.ai", "role": "Business Data Analyst", "site": "other", "url": neurohire.job_url, "result": "couldnt", "reason": "Model or endpoint unavailable (410): retired"}) + "\n",
        encoding="utf-8",
    )

    from updater import sync_jobs as lj_sync
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", apps_file)
    monkeypatch.setattr(lj_sync, "STORE_FILE", data_dir / "linkedin_recommended.json")
    monkeypatch.setattr(lj_sync, "EASY_APPLY_ISSUES_FILE", data_dir / "linkedin_easy_apply_issues.json")

    sync_server._reconcile_applied_state_locked()
    reloaded = CsvStore(jobs_csv).load()
    assert reloaded[affirm.job_id].verification == Verification.OPEN.value
    assert "HTTP 410" not in reloaded[affirm.job_id].notes
    assert reloaded[neurohire.job_id].verification == Verification.OPEN.value
    assert {j.job_id for j in sync_server._active_feed_jobs(limit=10, direct_only=True, all_jobs=reloaded, latest={})} == {affirm.job_id, neurohire.job_id}

    # Recording a fresh NIM/LLM 410 outcome must also never close a job.
    sync_server._record_feed_outcome({
        "job_id": neurohire.job_id,
        "company": "neurohire.ai",
        "role": "Business Data Analyst",
        "url": neurohire.job_url,
        "result": "couldnt",
        "reason": "HTTP 410",
    })
    reloaded2 = CsvStore(jobs_csv).load()
    assert reloaded2[neurohire.job_id].verification == Verification.OPEN.value
    assert sync_server._is_closed_reason("The job posting is closed or unavailable (404 error).")
    assert not sync_server._is_closed_reason("HTTP 410")


def test_resolve_resume_builds_or_matches_tailored_pdf_for_job_alert_and_embed_url(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    tailored_dir = drafts_dir / "tailored-resumes"
    records_dir = tailored_dir / "records"
    resumes_dir = tmp_path / "resumes"
    resume_cfg_dir = tmp_path / "resume"
    for d in (data_dir, drafts_dir, tailored_dir, records_dir, resumes_dir, resume_cfg_dir):
        d.mkdir(parents=True, exist_ok=True)

    base_pdf = resumes_dir / "Manthanraj_analyst_resume__Copy__latest_7.pdf"
    base_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    master_pdf = tmp_path / "master.pdf"
    master_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    (resume_cfg_dir / "facts.json").write_text("{}", encoding="utf-8")

    tower = Job(
        job_id="1cf6f4a3ee64fd4f",
        company="Tower Research Capital",
        role="Quantitative Analyst",
        source="greenhouse",
        job_url="https://www.tower-research.com/open-positions/?gh_jid=8441554",
        description="Python SQL Data Analysis",
        resume_file=base_pdf.name,
        tailored_resume="",
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
    )
    elastic = Job(
        job_id="4ffe8d165b557177",
        company="Elastic",
        role="Associate, Marketing Technology",
        source="greenhouse",
        job_url="https://jobs.elastic.co/jobs?gh_jid=8337068",
        description="Marketing analytics SQL",
        resume_file=base_pdf.name,
        tailored_resume="",
        decision=Decision.APPLY_LATER.value,
        verification=Verification.OPEN.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({tower.job_id: tower, elastic.job_id: elastic})

    # Pre-existing tailored PDF for Elastic in records/, even though elastic.tailored_resume is blank
    elastic_pdf = tailored_dir / "Manthanraj_Patil_Elastic_Associate-Marketing-Technology_Resume.pdf"
    elastic_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    (records_dir / "elastic.json").write_text(
        json.dumps({
            "job_id": elastic.job_id,
            "company": "Elastic",
            "role": "Associate, Marketing Technology",
            "job_url": elastic.job_url,
            "output": str(elastic_pdf),
        }),
        encoding="utf-8",
    )

    built_tower_pdf = tailored_dir / "Manthanraj_Patil_Tower-Research-Capital_Quantitative-Analyst_Resume.pdf"

    monkeypatch.setattr(sync_server, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "TAILORED_DIR", tailored_dir)
    monkeypatch.setattr(sync_server, "TAILORED_RECORDS_DIR", records_dir)
    monkeypatch.setattr(sync_server, "BACKUP_RESUMES_DIR", tmp_path / "backups")
    monkeypatch.setattr(sync_server, "RESUMES_DIR", resumes_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "DEFAULT_RESUME", base_pdf)
    monkeypatch.setattr(sync_server, "MASTER_RESUME_PATH", master_pdf)
    monkeypatch.setattr(sync_server, "_CATALOG_CACHE", {"ts": 0.0, "items": []})
    monkeypatch.setattr(sync_server, "_TAILOR_CACHE", {"bank": None, "lib": None})
    monkeypatch.setattr(sync_server, "_ResumeImported", True)
    monkeypatch.setattr(sync_server, "FactBank", type("FB", (), {"load": staticmethod(lambda _p: object())}))
    monkeypatch.setattr(sync_server, "_pick_resume", lambda _j, _b, _r: type("Rec", (), {"variant": "v7", "file": base_pdf.name})())
    monkeypatch.setattr(sync_server, "_tailor_resume", lambda _j, _b, _r, library=None, llm=None: object())

    def _fake_write(_j, _doc, out_dir, rec=None, bank=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        built_tower_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
        return built_tower_pdf

    monkeypatch.setattr(sync_server, "_write_resume", _fake_write)

    # 1. Exact job_id with empty tailored_resume generates the tailored PDF instead of returning base_pdf!
    p1, _reason1, meta1 = sync_server._resolve_resume_details(job_id=tower.job_id)
    assert p1 == built_tower_pdf.resolve()
    assert meta1["kind"] == "tailored"
    assert CsvStore(jobs_csv).load()[tower.job_id].tailored_resume == str(built_tower_pdf.resolve())

    # 2. Embedded Greenhouse iframe URL (without job_id) still resolves to Elastic's tailored PDF via gh_jid/token!
    p2, _reason2, meta2 = sync_server._resolve_resume_details(
        url="https://job-boards.greenhouse.io/embed/job_app?for=elastic&token=8337068",
        company="Hiring Team",
        role="Analyst / Growth Role",
    )
    assert p2 == elastic_pdf.resolve()
    assert meta2["kind"] == "tailored"

    # 3. Unknown company must NOT cross-match Elastic's tailored PDF by generic role words
    p3, _reason3, meta3 = sync_server._resolve_resume_details(
        company="Unrelated Corp",
        role="Associate Marketing Analyst",
        skills="SQL",
    )
    assert p3 != elastic_pdf.resolve()
    assert meta3["kind"] == "master"


def test_resolve_resume_matches_workday_linkedin_and_blocks_generic_company_cross_match(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    drafts_dir = tmp_path / "drafts"
    tailored_dir = drafts_dir / "tailored-resumes"
    records_dir = tailored_dir / "records"
    resumes_dir = tmp_path / "resumes"
    for d in (data_dir, drafts_dir, tailored_dir, records_dir, resumes_dir):
        d.mkdir(parents=True, exist_ok=True)

    master_pdf = tmp_path / "master.pdf"
    master_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    default_pdf = resumes_dir / "Manthanraj_resume-latest.pdf"
    default_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    razorpay_pdf = tailored_dir / "Razorpay-Software-Private-Limi_Data-Analyst_Resume.pdf"
    razorpay_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    citi_pdf = tailored_dir / "Citi_Business-Analytics-Analyst_Resume.pdf"
    citi_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    li_pdf = tailored_dir / "Acme_Data-Analyst_Resume.pdf"
    li_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    razorpay_job = Job(
        job_id="rzp1111122223333",
        company="Razorpay Software Private Limited",
        role="Data Analyst",
        source="lever",
        job_url="https://jobs.lever.co/razorpay/123",
        tailored_resume=str(razorpay_pdf),
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
    )
    citi_job = Job(
        job_id="cit1111122223333",
        company="Citi",
        role="Business Analytics Analyst",
        source="workday",
        job_url="https://citi.wd5.myworkdayjobs.com/2/job/Bangalore/Business-Analytics-Analyst_26981632",
        tailored_resume=str(citi_pdf),
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
    )
    li_job = Job(
        job_id="lin1111122223333",
        company="Acme",
        role="Data Analyst",
        source="linkedin",
        job_url="https://www.linkedin.com/jobs/view/4493874325/",
        tailored_resume=str(li_pdf),
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
    )
    newgen_job = Job(
        job_id="nwg1111122223333",
        company="Newgen Software",
        role="Business Analyst",
        source="linkedin",
        job_url="https://www.linkedin.com/jobs/view/9999999999/",
        tailored_resume="",
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
    )
    jobs_csv = data_dir / "jobs.csv"
    CsvStore(jobs_csv).save({j.job_id: j for j in (razorpay_job, citi_job, li_job, newgen_job)})

    monkeypatch.setattr(sync_server, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(sync_server, "DATA_DIR", data_dir)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_dir)
    monkeypatch.setattr(sync_server, "TAILORED_DIR", tailored_dir)
    monkeypatch.setattr(sync_server, "TAILORED_RECORDS_DIR", records_dir)
    monkeypatch.setattr(sync_server, "BACKUP_RESUMES_DIR", tmp_path / "backups")
    monkeypatch.setattr(sync_server, "RESUMES_DIR", resumes_dir)
    monkeypatch.setattr(sync_server, "JOBS_CSV", jobs_csv)
    monkeypatch.setattr(sync_server, "JOBS_DB", data_dir / "jobs.db")
    monkeypatch.setattr(sync_server, "DEFAULT_RESUME", default_pdf)
    monkeypatch.setattr(sync_server, "MASTER_RESUME_PATH", master_pdf)
    monkeypatch.setattr(sync_server, "_CATALOG_CACHE", {"ts": 0.0, "items": []})
    sync_server._invalidate_jobs_cache()

    # 1. Workday locale + /apply/autofillWithResume URL resolves to Citi's tailored PDF even with empty company/role
    p_wd, _, meta_wd = sync_server._resolve_resume_details(
        url="https://citi.wd5.myworkdayjobs.com/en-US/2/job/Bangalore/Business-Analytics-Analyst_26981632/apply/autofillWithResume",
    )
    assert p_wd == citi_pdf.resolve()
    assert meta_wd["kind"] == "tailored"

    # 2. LinkedIn search currentJobId URL resolves to linkedin/jobs/view tailored PDF
    p_li, _, meta_li = sync_server._resolve_resume_details(
        url="https://www.linkedin.com/jobs/search/?currentJobId=4493874325",
    )
    assert p_li == li_pdf.resolve()
    assert meta_li["kind"] == "tailored"

    # 3. "Newgen Software" without tailored PDF must NEVER cross-match "Razorpay Software Private Limited"
    p_nwg, _, meta_nwg = sync_server._resolve_resume_details(
        url=newgen_job.job_url,
        company="Newgen Software",
        role="Business Analyst",
        skills="SQL Data Analysis",
    )
    assert p_nwg != razorpay_pdf.resolve()
    assert meta_nwg["kind"] == "master"

    # 4. Generic "Hiring Team" with unrelated URL must NEVER pick a random company's tailored PDF
    p_gen, _, meta_gen = sync_server._resolve_resume_details(
        url="https://unknown-ats.example.com/apply",
        company="Hiring Team",
        role="Analyst / Growth Role",
        skills="Data Analyst SQL",
    )
    assert p_gen == master_pdf.resolve()
    assert meta_gen["kind"] == "master"


def test_sync_handler_do_post_handles_empty_and_malformed_content_length(tmp_path: Path, monkeypatch):
    import http.client

    monkeypatch.setattr(sync_server, "JOBS_CSV", tmp_path / "jobs.csv")
    monkeypatch.setattr(sync_server, "JOBS_DB", tmp_path / "jobs.db")
    server = sync_server._SyncHTTPServer(("127.0.0.1", 0), sync_server.SyncHandler)
    port = server.server_address[1]
    t_srv = threading.Thread(target=server.serve_forever, daemon=True)
    t_srv.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn.putrequest("POST", "/api/linkedin/check", skip_host=False, skip_accept_encoding=False)
        conn.putheader("Content-Length", "")
        conn.endheaders()
        resp_empty = conn.getresponse()
        body_empty = json.loads(resp_empty.read().decode("utf-8"))
        assert resp_empty.status == 400
        assert "Invalid JSON" in body_empty["error"]
        conn.close()

        conn2 = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
        conn2.putrequest("POST", "/api/linkedin/check")
        conn2.putheader("Content-Length", "not-an-int")
        conn2.endheaders()
        resp_bad = conn2.getresponse()
        body_bad = json.loads(resp_bad.read().decode("utf-8"))
        assert resp_bad.status == 400
        assert "Content-Length" in body_bad["error"]
        conn2.close()
    finally:
        server.shutdown()
        server.server_close()


def test_schedule_sqlite_rebuild_snapshots_paths_and_sync_to_workspace_schedules(tmp_path: Path, monkeypatch):
    data_a = tmp_path / "a"
    data_b = tmp_path / "b"
    drafts_a = tmp_path / "drafts_a"
    data_a.mkdir()
    data_b.mkdir()
    drafts_a.mkdir()

    csv_a = data_a / "jobs.csv"
    db_a = data_a / "jobs.db"
    csv_b = data_b / "jobs.csv"
    db_b = data_b / "jobs.db"
    apps_a = data_a / "applications.jsonl"

    job = Job(
        job_id="snap111122223333",
        company="Snapshot Corp",
        role="Data Analyst",
        source="linkedin",
        job_url="https://www.linkedin.com/jobs/view/9300000001/",
        decision=Decision.APPLY.value,
        verification=Verification.OPEN.value,
        status=JobStatus.SCORED.value,
    )
    CsvStore(csv_a).save({job.job_id: job})

    # Point globals at A when scheduling, then immediately repoint globals at B before the timer fires.
    monkeypatch.setattr(sync_server, "DATA_DIR", data_a)
    monkeypatch.setattr(sync_server, "DRAFTS_DIR", drafts_a)
    monkeypatch.setattr(sync_server, "JOBS_CSV", csv_a)
    monkeypatch.setattr(sync_server, "JOBS_DB", db_a)
    monkeypatch.setattr(sync_server, "APPLICATIONS_FILE", apps_a)

    sync_server._schedule_sqlite_rebuild(delay_s=0.05)
    monkeypatch.setattr(sync_server, "JOBS_CSV", csv_b)
    monkeypatch.setattr(sync_server, "JOBS_DB", db_b)

    with sync_server._DB_REBUILD_LOCK:
        timer = sync_server._DB_REBUILD_TIMER
    assert timer is not None
    timer.join(timeout=2.0)

    assert db_a.exists()
    assert not db_b.exists()

    # Now verify _sync_to_workspace uses _schedule_sqlite_rebuild rather than rebuilding synchronously.
    monkeypatch.setattr(sync_server, "JOBS_CSV", csv_a)
    monkeypatch.setattr(sync_server, "JOBS_DB", db_a)
    scheduled_calls: list[tuple[Path, Path]] = []
    monkeypatch.setattr(
        sync_server,
        "_schedule_sqlite_rebuild",
        lambda delay_s=1.5, csv_path=None, db_path=None: scheduled_calls.append(
            (Path(csv_path) if csv_path else sync_server.JOBS_CSV, Path(db_path) if db_path else sync_server.JOBS_DB)
        ),
    )

    res = sync_server._sync_to_workspace({
        "jobId": "9300000002",
        "title": "Business Analyst",
        "company": "Workspace Sync Co",
        "location": "Bengaluru, India",
        "easyApply": True,
        "status": "APPLIED",
    })
    assert res["saved"] is True
    assert res["applied"] is True
    assert len(scheduled_calls) == 1
    assert scheduled_calls[0] == (csv_a, db_a)
    reloaded = CsvStore(csv_a).load()
    assert reloaded[res["job_id"]].status == JobStatus.APPLIED.value
