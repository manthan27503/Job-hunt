"""Offline regression tests for the verification/reporting fixes.

All HTTP is mocked; a temporary HttpCache is used. No live portal is touched
and no existing report entry is inspected.
"""

import csv
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collectors.careers import CareersPagesCollector, fingerprint
from core.models import Job
from core.runtime import HttpCache
from enrichment.verify import verify_one, verify_all

HEADER = ["No.", "Company", "Careers portal", "How the agent reads it", "Agent feed"]


def _portals(path: Path, rows) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in HEADER})
    return path


def _settings_with_cache(settings, tmp_path):
    settings.company_portals_file = _portals(settings.company_portals_file, [
        {"No.": 1, "Company": "Acme", "Careers portal": "https://acme.example/careers",
         "How the agent reads it": "careers page"},
    ])
    col = CareersPagesCollector(settings)
    cache = HttpCache(tmp_path / "cache.json")
    col.runtime = SimpleNamespace(cache=cache)
    return col, cache


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


# --- 1 & 2: careers page + openings ------------------------------------------

def test_featured_role_on_careers_does_not_hide_openings_role(settings, tmp_path):
    col, cache = _settings_with_cache(settings, tmp_path)

    landing = """
    <html><body>
    <a href="/careers/jobs/1">Business Analyst - Mumbai</a>
    <a href="/openings">See all openings</a>
    </body></html>
    """
    openings = """
    <html><body>
    <a href="/openings/data-analyst-2">Data Analyst - Pune</a>
    </body></html>
    """

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/careers":
            return httpx.Response(200, text=landing)
        if req.url.path == "/openings":
            return httpx.Response(200, text=openings)
        return httpx.Response(200, text="<html><body>Data Analyst. SQL.</body></html>")

    jobs, note = col.fetch_company(_client(handler), "Acme", "https://acme.example/careers")
    roles = {j.role for j in jobs}
    assert "Business Analyst - Mumbai" in roles, roles
    assert "Data Analyst - Pune" in roles, roles


def test_careers_304_still_revalidates_openings(settings, tmp_path):
    col, cache = _settings_with_cache(settings, tmp_path)

    landing = '<html><body><a href="/openings">See all openings</a></body></html>'
    openings_a = '<html><body><a href="/openings/a">Business Analyst - Pune</a></body></html>'
    openings_b = '<html><body><a href="/openings/b">Data Analyst - Bengaluru</a></body></html>'

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if req.url.path == "/careers":
            # First run: 200. Second run: 304 (unchanged landing page).
            if cache.get("pages", "https://acme.example/careers") is not None:
                return httpx.Response(304)
            return httpx.Response(200, text=landing, headers={"etag": "e1"})
        if req.url.path == "/openings":
            if cache.get("pages", "https://acme.example/openings") is not None:
                # Second run: A removed, B added.
                return httpx.Response(200, text=openings_b)
            return httpx.Response(200, text=openings_a, headers={"etag": "e2"})
        return httpx.Response(200, text="<html><body>Analyst. SQL.</body></html>")

    client = _client(handler)
    jobs1, _ = col.fetch_company(client, "Acme", "https://acme.example/careers")
    assert {j.role for j in jobs1} == {"Business Analyst - Pune"}, {j.role for j in jobs1}

    # Simulate the next run: /careers answers 304 but /openings has changed.
    jobs2, _ = col.fetch_company(client, "Acme", "https://acme.example/careers")
    roles2 = {j.role for j in jobs2}
    assert "Data Analyst - Bengaluru" in roles2, roles2
    assert "Business Analyst - Pune" not in roles2, roles2  # A is not claimed listed today


# --- 3: Ashby free "listed today" verdict --------------------------------------

ASHBY_URL = "https://jobs.ashbyhq.com/acme/00000000-0000-0000-0000-000000000001"


def test_ashby_without_collection_run_is_not_free(settings, tmp_path):
    job = Job(company="Acme", role="Data Analyst", source="ashby", job_url=ASHBY_URL)

    calls = []

    def handler(req):
        calls.append(str(req.url))
        if "api.ashbyhq.com" in str(req.url):
            return httpx.Response(200, json={"jobs": [{"id": "other-id", "isListed": True}]})
        return httpx.Response(404)

    # jobhunt verify passes seen_today={} and no collection evidence.
    status, evidence, calls_made = verify_one(job, _client(handler), seen_today=set())
    assert calls_made == 1, calls  # an actual board check was made
    assert "api.ashbyhq.com" in calls[0]
    # The ID is not on the board, so it is not a free "listed today" open.
    assert status == "closed", (status, evidence)


# --- 4: matching JSON-LD posting only ------------------------------------------

def test_only_matching_jsonld_posting_affects_target(settings, tmp_path):
    # Target vacancy is the "Business Analyst" posting. A second, longer/expired
    # JobPosting for a different vacancy must neither open nor close the target.
    target_ld = ('{"@type": "JobPosting", "title": "Business Analyst", '
                 '"url": "https://careers.example/jobs/ba", '
                 '"datePosted": "2026-10-20", '
                 '"jobLocation": {"address": {"addressLocality": "Pune", "addressCountry": "IN"}}, '
                 '"description": "<p>SQL and Excel.</p>"}')
    unrelated_ld = ('{"@type": "JobPosting", "title": "Senior Java Developer", '
                    '"url": "https://careers.example/jobs/java", '
                    '"datePosted": "2026-01-01", '
                    '"validThrough": "2026-02-01", '
                    '"description": "<p>This is a much longer description for an unrelated, expired posting."</p>}')
    html = (f"<html><body><script type='application/ld+json'>{unrelated_ld}</script>"
            f"<script type='application/ld+json'>{target_ld}</script></body></html>")

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=html)

    job = Job(company="Example", role="Business Analyst",
              source="careers_pages", job_url="https://careers.example/jobs/ba")
    st, ev, calls = verify_one(job, _client(handler), set())
    assert st == "open", (st, ev)
    assert calls == 1
    assert "Senior Java Developer" not in job.description
    assert "SQL and Excel" in job.description


