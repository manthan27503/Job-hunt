"""GitHub job sheets: parsing, row rules, verification of sheet links, and
the rule that LinkedIn and Naukri pages are never fetched."""

import io
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from collectors.base import BlockedHostError, _guard, is_no_fetch, make_client
from collectors.sheets import (
    FileStat,
    GitHubSheetsCollector,
    google_sheet_csv,
    jobs_from_tables,
    map_columns,
    parse_file,
    parse_sheet_date,
    parse_source,
    pick_repo_files,
)
from core.engine import Engine
from core.models import Job
from enrichment.verify import ats_from_url, check_age, verify_one

TODAY = datetime(2026, 10, 23, 9, 0, tzinfo=timezone.utc)
LEVER = "https://jobs.lever.co/beta/11111111-2222-3333-4444-555555555555"


def _jobs(name, blob, **kw):
    tables, _ = parse_file(name, blob)
    stat = FileStat(origin=f"github.com/o/r/{name}")
    return jobs_from_tables(tables, stat.origin, stat, today=TODAY, **kw), stat


# --- formats -------------------------------------------------------------------

JOBRIGHT_MD = """# 2026 Business Analyst New Grad
| Company | Job Title | Location | Work Model | Date Posted |
| ----- | --------- |  --------- | ---- | ------- |
| **[Acme Analytics](http://www.acme.com)** | **[Business Analyst](https://jobright.ai/jobs/info/abc?utm=1)** | Bengaluru, Karnataka, India | On Site | Oct 22 |
| **[Beta](https://beta.com)** | **[Data Analyst](%s)** | Pune, India | Hybrid | Oct 21 |
""" % LEVER


def test_markdown_table_takes_job_link_not_company_link():
    jobs, stat = _jobs("README.md", JOBRIGHT_MD.encode())
    assert stat.rows == 2 and len(jobs) == 2
    acme, beta = jobs
    assert acme.company == "Acme Analytics" and acme.role == "Business Analyst"
    assert acme.job_url.startswith("https://jobright.ai/jobs/info/abc")
    assert acme.location == "Bengaluru, Karnataka, India"
    assert acme.posted_at.startswith("2026-10-2") and not acme.posted_verified
    assert acme.source == "github_sheets" and acme.original_source == "github.com/o/r/README.md"
    assert beta.job_url == LEVER and ats_from_url(beta.job_url) == "lever"


def test_markdown_arrow_repeats_the_company_above():
    md = JOBRIGHT_MD + "| ↳ | **[BI Analyst](https://jobright.ai/jobs/info/def)** | Pune, India | Hybrid | Oct 21 |\n"
    jobs, _ = _jobs("README.md", md.encode())
    assert [j.company for j in jobs] == ["Acme Analytics", "Beta", "Beta"]
    assert jobs[2].role == "BI Analyst"


def test_careers_page_job_is_open_only_while_listed_today():
    job = Job(company="Moody's", role="Analytics & Modeling Analyst", source="careers_pages",
              job_url="https://careers.moodys.com/jobs/123", location="Bengaluru, India")
    status, why, calls = verify_one(job, None, {job.job_id})
    assert status == "open" and "own careers page (Moody's, careers.moodys.com)" in why and calls == 0
    status, why, _ = verify_one(job, None, set())
    assert status == "uncertain" and "not on the company's careers page today" in why
    listing = Job(company="Acciojob", role="Data Analyst Jobs for Freshers", source="careers_pages",
                  job_url="https://acciojob.com/jobs/1")
    status, why, _ = verify_one(listing, None, {listing.job_id})
    assert status == "uncertain" and "page of many jobs" in why


def test_json_board_with_other_column_names():
    data = {"updated": "2026-10-22", "jobs": [
        {"title": "Product Analyst", "place": "Bengaluru, India", "url": "https://job-boards.greenhouse.io/x/jobs/123",
         "posted": "2026-10-20", "company": "X Co", "site": ""},
    ]}
    jobs, _ = _jobs("jobs.json", json.dumps(data).encode())
    assert len(jobs) == 1
    j = jobs[0]
    assert (j.company, j.role, j.location) == ("X Co", "Product Analyst", "Bengaluru, India")
    assert j.posted_at.startswith("2026-10-20")


