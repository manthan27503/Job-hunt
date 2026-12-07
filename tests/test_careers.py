"""Daily company portal list and the careers-page collector."""

import csv
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from collectors.base import BlockedHostError, make_client
from collectors.careers import CareersPagesCollector, job_links
from core.employers import EmployerList, apply_rotation
from core.runtime import HttpCache

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "data" / "employers" / "company_portals.csv"
HEADER = ["No.", "Company", "Careers portal", "How the agent reads it", "Agent feed"]

CAREERS_HTML = """
<html><body>
<nav><a href="/careers">Careers</a> <a href="/services/data-analytics">Data &amp; Analytics</a></nav>
<a href="/careers/jobs/10234">Business Analyst - Mumbai</a>
<a href="/careers/jobs/10235">Senior Java Developer</a>
<a href="/careers/jobs?page=2">View all openings</a>
<script type="application/ld+json">
{"@type": "JobPosting", "title": "Data Analyst", "url": "/careers/jobs/10240", "datePosted": "2026-10-20",
 "jobLocation": {"address": {"addressLocality": "Pune", "addressCountry": "IN"}}, "description": "<p>SQL, Excel</p>"}
</script>
</body></html>
"""


def _portals(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Keep any extra columns a test supplies (for example "Other job systems seen").
    fields = list(dict.fromkeys(HEADER + [key for row in rows for key in row]))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in fields})
    return path


def test_job_links_keep_role_postings_and_skip_navigation():
    jobs = job_links(CAREERS_HTML, "https://acme.example/careers")
    titles = {j["title"] for j in jobs}
    assert titles == {"Data Analyst", "Business Analyst - Mumbai"}  # developer has no analyst-type word
    ld = next(j for j in jobs if j["title"] == "Data Analyst")
    assert ld["url"] == "https://acme.example/careers/jobs/10240" and "Pune" in ld["location"]


def test_job_links_skips_category_count_and_multi_job_pages():
    html = """<html><body>
    <a href="/jobs/business-analyst-jobs-for-freshers">Business Analyst ( 42 )</a>
    <a href="/jobs/data-analyst-jobs-for-freshers">Data Analyst Jobs for Freshers</a>
    <a href="/jobs/real-role-123">Associate Data Analyst</a>
    </body></html>"""
    jobs = job_links(html, "https://acme.example/")
    assert [j["title"] for j in jobs] == ["Associate Data Analyst"]


def test_collector_reads_only_careers_page_rows(settings, monkeypatch):
    settings.company_portals_file = _portals(settings.company_portals_file, [
        {"No.": 1, "Company": "Acme Analytics", "Careers portal": "https://acme.example/careers",
         "How the agent reads it": "careers page"},
        {"No.": 2, "Company": "Capco", "Careers portal": "https://job-boards.greenhouse.io/capco",
         "How the agent reads it": "job feed", "Agent feed": "greenhouse:capco"},
        {"No.": 3, "Company": "Nowhere Ltd", "How the agent reads it": "not readable (no website)"},
    ])
    col = CareersPagesCollector(settings)
    assert [r["Company"] for r in col.rows] == ["Acme Analytics"]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/careers":
            return httpx.Response(200, text=CAREERS_HTML)
        return httpx.Response(200, text="<html><body>Business Analyst. Location: Mumbai, India. SQL.</body></html>")

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    jobs = col.fetch(client)
    assert {j.role for j in jobs} == {"Data Analyst", "Business Analyst - Mumbai"}
    assert all(j.company == "Acme Analytics" and j.source == "careers_pages" for j in jobs)
    assert col.last_complete is False  # an empty page never closes a job


def test_robots_txt_is_respected(settings):
    settings.company_portals_file = _portals(settings.company_portals_file, [
        {"Company": "Shy Co", "Careers portal": "https://shy.example/careers", "How the agent reads it": "careers page"}])

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /careers\n")
        raise AssertionError("must not fetch a disallowed page")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    jobs, note = CareersPagesCollector(settings).fetch_company(client, "Shy Co", "https://shy.example/careers")
    assert jobs == [] and "robots" in note