def test_generic_page_plus_long_stored_description_cannot_establish_open():
    # A generic page (no matching JobPosting) with a long stored description
    # is not evidence that the target is open.
    html = "<html><body><h1>Careers - search results</h1><p>Generic listing page.</p></body></html>"
    job = Job(company="Example", role="Business Analyst",
              source="careers_pages", job_url="https://careers.example/search",
              description="x" * 500)  # long stored description

    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, text=html)

    st, ev, calls = verify_one(job, _client(handler), set())
    assert st != "open", (st, ev)
    assert calls == 1


# --- 5: exact employer-board match vs similar title ----------------------------

GH_URL = "https://stripe.com/jobs/search?gh_jid=8364868"


def test_exact_employer_board_match_confirms_sheet_vacancy():
    job = Job(company="Stripe", role="Data Analyst", source="github_sheets", job_url=GH_URL)

    def handler(req):
        u = str(req.url)
        if u == "https://boards-api.greenhouse.io/v1/boards/stripe/jobs/8364868":
            return httpx.Response(200, json={
                "id": 8364868, "absolute_url": GH_URL, "company_name": "Stripe",
                "location": {"name": "Bengaluru"}, "content": "<p>SQL and Python</p>",
            })
        return httpx.Response(404)

    st, _, calls = verify_one(job, _client(handler), set())
    assert st == "open", (st,)
    assert calls == 1
    assert job.location == "Bengaluru"


def test_similar_title_different_requisition_does_not_confirm():
    # Same role family but the board lists a different requisition / company.
    job = Job(company="Stripe", role="Data Analyst", source="github_sheets", job_url=GH_URL)

    def handler(req):
        u = str(req.url)
        if "boards-api.greenhouse.io/v1/boards/" in u and "/jobs/8364868" in u:
            # Board exists but for a different requisition/company.
            return httpx.Response(200, json={
                "id": 9999999, "absolute_url": "https://other.example/jobs/x",
                "company_name": "Other Company", "location": {"name": "Berlin"},
                "content": "<p>SQL</p>",
            })
        return httpx.Response(404)

    st, _, calls = verify_one(job, _client(handler), set())
    assert st != "open", (st,)
    assert calls >= 1


def test_blocked_or_partial_search_does_not_close_vacancy():
    # The board search is blocked/incomplete, but the posting's own page still
    # loads (generic). That must not be treated as an employer-confirmed closure.
    job = Job(company="Stripe", role="Data Analyst", source="github_sheets", job_url=GH_URL)

    def handler(req):
        u = str(req.url)
        if u == GH_URL:
            return httpx.Response(200, text="<html><body>Careers search page</body></html>")
        if "boards-api.greenhouse.io/v1/boards/" in u and "/jobs/8364868" in u:
            return httpx.Response(404)  # guessed slug not found
        if u.endswith("/boards/stripe"):
            return httpx.Response(404)  # board lookup itself blocked/not found
        return httpx.Response(404)

    st, _, calls = verify_one(job, _client(handler), set())
    # A blocked/incomplete board search is not a closure.
    assert st != "closed", (st,)
    assert calls >= 1


# --- 6: budget exhaustion and report separation --------------------------------

def test_budget_exhaustion_does_refresh_nothing():
    jobs = [Job(company=f"C{i}", role="Analyst", source="workday",
                job_url=f"https://c{i}.wd1.myworkdayjobs.com/Careers/job/R-{i}")
            for i in range(4)]

    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, json={"jobPostingInfo": {"canApply": True, "posted": True}})

    stats = verify_all({j.job_id: j for j in jobs}, _client(handler),
                       seen_today={}, complete_sources=set(), candidates=jobs,
                       max_age=45, budget=1)
    # Only one network call was affordable; the other 3 were not checked and
    # must not carry a fresh check time.
    assert stats.network_calls == 1
    unchecked = [j for j in jobs if j.verified_at == ""]
    assert len(unchecked) >= 3, [j.verified_at for j in jobs]


def test_report_distinguishes_open_location_unknown_from_vacancy_unconfirmed():
    from core.report import is_main, is_uncertain_candidate

    # Employer confirmed open, but India location not confirmed -> not "could not verify".
    open_loc_unknown = Job(company="X", role="Data Analyst", source="careers_pages",
                           job_url="https://x.example/ba", verification="open",
                           verified_at="2026-10-27 10:00 IST",
                           verify_evidence="employer page publishes a live JobPosting",
                           decision="APPLY", eligibility="eligible", location="")
    # Vacancy not confirmed -> uncertain.
    vacancy_unconfirmed = Job(company="Y", role="Data Analyst", source="jooble",
                              job_url="https://jooble.org/desc/1",
                              verification="uncertain",
                              verify_evidence="aggregator listing, employer page not confirmed",
                              decision="APPLY", eligibility="eligible", location="Pune, India")

    assert is_main(open_loc_unknown) is False
    assert is_uncertain_candidate(open_loc_unknown) is False
    assert is_uncertain_candidate(vacancy_unconfirmed) is True