def test_csv_with_bom_keeps_linkedin_link_as_a_link_only():
    csv_text = (
        "﻿detected_at,company,title,location,source,posted_date,experience,url\n"
        "2026-10-12T06:20:40+00:00,Acme,Business Analyst,Not specified,Company careers page,Not specified,0-2 years,"
        "https://in.linkedin.com/jobs/view/business-analyst-at-acme-4478390243?refId=x\n"
    )
    jobs, _ = _jobs("job_log.csv", csv_text.encode("utf-8"))
    assert len(jobs) == 1
    j = jobs[0]
    assert j.location == ""                      # "Not specified" is not a place
    assert "0-2 years" in j.description          # experience column reaches the eligibility parser
    assert j.posted_at.startswith("2026-10-12")  # detected date used when no posting date
    assert is_no_fetch(j.job_url)


def test_html_table_repeats_company_and_skips_locked_rows():
    html = """<table><tr><th>Company</th><th>Role</th><th>Location</th><th>Application</th></tr>
    <tr><td><strong>Gamma</strong></td><td>Data Analyst</td><td>Mumbai</td><td><a href="https://gamma.com/apply/1">Apply</a></td></tr>
    <tr><td>↳</td><td>BI Analyst</td><td>Pune</td><td><a href="https://gamma.com/apply/2">Apply</a></td></tr>
    <tr><td>Gamma</td><td>Strategy Analyst</td><td>Pune</td><td>🔒</td></tr></table>"""
    jobs, stat = _jobs("README.md", html.encode())
    assert [j.role for j in jobs] == ["Data Analyst", "BI Analyst"]
    assert all(j.company == "Gamma" for j in jobs)
    assert stat.skipped["marked closed in the sheet"] == 1


def test_xlsx_with_title_row_and_hyperlinked_cell():
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.append(["Openings shared by the community, October 2026"])
    ws.append(["Company Name", "Job Role", "City", "Apply Link", "Last Date"])
    ws.append(["Delta", "Associate Business Analyst", "Gurugram", "Apply here", "2026-11-30"])
    ws.cell(row=3, column=4).hyperlink = "https://delta.example/careers/123"
    buf = io.BytesIO()
    wb.save(buf)
    jobs, _ = _jobs("openings.xlsx", buf.getvalue())
    assert len(jobs) == 1
    assert jobs[0].job_url == "https://delta.example/careers/123"
    assert jobs[0].role == "Associate Business Analyst" and jobs[0].location == "Gurugram"


# --- row rules ------------------------------------------------------------------


def test_rows_that_must_not_become_jobs():
    csv_text = (
        "company,role,location,link,status,deadline,date posted\n"
        "A,Business Analyst,Pune,https://a.example/1,Closed,,2026-10-20\n"
        "B,Business Analyst,Pune,https://b.example/1,,2026-10-01,2026-10-20\n"
        "C,Business Analyst,Pune,https://c.example/1,,,2026-07-01\n"
        "D,Business Analyst,Pune,,,,2026-10-20\n"
        ",Business Analyst,Pune,https://e.example/1,,,2026-10-20\n"
        "F,Business Analyst,Pune,https://f.example/1,Open,2026-11-15,2026-10-20\n"
    )
    jobs, stat = _jobs("jobs.csv", csv_text.encode(), max_age=45)
    assert [j.company for j in jobs] == ["F"]
    assert stat.skipped == {
        "marked closed in the sheet": 1, "deadline passed": 1, "older than 45 days": 1,
        "no application link": 1, "no company": 1,
    }


def test_default_company_fills_a_single_employer_file():
    data = {"jobs": [{"name": "Data Analyst", "location": "unknown", "country": "India",
                      "url": "https://basf.jobs/1", "posted_at": "2026-10-10"}]}
    tables, _ = parse_file("basf.json", json.dumps(data).encode())
    stat = FileStat(origin="o")
    jobs = jobs_from_tables(tables, "o", stat, default_company="BASF", today=TODAY)
    assert len(jobs) == 1 and jobs[0].company == "BASF" and jobs[0].location == "India"