def test_portal_feeds_join_the_daily_search(settings):
    rows = [
        {"Company": "Capco", "How the agent reads it": "job feed", "Agent feed": "greenhouse:capco"},
        {"Company": "Barclays", "How the agent reads it": "job feed",
         "Agent feed": "workday:https://barclays.wd3.myworkdayjobs.com/External_Career_Site_Barclays"},
        {"Company": "Acme", "How the agent reads it": "careers page", "Careers portal": "https://acme.example/careers"},
    ]
    settings.enabled_collectors = ["workday", "greenhouse", "careers_pages"]
    settings.workday_boards, settings.greenhouse_boards = [], []
    s = apply_rotation(settings, date(2026, 10, 23), EmployerList([]), rows)
    assert "capco" in settings.greenhouse_boards
    assert "Barclays=https://barclays.wd3.myworkdayjobs.com/External_Career_Site_Barclays" in settings.workday_boards
    assert s["portals"] == {"companies": 3, "job_feed": 2, "careers_page": 1, "your_links": 0,
                            "careers_page_collector_on": True}


def test_linkedin_and_naukri_are_never_fetched_even_from_a_careers_page():
    with make_client() as c, pytest.raises(BlockedHostError):
        c.get("https://www.naukri.com/job-listings-x")
    links = job_links('<a href="https://in.linkedin.com/jobs/view/123">Business Analyst</a>', "https://x.example/")
    assert links == []


@pytest.mark.parametrize("company,title,host,body,ok", [
    ("Crescendo Global", "Crescendo AI | Customer experience", "www.crescendo.ai", "San Francisco", False),
    ("Career Solutions", "Career.com - Find jobs", "career.com", "", False),
    ("Movate Technologies", "Movate | Digital services", "www.movate.com", "Offices in Chennai", True),
    ("eClerx", "A Trusted Innovation Partner | eClerx", "eclerx.com", "", True),
    ("SG Analytics", "SG Analytics | Research", "www.sganalytics.com", "", True),
])
def test_a_website_must_belong_to_the_company(company, title, host, body, ok):
    from tools.find_careers_pages import _names_company
    assert _names_company(company, title, host, body) is ok


def test_real_portal_list():
    if not REAL.exists():
        pytest.skip("portal list not built")
    with REAL.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2000
    assert len({r["Company"] for r in rows}) == len(rows)
    text = REAL.read_text(encoding="utf-8-sig").lower()
    assert "predis" not in text and "linkedin.com" not in text and "naukri.com" not in text
    assert "–" not in text and "—" not in text
    for r in rows:
        if r["How the agent reads it"] == "careers page":
            assert r["Careers portal"].startswith("http")
        if r["How the agent reads it"] == "job feed":
            from core.employers import COLLECTOR_FOR

            assert r["Agent feed"].split(":", 1)[0] in COLLECTOR_FOR


def test_remember_handles_none_page(tmp_path):
    """Test that _remember() handles page=None gracefully (Playwright success path)."""
    cache = HttpCache(tmp_path / "test_cache_remember.json")
    cache.data = {"pages": {}, "robots": {}, "details": {}}
    
    relevant = [
        {"title": "Business Analyst", "url": "https://acme.example/careers/jobs/1", "location": "Pune", "description": "SQL", "posted": ""},
        {"title": "Data Analyst", "url": "https://acme.example/careers/jobs/2", "location": "Mumbai", "description": "Python", "posted": ""},
    ]
    fp = "test_fingerprint"
    
    # This should not raise AttributeError when page=None
    CareersPagesCollector._remember(cache, "https://acme.example/careers", None, fp, relevant, "", relevant)
    
    # Verify cache was written with empty etag/modified
    cached = cache.data["pages"].get("https://acme.example/careers")
    assert cached is not None
    assert cached["fp"] == fp
    assert cached["etag"] == ""
    assert cached["modified"] == ""
    assert cached["openings_url"] == ""
    assert len(cached["jobs"]) == 2


