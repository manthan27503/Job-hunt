"""Tests for the personal Gemini Google Sheet collector, zero-scrape verification,
guaranteed tailored resume generation, repeat-run sync, and Sheet Leads tab."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from collectors.sheets import (
    GeminiSheetCollector,
    format_gemini_note,
    google_sheet_csv,
    google_sheet_gviz_csv,
    parse_gemini_details,
    parse_gemini_note,
)
from config import Profile, Settings
from core.engine import Engine
from core.marks import apply_tick
from core.models import Decision, Job, JobStatus, RunResult
from core.report import (
    is_main,
    is_sheet_lead,
    is_uncertain_candidate,
    refresh_applied,
    render_html,
    render_markdown,
)
from enrichment.verify import verify_all, verify_one
from resume.latex import FORMAT_TAG
from storage.csv_store import CsvStore, merge_seen


def _make_valid_pdf(path: Path, job_id: str = "x") -> Path:
    from pypdf import PdfWriter

    path.parent.mkdir(parents=True, exist_ok=True)
    w = PdfWriter()
    w.add_blank_page(width=612, height=792)
    w.add_metadata({"/Subject": f"jobhunt:{job_id} {FORMAT_TAG}"})
    with path.open("wb") as fh:
        w.write(fh)
    return path


SHEET_URL = "https://docs.google.com/spreadsheets/d/1Z4i_8UwGwB5n2Xqv3U4L99ZB75A5Mt1vf4sGNq7jLZU/edit?usp=drivesdk"


def _settings(tmp_path: Path) -> Settings:
    s = Settings(
        profile=Profile(
            name="Manthanraj Patil",
            email="patilmanthanraje@gmail.com",
            target_roles=["Business Analyst", "Data Analyst"],
            target_locations=["Pune", "Bengaluru", "Remote"],
            core_skills=["SQL", "Excel", "Power BI", "Python"],
            bonus_skills=["Tableau", "A/B Testing"],
        ),
        enabled_collectors=["gemini_sheet"],
        gemini_sheet_url=SHEET_URL,
        blocked_companies=["Predis.ai"],
        resume_dir=tmp_path / "resumes",
        resume_facts=Path(__file__).resolve().parent.parent / "resume" / "facts.json",
        draft_dir=tmp_path / "drafts",
        data_dir=tmp_path / "data",
        log_dir=tmp_path / "logs",
        llm_enabled=False,
        tailor_resumes=True,
        max_tailored_per_run=0,
    )
    s.ensure_dirs()
    return s


def test_parse_details_and_note_roundtrip():
    raw = (
        "Score: 84 (Tier 1) | Exp: 0-1 yrs | Mode: Hybrid | Pay: Not disclosed | "
        "Tools: SQL, Power BI, Excel, KPIs | Gaps: Snowflake | Cut: v4 | Src: Workday | Flag: Verified open"
    )
    parsed = parse_gemini_details(raw)
    assert parsed["score"] == "84 (Tier 1)"
    assert parsed["exp"] == "0-1 yrs"
    assert parsed["mode"] == "Hybrid"
    assert parsed["pay"] == "Not disclosed"
    assert parsed["tools"] == "SQL, Power BI, Excel, KPIs"
    assert parsed["gaps"] == "Snowflake"
    assert parsed["cut"] == "v4"
    assert parsed["src"] == "Workday"
    assert parsed["flag"] == "Verified open"

    note = format_gemini_note(parsed)
    assert note.startswith("[gemini-sheet] ")
    back = parse_gemini_note(note + " | resume: 1 page verified")
    assert back["score"] == "84 (Tier 1)"
    assert back["cut"] == "v4"
    assert back["src"] == "Workday"


def test_google_sheet_url_helpers():
    gviz = google_sheet_gviz_csv(SHEET_URL)
    assert gviz == "https://docs.google.com/spreadsheets/d/1Z4i_8UwGwB5n2Xqv3U4L99ZB75A5Mt1vf4sGNq7jLZU/gviz/tq?tqx=out:csv"
    assert google_sheet_csv(gviz) == gviz


def test_collector_handles_header_only_and_gviz_fallback(tmp_path):
    s = _settings(tmp_path)
    col = GeminiSheetCollector(s)

    def handler(req: httpx.Request) -> httpx.Response:
        if "gviz" in str(req.url):
            return httpx.Response(200, text="Role,Company,Location,Link,Date Added,Status,Details\n")
        return httpx.Response(404, text="not found")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = col.run(client)
    assert res.ok
    assert res.jobs == []
    assert col.file_stats and "header only" in col.file_stats[0].note


def test_collector_parses_active_and_closed_applied_statuses(tmp_path):
    from datetime import datetime, timezone

    today = datetime.now(timezone.utc).date().isoformat()
    csv_body = (
        "Role,Company,Location,Link,Date Added,Status,Details\n"
        f"Business Analyst,Acme Corp,Pune,https://www.indeed.com/viewjob?jk=111,{today},Not checked yet,"
        "\"Score: 84 (Tier 1) | Exp: 0-1 yrs | Mode: Hybrid | Pay: Not disclosed | Tools: SQL, Power BI | Gaps: Snowflake | Cut: v4 | Src: Indeed | Flag: Verified open\"\n"
        f"Data Analyst,Beta Corp,Bengaluru,https://www.naukri.com/job-222,{today},Applied,"
        "\"Score: 78 | Exp: 0-1 yrs | Mode: Remote | Pay: 12 LPA | Tools: SQL, Python | Gaps: none | Cut: latest | Src: Naukri | Flag: Verified open\"\n"
        f"BI Analyst,Gamma Corp,Mumbai,https://example.com/jobs/333,{today},Closed,"
        "\"Score: 72 | Exp: 0-1 yrs | Mode: On-site | Pay: Not disclosed | Tools: Power BI | Gaps: none | Cut: v4 | Src: Careers | Flag: Expired\"\n"
    )

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=csv_body)

    col = GeminiSheetCollector(_settings(tmp_path))
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        res = col.run(client)
    assert res.ok
    assert len(res.jobs) == 1
    job = res.jobs[0]
    assert job.source == "gemini_sheet"
    assert job.company == "Acme Corp"
    assert job.pay == "not stated"  # "Pay: Not disclosed" must never be guessed
    assert len(col.row_states) == 2
    assert set(col.row_states.values()) == {"APPLIED", "CLOSED"}


def test_gemini_sheet_never_scrapes_non_ats_html():
    fetched_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        fetched_urls.append(str(req.url))
        if "boards-api.greenhouse.io" in str(req.url):
            return httpx.Response(200, json={"id": 999, "title": "Data Analyst", "content": "<p>SQL</p>"})
        raise AssertionError(f"Should not fetch non-ATS HTML URL: {req.url}")

    non_ats = Job(
        company="Indeed Co",
        role="Business Analyst",
        source="gemini_sheet",
        job_url="https://www.indeed.com/viewjob?jk=abc123",
        location="Pune",
    )
    custom_web = Job(
        company="Custom Co",
        role="Data Analyst",
        source="gemini_sheet",
        job_url="https://careers.customco.example/jobs/42",
        location="Bengaluru",
    )
    gh = Job(
        company="Okta",
        role="Data Analyst",
        source="gemini_sheet",
        job_url="https://job-boards.greenhouse.io/okta/jobs/999",
        location="Bengaluru",
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        st1, ev1, calls1 = verify_one(non_ats, client)
        st2, ev2, calls2 = verify_one(custom_web, client)
        assert st1 == "uncertain" and calls1 == 0 and "not scraped" in ev1
        assert st2 == "uncertain" and calls2 == 0 and "not scraped" in ev2
        assert fetched_urls == []

        stats = verify_all(
            {non_ats.job_id: non_ats, custom_web.job_id: custom_web, gh.job_id: gh},
            client,
            seen_today={},
            complete_sources=set(),
            candidates=[non_ats, custom_web, gh],
            max_age=45,
            budget=10,
        )
    assert stats.network_calls == 1
    assert gh.verification == "open"
    assert non_ats.verification == "uncertain"
    assert custom_web.verification == "uncertain"


def test_repeat_run_preserves_user_status_and_existing_pdf(tmp_path):
    pdf_path = _make_valid_pdf(tmp_path / "drafts" / "tailored-resumes" / "acme.pdf", "1")

    prior = Job(
        company="Acme",
        role="Business Analyst",
        source="gemini_sheet",
        job_url="https://www.indeed.com/viewjob?jk=1",
        status=JobStatus.APPLIED.value,
        reported_at="2026-12-02",
        tailored_resume=str(pdf_path),
        notes="[gemini-sheet] score=80",
    )
    incoming = Job(
        company="Acme",
        role="Business Analyst",
        source="gemini_sheet",
        job_url="https://www.indeed.com/viewjob?jk=1",
        status=JobStatus.NEW.value,
        notes="[gemini-sheet] score=84",
    )
    merge_seen(prior, incoming)
    assert prior.status == JobStatus.APPLIED.value
    assert prior.reported_at == "2026-12-02"
    assert prior.tailored_resume == str(pdf_path)
    assert "score=84" in prior.notes


def test_match_resumes_generates_for_all_sheet_leads_and_reuses_canonical_pdf(tmp_path, monkeypatch):
    s = _settings(tmp_path)
    eng = Engine(s)

    canon = Job(
        company="SharedCo",
        role="Data Analyst",
        source="greenhouse",
        job_url="https://job-boards.greenhouse.io/shared/jobs/1",
        location="Bengaluru",
        verification="open",
        decision=Decision.APPLY.value,
        eligibility="eligible",
        score=88,
        description="SQL Python Power BI dashboard analytics",
    )
    sheet_dup = Job(
        company="SharedCo",
        role="Data Analyst",
        source="gemini_sheet",
        job_url="https://www.indeed.com/viewjob?jk=shared",
        location="Bengaluru",
        verification="uncertain",
        decision=Decision.WATCH.value,
        eligibility="eligible",
        score=40,
        dup_of=canon.job_id,
        notes="[gemini-sheet] score=85; cut=latest",
    )
    sheet_only = Job(
        company="NicheCo",
        role="Strategy & Ops Analyst",
        source="gemini_sheet",
        job_url="https://www.naukri.com/job-niche",
        location="Pune",
        verification="uncertain",
        decision=Decision.WATCH.value,
        eligibility="eligible",
        score=38,
        notes="[gemini-sheet] score=76; tools=SQL, Excel; cut=v4",
    )

    built_ids: list[str] = []

    def fake_tailor(job, bank, rec, library=None, llm=None):
        class _Doc:
            jee_removed = False
        return _Doc()

    def fake_write(job, doc, tailored_dir, rec=None, bank=None):
        built_ids.append(job.job_id)
        return _make_valid_pdf(tailored_dir / f"{job.company}_{job.job_id[:6]}.pdf", job.job_id)

    monkeypatch.setattr("core.engine.tailor", fake_tailor)
    monkeypatch.setattr("core.engine.write_resume", fake_write)

    jobs = {canon.job_id: canon, sheet_dup.job_id: sheet_dup, sheet_only.job_id: sheet_only}
    rec_count, pdf_count = eng.match_resumes(jobs)
    assert pdf_count == 2
    assert set(built_ids) == {canon.job_id, sheet_only.job_id}
    assert sheet_dup.tailored_resume == canon.tailored_resume
    assert Path(sheet_only.tailored_resume).exists()


def test_report_renders_sheet_leads_tab_and_tick_syncs_twin(tmp_path):
    s = _settings(tmp_path)
    pdf = _make_valid_pdf(tmp_path / "drafts" / "tailored-resumes" / "acme.pdf", "1")

    canon = Job(
        company="Acme",
        role="Business Analyst",
        source="greenhouse",
        job_url="https://job-boards.greenhouse.io/acme/jobs/1",
        location="Pune",
        verification="open",
        decision=Decision.APPLY.value,
        eligibility="eligible",
        score=85,
    )
    sheet_job = Job(
        company="Acme",
        role="Business Analyst",
        source="gemini_sheet",
        job_url="https://www.indeed.com/viewjob?jk=1",
        location="Pune",
        verification="uncertain",
        decision=Decision.WATCH.value,
        eligibility="eligible",
        score=42,
        dup_of=canon.job_id,
        resume_variant="v4",
        resume_file="Manthanraj_analyst_resume__Copy__latest_4.pdf",
        resume_why="strong (78/100): matches SQL and BA",
        tailored_resume=str(pdf),
        notes="[gemini-sheet] score=84 (Tier 1); exp=0-1 yrs; mode=Hybrid; pay=Not disclosed; tools=SQL, Power BI; gaps=Snowflake; cut=v4; src=Indeed; flag=Verified open",
    )

    assert not is_main(sheet_job)
    assert not is_uncertain_candidate(sheet_job)
    assert is_sheet_lead(sheet_job)

    jobs = {canon.job_id: canon, sheet_job.job_id: sheet_job}
    html = render_html(jobs, RunResult(), [], ticks_key="k")
    md = render_markdown(jobs, RunResult(), [])

    assert "id='tab-jobs'" in html
    assert "id='tab-sheet-leads'" in html
    assert "id='tab-applied'" in html
    assert "Sheet Leads (1)" in html
    assert "84 (Tier 1)" in html
    assert "acme.pdf" in html
    assert "Also verified open in Jobs tab" not in html  # verified open -> "verified open in Jobs tab"
    assert "verified open in Jobs tab" in html
    assert "## Sheet Leads (Gemini Google Sheet)" in md

    # refresh_applied keeps the 3rd tab intact
    (s.draft_dir / "REPORT-latest.html").write_text(html, encoding="utf-8")
    refresh_applied(s.draft_dir, {"queued": 0, "applied": [], "needs_you": [], "couldnt": [], "not_finished": []})
    updated = (s.draft_dir / "REPORT-latest.html").read_text(encoding="utf-8")
    assert "id='tab-sheet-leads'" in updated

    # Ticking Applied on sheet_job also marks its canonical twin
    store = CsvStore(s.data_dir / "jobs.csv")
    store.save(jobs)
    code, ans = apply_tick(s, sheet_job.job_id, "applied")
    assert code == 200 and ans["ok"]
    reloaded = store.load()
    assert reloaded[sheet_job.job_id].status == JobStatus.APPLIED.value
    assert reloaded[canon.job_id].status == JobStatus.APPLIED.value