def test_dates_people_type_in_sheets():
    assert parse_sheet_date("Oct 22", TODAY).date().isoformat() == "2026-10-22"
    assert parse_sheet_date("21/10/2026", TODAY).date().isoformat() == "2026-10-21"
    assert parse_sheet_date("5th Nov 2026", TODAY).date().isoformat() == "2026-11-05"
    assert parse_sheet_date("3 days ago", TODAY).date().isoformat() == "2026-10-20"
    assert parse_sheet_date("Not specified", TODAY) is None
    assert parse_sheet_date("", TODAY) is None
    # No year, and this year would be in the future: last year.
    jan = datetime(2027, 1, 2, tzinfo=timezone.utc)
    assert parse_sheet_date("Dec 30", jan).year == 2026


def test_column_mapping_prefers_apply_link_over_company_url():
    cols = map_columns(["Company", "Company URL", "Title", "Apply URL"])
    assert cols["url"] == ["Apply URL"] and cols["role"] == ["Title"]


def test_sources_and_google_sheets():
    assert parse_source("o/r:data/jobs.json").kind == "file"
    assert parse_source("o/r").kind == "repo"
    s = parse_source("BASF=o/r:data/x.json")
    assert s.company == "BASF" and s.path == "data/x.json"
    assert parse_source("https://docs.google.com/spreadsheets/d/AbC123/edit#gid=77").kind == "url"
    assert parse_source("not a repo") is None
    assert google_sheet_csv("https://docs.google.com/spreadsheets/d/AbC123/edit?gid=77#gid=77") == \
        "https://docs.google.com/spreadsheets/d/AbC123/export?format=csv&gid=77"


def test_repo_file_picking_skips_code_and_config():
    tree = [
        {"type": "blob", "path": "README.md", "size": 5000},
        {"type": "blob", "path": "data/jobs.json", "size": 25000},
        {"type": "blob", "path": "package.json", "size": 400},
        {"type": "blob", "path": "tests/fixtures/jobs.json", "size": 3000},
        {"type": "blob", "path": "CONTRIBUTING.md", "size": 3000},
        {"type": "blob", "path": "notes.txt", "size": 3000},
    ]
    assert pick_repo_files(tree) == ["README.md", "data/jobs.json"]


def test_course_adverts_are_filtered_out():
    ad = Job(company="Great Learning", role="PL-300 Power BI Data Analyst Certification Training",
             source="github_sheets", job_url="https://x.example", location="India")
    assert Engine.prefilter(ad)
    real = Job(company="Acme", role="Associate Data Analyst", source="github_sheets",
               job_url="https://x.example/2", location="Pune, India")
    assert not Engine.prefilter(real)


# --- collector, end to end with no network ------------------------------------------


def _collector(settings, files: dict, commit_date: str, seen: list):
    settings.github_sheets = [f"o/r:{p}" for p in files]
    settings.github_discover = False
    col = GitHubSheetsCollector(settings)

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        url = str(req.url)
        if url.startswith("https://raw.githubusercontent.com/o/r/HEAD/"):
            return httpx.Response(200, content=files[url.rsplit("/HEAD/", 1)[1]])
        if url.startswith("https://api.github.com/repos/o/r/commits"):
            return httpx.Response(200, json=[{"commit": {"committer": {"date": commit_date}}}])
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler), event_hooks={"request": [_guard]})
    return col, client


def test_collector_reads_fresh_file_and_never_touches_linkedin(settings):
    today = datetime.now(timezone.utc).date().isoformat()
    data = {"jobs": [
        {"company": "Acme", "title": "Business Analyst", "location": "Pune", "apply_url": LEVER, "posted_at": today},
        {"company": "Beta", "title": "Data Analyst", "location": "Mumbai",
         "apply_url": "https://www.linkedin.com/jobs/view/4012345678/", "posted_at": today},
    ]}
    seen: list = []
    col, client = _collector(settings, {"jobs.json": json.dumps(data).encode()}, today + "T08:00:00Z", seen)
    res = col.run(client)
    assert res.ok and len(res.jobs) == 2
    assert not any("linkedin" in u for u in seen)
    assert col.file_stats[0].jobs == 2


def test_collector_skips_a_stale_file(settings):
    data = {"jobs": [{"company": "Acme", "title": "Business Analyst", "apply_url": LEVER}]}
    seen: list = []
    col, client = _collector(settings, {"jobs.json": json.dumps(data).encode()}, "2026-01-05T08:00:00Z", seen)
    res = col.run(client)
    assert res.jobs == []
    assert "not updated since" in col.file_stats[0].note