def test_remember_with_real_page(tmp_path):
    """Test that _remember() works with a real httpx.Response page."""
    cache = HttpCache(tmp_path / "test_remember_real_page.json")
    cache.data = {"pages": {}, "robots": {}, "details": {}}
    
    # Mock a real httpx.Response
    page = MagicMock()
    page.headers = {"etag": '"abc123"', "last-modified": "Wed, 21 Oct 2026 07:28:00 GMT"}
    
    relevant = [{"title": "Business Analyst", "url": "https://acme.example/careers/jobs/1", "location": "Pune", "description": "SQL", "posted": ""}]
    fp = "test_fingerprint_2"
    
    CareersPagesCollector._remember(cache, "https://acme.example/careers", page, fp, relevant, "", relevant)
    
    cached = cache.data["pages"].get("https://acme.example/careers")
    assert cached is not None
    assert cached["fp"] == fp
    assert cached["etag"] == '"abc123"'
    assert cached["modified"] == "Wed, 21 Oct 2026 07:28:00 GMT"


def test_playwright_success_path_caches_jobs(settings, monkeypatch, tmp_path):
    """Test that Playwright success path correctly caches jobs without crashing."""
    # Create a mock cache
    cache = HttpCache(tmp_path / "http_cache.json")
    cache.data = {"pages": {}, "robots": {}, "details": {}, "llm_extract": {}}
    
    settings.company_portals_file = _portals(settings.company_portals_file, [
        {"No.": 1, "Company": "Acme Analytics", "Careers portal": "https://acme.example/careers",
         "How the agent reads it": "careers page", "Other job system seen": "oracle recruiting"},
    ])
    
    # Mock the runtime with cache
    class MockRuntime:
        def __init__(self, cache):
            self.cache = cache
    
    col = CareersPagesCollector(settings)
    col.runtime = MockRuntime(cache)
    
    # Mock fetch_js_careers_page to return jobs (simulating Playwright success)
    def mock_fetch_js_careers_page(url, company, max_pages, max_jobs, detail_limit):
        return [
            {"title": "Business Analyst", "url": "https://acme.example/careers/jobs/1", "location": "Pune, India", "description": "SQL and Excel", "posted": ""},
            {"title": "Data Analyst", "url": "https://acme.example/careers/jobs/2", "location": "Mumbai, India", "description": "Python and Pandas", "posted": ""},
        ]
    
    monkeypatch.setattr("collectors.careers.fetch_js_careers_page", mock_fetch_js_careers_page)
    
    # Create a mock client
    def handler(req):
        return httpx.Response(200, text="<html><body>test</body></html>")
    
    client = httpx.Client(transport=httpx.MockTransport(handler))
    
    # This should not crash with AttributeError on page.headers
    jobs, note = col.fetch_company(client, "Acme Analytics", "https://acme.example/careers")
    
    assert len(jobs) == 2
    assert "playwright" in note
    assert cache.data["pages"]["https://acme.example/careers"]["etag"] == ""
    assert cache.data["pages"]["https://acme.example/careers"]["modified"] == ""


def test_llm_extract_keeps_only_anchors_that_exist(settings, tmp_path):
    """The fallback may never invent a posting URL, and it caches per page."""
    cache = HttpCache(tmp_path / "llm_extract_cache.json")
    col = CareersPagesCollector(settings)
    html = """
    <html><body>
    <a href="/careers/jobs/101">Data Analyst</a>
    <a href="/careers/jobs/102">Business Analyst</a>
    <a href="/privacy">Privacy</a>
    </body></html>
    """

    class FakeLLM:
        calls = 0

        def available(self):
            return True

        def generate_json(self, prompt, **kwargs):
            FakeLLM.calls += 1
            assert "anchors" in prompt.lower()
            return {"jobs": [
                {"title": "Data Analyst", "url": "https://acme.example/careers/jobs/101",
                 "location": "Pune"},
                {"title": "Business Analyst", "url": "https://acme.example/careers/jobs/102"},
                {"title": "Fake Analyst", "url": "https://acme.example/careers/jobs/999"},
            ]}

    col.llm = FakeLLM()
    jobs = col._llm_extract(html, "Acme", "https://acme.example/careers", cache)

    assert [job["url"] for job in jobs] == [
        "https://acme.example/careers/jobs/101",
        "https://acme.example/careers/jobs/102",
    ]
    assert jobs[0]["location"] == "Pune"
    assert FakeLLM.calls == 1

    # Same page fingerprint: reuse the cache, do not spend another model call.
    again = col._llm_extract(html, "Acme", "https://acme.example/careers", cache)
    assert [job["url"] for job in again] == [job["url"] for job in jobs]
    assert FakeLLM.calls == 1