def test_collector_reports_a_broken_entry_without_failing_the_others(settings):
    today = datetime.now(timezone.utc).date().isoformat()
    good = {"jobs": [{"company": "Acme", "title": "Business Analyst", "apply_url": LEVER, "posted_at": today}]}
    seen: list = []
    col, client = _collector(settings, {"good.json": json.dumps(good).encode()}, today + "T08:00:00Z", seen)
    settings.github_sheets.append("o/r:missing.json")
    res = col.run(client)
    assert len(res.jobs) == 1
    assert any("missing.json" in w for w in res.warnings)


# --- verification of sheet links ----------------------------------------------------


def test_sheet_row_linking_to_lever_is_verified_with_the_employer():
    job = Job(company="Beta", role="Data Analyst", source="github_sheets", job_url=LEVER)
    calls = []

    def handler(req):
        calls.append(str(req.url))
        return httpx.Response(200, json={"id": "x"})

    status, evidence, n = verify_one(job, httpx.Client(transport=httpx.MockTransport(handler)))
    assert status == "open" and n == 1
    assert calls == ["https://api.lever.co/v0/postings/beta/11111111-2222-3333-4444-555555555555"]


def test_sheet_row_linking_to_ashby_checks_the_board():
    url = "https://jobs.ashbyhq.com/sarvam/1eb3008a-2014-4a6c-8a35-cfa7caf8a60f/application"
    job = Job(company="Sarvam", role="Product Analyst", source="github_sheets", job_url=url)
    board = {"jobs": [{"id": "1eb3008a-2014-4a6c-8a35-cfa7caf8a60f", "isListed": True}]}
    status, _, n = verify_one(job, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=board))))
    assert status == "open" and n == 1
    status, _, _ = verify_one(job, httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"jobs": []}))))
    assert status == "closed"


def test_sheet_row_linking_to_linkedin_is_uncertain_with_no_request():
    job = Job(company="Beta", role="Data Analyst", source="github_sheets",
              job_url="https://www.linkedin.com/jobs/view/4012345678/", original_source="github.com/o/r/x.csv")

    def handler(req):
        raise AssertionError(f"must not fetch {req.url}")

    status, evidence, n = verify_one(job, httpx.Client(transport=httpx.MockTransport(handler)))
    assert status == "uncertain" and n == 0
    assert "never opened" in evidence and "github.com/o/r/x.csv" in evidence


def test_age_expiry_spares_rows_that_link_to_an_employer_system():
    old = (datetime.now(timezone.utc) - timedelta(days=80)).isoformat()
    on_ats = Job(company="B", role="Data Analyst", source="github_sheets", job_url=LEVER, posted_at=old)
    elsewhere = Job(company="C", role="Data Analyst", source="github_sheets", job_url="https://jobright.ai/x", posted_at=old)
    assert check_age(on_ats, 45) is False
    assert check_age(elsewhere, 45) is True and elsewhere.verification == "expired"


# --- LinkedIn and Naukri are never fetched -------------------------------------------


@pytest.mark.parametrize("url,blocked", [
    ("https://www.linkedin.com/jobs/view/1/", True),
    ("https://in.linkedin.com/jobs/view/x-1", True),
    ("https://www.naukri.com/job-listings-x-123456789", True),
    ("https://naukri.com/", True),
    ("https://linkedin.com.evil.example/", False),
    ("https://notlinkedin.com/", False),
    ("https://jobs.lever.co/x", False),
])
def test_no_fetch_hosts(url, blocked):
    assert is_no_fetch(url) is blocked


def test_every_client_refuses_linkedin_and_naukri_even_after_a_redirect():
    with make_client() as c:
        with pytest.raises(BlockedHostError):
            c.get("https://www.linkedin.com/jobs/view/1/")

    def handler(req):
        if req.url.host == "short.example":
            return httpx.Response(302, headers={"Location": "https://www.naukri.com/job-listings-x-123456789"})
        raise AssertionError("redirect target must not be requested")

    c = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True, event_hooks={"request": [_guard]})
    with pytest.raises(BlockedHostError):
        c.get("https://short.example/abc")
