"""URL verification: a page loading is not proof that a job is open."""

import httpx

from core.models import Job
from enrichment.verify import check_age, red_flags, verify_all, verify_one

WD_URL = "https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Gurgaon-India/Associate-Analyst_R-294497"


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_workday_can_apply_is_open_and_fills_real_fields():
    def handler(req):
        assert "/wday/cxs/mastercard/CorporateCareers/job/" in str(req.url)
        return httpx.Response(200, json={"jobPostingInfo": {
            "canApply": True, "posted": True, "startDate": "2026-10-20", "jobReqId": "R-294497",
            "location": "Gurgaon, India", "country": {"descriptor": "India"},
            "jobDescription": "<p>0-2 years of experience with SQL.</p>",
        }})

    job = Job(company="Mastercard", role="Associate Analyst", source="workday", job_url=WD_URL,
              location="2 Locations", posted_at="2026-09-20", posted_verified=False)
    status, evidence, calls = verify_one(job, _client(handler))
    assert status == "open" and calls == 1
    assert "canApply=true" in evidence
    assert job.posted_at == "2026-10-20" and job.posted_verified
    assert job.req_id == "R-294497"
    assert "Gurgaon" in job.location
    assert "0-2 years" in job.description


def test_workday_404_is_closed():
    job = Job(company="M", role="A", source="workday", job_url=WD_URL)
    status, _, _ = verify_one(job, _client(lambda r: httpx.Response(404, json={})))
    assert status == "closed"


def test_workday_cannot_apply_is_closed():
    job = Job(company="M", role="A", source="workday", job_url=WD_URL)
    status, _, _ = verify_one(job, _client(lambda r: httpx.Response(200, json={"jobPostingInfo": {"canApply": False}})))
    assert status == "closed"


def test_workday_server_error_is_inconclusive_not_guessed():
    job = Job(company="M", role="A", source="workday", job_url=WD_URL)
    status, evidence, _ = verify_one(job, _client(lambda r: httpx.Response(503)))
    assert status == ""
    assert "failed" in evidence


def test_greenhouse_job_api():
    url = "https://job-boards.greenhouse.io/okta/jobs/7012345"
    job = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url=url)
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(404)

    assert verify_one(job, _client(handler))[0] == "closed"
    assert seen[0] == "https://boards-api.greenhouse.io/v1/boards/okta/jobs/7012345"
    assert verify_one(job, _client(lambda r: httpx.Response(200, json={})))[0] == "open"


def test_aggregator_is_uncertain_with_original_source():
    job = Job(company="NTT", role="Data Analyst", source="jooble", job_url="https://jooble.org/desc/1",
              original_source="careers-inc.nttdata.com")
    status, evidence, calls = verify_one(job, _client(lambda r: httpx.Response(200)))
    assert status == "uncertain" and calls == 0
    assert "careers-inc.nttdata.com" in evidence


def test_missing_from_complete_board_is_closed():
    gone = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url="https://g/1", verification="open")
    still = Job(company="Okta", role="Business Analyst", source="greenhouse", job_url="https://g/2")
    jobs = {gone.job_id: gone, still.job_id: still}
    verify_all(jobs, _client(lambda r: httpx.Response(200)), seen_today={"greenhouse": {still.job_id}},
               complete_sources={"greenhouse"}, candidates=[], max_age=45, budget=10)
    assert gone.verification == "closed" and gone.closed_at
    assert still.verification != "closed"


def test_incomplete_fetch_never_closes_anything():
    job = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url="https://g/1", verification="open")
    verify_all({job.job_id: job}, _client(lambda r: httpx.Response(200)), seen_today={"greenhouse": set()},
               complete_sources=set(), candidates=[], max_age=45, budget=10)
    assert job.verification == "open"


def test_old_aggregator_listing_expires_but_employer_listing_does_not():
    agg = Job(company="X", role="Data Analyst", source="jooble", posted_at="2026-01-01")
    ats = Job(company="X", role="Data Analyst", source="greenhouse", posted_at="2026-01-01", posted_verified=True)
    assert check_age(agg, 45) and agg.verification == "expired"
    assert not check_age(ats, 45)


def test_hn_2020_records_expire():
    old = Job(company="T1D Exchange", role="Junior Analyst", source="hackernews", posted_at="2020-03-25T00:00:00+00:00")
    assert check_age(old, 45)


def test_budget_is_respected():
    jobs = [Job(company=f"C{i}", role="A", source="workday", job_url=WD_URL.replace("R-294497", f"R-{i}")) for i in range(5)]
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(200, json={"jobPostingInfo": {"canApply": True, "posted": True}})

    stats = verify_all({j.job_id: j for j in jobs}, _client(handler), seen_today={}, complete_sources=set(),
                       candidates=jobs, max_age=45, budget=2)
    assert len(calls) == 2 and stats.network_calls == 2


def test_failed_recheck_of_unlisted_open_job_becomes_uncertain():
    # Seen live on 2026-10-24: Workday answered 403 for jobs last listed two
    # days earlier, and the report kept showing them as open.
    old = Job(company="Gartner", role="Financial Data Analyst", source="workday", job_url=WD_URL,
              verification="open", verified_at="2026-10-22 23:40 IST", verify_evidence="Workday reports canApply=true")
    stats = verify_all({old.job_id: old}, _client(lambda r: httpx.Response(403)), seen_today={"workday": set()},
                       complete_sources=set(), candidates=[old], max_age=45, budget=10)
    assert old.verification == "uncertain"
    assert "HTTP 403" in old.verify_evidence and "not in today's listings" in old.verify_evidence
    assert "2026-10-22 23:40 IST" in old.verify_evidence
    assert old.verified_at == "2026-10-22 23:40 IST"  # no fake check time; the next run retries it
    assert stats.errors


def test_failed_recheck_keeps_open_while_still_listed_today():
    job = Job(company="Mastercard", role="Analyst", source="workday", job_url=WD_URL,
              verification="open", verified_at="2026-10-23 21:10 IST")
    verify_all({job.job_id: job}, _client(lambda r: httpx.Response(403)), seen_today={"workday": {job.job_id}},
               complete_sources=set(), candidates=[job], max_age=45, budget=10)
    assert job.verification == "open"


def test_workday_s22_for_an_unlisted_job_is_closed():
    # Seen 2026-10-24: S&T Bank R-1580 had left the board; Workday answered
    # 403 {"errorCode":"S22","message":"permission denied"} every run.
    s22 = lambda r: httpx.Response(403, json={"errorCode": "S22", "httpStatus": 403, "message": "permission denied"})  # noqa: E731
    gone = Job(company="S&T Bank", role="Analyst", source="workday", job_url=WD_URL, verification="uncertain")
    verify_all({gone.job_id: gone}, _client(s22), seen_today={"workday": set()},
               complete_sources=set(), candidates=[gone], max_age=45, budget=10)
    assert gone.verification == "closed" and "taken down" in gone.verify_evidence
    # Still listed today: not closed on the 403 alone.
    listed = Job(company="S&T Bank", role="Analyst", source="workday", job_url=WD_URL, verification="open",
                 verified_at="2026-10-23 21:10 IST")
    verify_all({listed.job_id: listed}, _client(s22), seen_today={"workday": {listed.job_id}},
               complete_sources=set(), candidates=[listed], max_age=45, budget=10)
    assert listed.verification == "open"


def test_red_flags():
    job = Job(company="X", role="Data Entry Analyst", source="jooble",
              description="Pay a registration fee of Rs 500. Apply on WhatsApp only.")
    flags = red_flags(job)
    assert any("fee" in f for f in flags)
    assert any("WhatsApp" in f for f in flags)


def test_oracle_recruiting_verifies_open_and_empty_is_closed():
    url = "https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/job/210805766"
    open_payload = {"items": [{
        "Id": "210805766", "RequisitionNumber": "210805766", "Title": "Business Analyst",
        "ExternalPostedStartDate": "2026-11-10T00:00:00Z", "PrimaryLocation": "Mumbai, India",
        "PrimaryLocationCountry": "IN", "ExternalDescriptionStr": "<p>0-1 years SQL Power BI</p>",
    }]}
    j1 = Job(company="JPMC", role="Business Analyst", source="other_systems", job_url=url)
    st, ev, calls = verify_one(j1, _client(lambda r: httpx.Response(200, json=open_payload)), set())
    assert st == "open" and calls == 1 and "Oracle Recruiting" in ev
    assert j1.posted_verified and "Mumbai" in j1.location and "SQL Power BI" in j1.description

    j2 = Job(company="JPMC", role="Business Analyst", source="other_systems", job_url=url)
    st2, _, calls2 = verify_one(j2, _client(lambda r: httpx.Response(200, json={"items": []})), set())
    assert st2 == "closed" and calls2 == 1


def test_greenhouse_custom_domain_gh_jid_verified():
    url = "https://stripe.com/jobs/search?gh_jid=8364868"
    job = Job(company="Stripe", role="Data Analyst", source="github_sheets", job_url=url)

    def handler(req):
        if str(req.url) == "https://boards-api.greenhouse.io/v1/boards/stripe/jobs/8364868":
            return httpx.Response(200, json={
                "id": 8364868, "absolute_url": url, "company_name": "Stripe",
                "location": {"name": "Bengaluru"}, "content": "<p>SQL and Python</p>",
            })
        return httpx.Response(404)

    st, _, calls = verify_one(job, _client(handler), set())
    assert st == "open" and calls == 1 and job.location == "Bengaluru" and "SQL" in job.description


def test_employer_html_detects_closed_error_redirect_expired_and_open_jsonld():
    def handler(req):
        u = str(req.url)
        if u.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        if "errorpage" in u:
            return httpx.Response(200, text="<html><body>Exception</body></html>")
        if "ey.com" in u:
            return httpx.Response(302, headers={"Location": "https://careers.ey.com/errorpage/?errortype=Exception"})
        if "wipro.com" in u:
            return httpx.Response(200, text="<html><body>You can't view this job because it's not available at this time.</body></html>")
        if "commercex.com" in u:
            return httpx.Response(200, text="<html><body><h1>Business Analyst</h1><p>Gurugram Posted 8 years ago. Apply now.</p></body></html>")
        if "moodys.com" in u:
            ld = '{"@type": "JobPosting", "title": "Risk Analyst", "description": "SQL and Excel analytics in Noida.", "jobLocation": {"address": {"addressLocality": "Noida", "addressCountry": "IN"}}}'
            return httpx.Response(200, text=f"<html><script type='application/ld+json'>{ld}</script></html>")
        return httpx.Response(404)

    c = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    assert verify_one(Job(company="EY", role="Consultant", source="other_systems", job_url="https://careers.ey.com/ey/job/x/1"), c, set())[0] == "closed"
    assert verify_one(Job(company="Wipro", role="Analyst", source="other_systems", job_url="https://careers.wipro.com/job/x/1-en_US"), c, set())[0] == "closed"
    assert verify_one(Job(company="Commercex", role="Business Analyst", source="careers_pages", job_url="https://www.commercex.com/jobs/ba/"), c, set())[0] == "expired"
    m = Job(company="Moody's", role="Risk Analyst", source="careers_pages", job_url="https://careers.moodys.com/en/job/1")
    st, _, calls = verify_one(m, c, set())
    assert st == "open" and calls == 1 and "Noida" in m.location


def test_sheet_links_check_adzuna_410_devsunite_closed_unstop_and_jobright():
    import json as _json

    def handler(req):
        u = str(req.url)
        if u.endswith("/robots.txt"):
            return httpx.Response(200, text="")
        if "adzuna.in" in u:
            return httpx.Response(410, text="Page not found")
        if "devsunite.com" in u:
            return httpx.Response(200, text="<html><h2>This position has closed</h2></html>")
        if "unstop.com/api/public/competition/1010001" in u:
            return httpx.Response(200, json={"data": {"competition": {"status": "CLOSED", "regn_open": 0, "end_date": "2026-10-01T00:00:00+05:30"}}})
        if "unstop.com/api/public/competition/2020002" in u:
            return httpx.Response(200, json={"data": {"competition": {"status": "LIVE", "regn_open": 1, "end_date": "2099-12-31T00:00:00+05:30", "details": "<p>SQL</p>", "locations": [{"city": "Pune", "country": "India"}]}}})
        if "jobright.ai" in u:
            nd = _json.dumps({"props": {"pageProps": {"dataSource": {"jobResult": {
                "isDeleted": False, "countryCode": "US", "jobLocation": "United States",
                "isWorkAuthRequired": True, "jobSummary": "Entry-level analyst.",
            }}}}})
            return httpx.Response(200, text=f'<html><script id="__NEXT_DATA__" type="application/json">{nd}</script></html>')
        return httpx.Response(404)

    c = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    assert verify_one(Job(company="A", role="Analyst", source="github_sheets", job_url="https://www.adzuna.in/details/1"), c)[0] == "closed"
    assert verify_one(Job(company="B", role="Analyst", source="github_sheets", job_url="https://devsunite.com/jobs/x"), c)[0] == "closed"
    assert verify_one(Job(company="C", role="Analyst", source="github_sheets", job_url="https://unstop.com/jobs/role-1010001"), c)[0] == "closed"
    u_live = Job(company="D", role="Analyst", source="github_sheets", job_url="https://unstop.com/jobs/role-2020002")
    assert verify_one(u_live, c)[0] == "open" and "Pune" in u_live.location
    jr = Job(company="E", role="Analyst", source="github_sheets", job_url="https://jobright.ai/jobs/info/1", location="United States", remote=True)
    st, _, _ = verify_one(jr, c)
    assert st == "uncertain" and "Work authorization" in jr.description


def test_workday_challenge_circuit_breaks_without_burning_budget():
    wd_jobs = [
        Job(company=f"W{i}", role="Analyst", source="workday", job_url=WD_URL.replace("R-294497", f"R-{i}"))
        for i in range(6)
    ]
    gh = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url="https://job-boards.greenhouse.io/okta/jobs/1")
    seen_urls = []

    def handler(req):
        seen_urls.append(str(req.url))
        if "myworkdayjobs.com" in str(req.url):
            return httpx.Response(429, headers={"cf-mitigated": "challenge"})
        return httpx.Response(200, json={"id": 1})

    stats = verify_all(
        {j.job_id: j for j in wd_jobs + [gh]},
        _client(handler),
        seen_today={},
        complete_sources=set(),
        candidates=wd_jobs + [gh],
        max_age=45,
        budget=10,
    )
    assert sum(1 for u in seen_urls if "myworkdayjobs.com" in u) == 3
    assert gh.verification == "open"
    assert stats.network_calls == 4


def test_jobright_security_challenge_is_inconclusive_and_circuit_breaks():
    jr_jobs = [
        Job(company=f"J{i}", role="Analyst", source="github_sheets", job_url=f"https://jobright.ai/jobs/info/{i}")
        for i in range(5)
    ]
    seen_urls = []

    def handler(req):
        seen_urls.append(str(req.url))
        if "/_jr/security/challenge" in str(req.url):
            return httpx.Response(200, text="<html><body>Challenge</body></html>")
        return httpx.Response(302, headers={"Location": "https://jobright.ai/_jr/security/challenge?return=%2Fjobs"})

    c = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    stats = verify_all(
        {j.job_id: j for j in jr_jobs},
        c,
        seen_today={},
        complete_sources=set(),
        candidates=jr_jobs,
        max_age=45,
        budget=10,
    )
    assert sum(1 for u in seen_urls if "/jobs/info/" in u) == 3
    assert stats.network_calls == 3


def test_workday_collector_stops_hammering_shared_edge_on_consecutive_429(monkeypatch):
    from types import SimpleNamespace
    from collectors import workday as wd_mod
    from collectors.workday import WorkdayCollector

    monkeypatch.setattr(wd_mod.time, "sleep", lambda _s: None)
    boards = [f"Company{i}=https://c{i}.wd3.myworkdayjobs.com/Careers" for i in range(15)]
    settings = SimpleNamespace(workday_boards=boards, workday_terms=["analyst", "analytics"])
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(429, headers={"cf-mitigated": "challenge"})

    collector = WorkdayCollector(settings)
    res = collector.run(httpx.Client(transport=httpx.MockTransport(handler)))
    assert not res.jobs
    assert any("skipped" in w and "rate-limited" in w for w in res.warnings)
    assert len(seen) < 15


def test_workday_collector_accepts_a_bare_url_board(monkeypatch):
    """A board pasted without an employer name must still be fetched."""
    from types import SimpleNamespace
    from collectors import workday as wd_mod
    from collectors.workday import WorkdayCollector

    monkeypatch.setattr(wd_mod.time, "sleep", lambda _s: None)
    settings = SimpleNamespace(
        workday_boards=["https://acme.wd3.myworkdayjobs.com/Careers"],
        workday_terms=["analyst"],
    )
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, json={"jobPostings": [
            {"title": "Data Analyst", "externalPath": "/job/1", "locationsText": "Pune, India",
             "bulletFields": [], "postedOn": "Today"}
        ]})

    collector = WorkdayCollector(settings)
    res = collector.run(httpx.Client(transport=httpx.MockTransport(handler)))

    assert seen
    assert any("acme.wd3.myworkdayjobs.com" in url for url in seen)
    assert [j.company for j in res.jobs] == ["Acme"]


def test_workday_collector_partial_429_resilience(monkeypatch):
    """Test that Workday collector handles partial 429s - some boards challenged, others work."""
    from types import SimpleNamespace
    from collectors import workday as wd_mod
    from collectors.workday import WorkdayCollector

    monkeypatch.setattr(wd_mod.time, "sleep", lambda _s: None)
    
    # First 3 boards return 429 (challenged), next 2 return valid jobs
    boards = [
        f"Blocked{i}=https://b{i}.wd3.myworkdayjobs.com/Careers" for i in range(3)
    ] + [
        f"Healthy{i}=https://h{i}.wd3.myworkdayjobs.com/Careers" for i in range(2)
    ]
    settings = SimpleNamespace(workday_boards=boards, workday_terms=["analyst"])
    seen = []

    def handler(req):
        seen.append(str(req.url))
        url = str(req.url)
        # First 3 hosts (b0, b1, b2) return 429 challenge
        if any(f"b{i}.wd3.myworkdayjobs.com" in url for i in range(3)):
            return httpx.Response(429, headers={"cf-mitigated": "challenge"})
        # Healthy hosts return valid jobs
        return httpx.Response(200, json={"jobPostings": [
            {"title": "Data Analyst", "externalPath": "/job/1", "locationsText": "Pune, India", "bulletFields": [], "postedOn": "Today"}
        ]})

    collector = WorkdayCollector(settings)
    res = collector.run(httpx.Client(transport=httpx.MockTransport(handler)))
    
    # Should still get jobs from healthy boards
    assert len(res.jobs) > 0
    assert all(j.company.startswith("Healthy") for j in res.jobs)
    # Should not raise RuntimeError (source not completely broken)
    assert not res.error or "challenged" in (res.error or "").lower()


def test_workday_collector_health_sorting(monkeypatch):
    """Test that boards are sorted by health (healthy boards first)."""
    from types import SimpleNamespace
    from collectors import workday as wd_mod
    from collectors.workday import WorkdayCollector
    from core.runtime import TargetHealth, RunContext
    import tempfile
    from pathlib import Path
    from datetime import date, timedelta

    monkeypatch.setattr(wd_mod.time, "sleep", lambda _s: None)
    
    boards = [
        "OldHealthy=https://old.wd3.myworkdayjobs.com/Careers",
        "RecentHealthy=https://recent.wd3.myworkdayjobs.com/Careers",
        "NeverSeen=https://never.wd3.myworkdayjobs.com/Careers",
        "Failing=https://fail.wd3.myworkdayjobs.com/Careers",
    ]
    settings = SimpleNamespace(workday_boards=boards, workday_terms=["analyst"])
    
    # Create a mock health file with known records
    with tempfile.TemporaryDirectory() as tmpdir:
        health_file = Path(tmpdir) / "source_health.json"
        health_data = {
            "targets": {
                "workday|RecentHealthy=https://recent.wd3.myworkdayjobs.com/Careers": {
                    "collector": "workday",
                    "target": "RecentHealthy=https://recent.wd3.myworkdayjobs.com/Careers",
                    "last_ok": date.today().isoformat(),
                    "fail_days": 0,
                },
                "workday|OldHealthy=https://old.wd3.myworkdayjobs.com/Careers": {
                    "collector": "workday",
                    "target": "OldHealthy=https://old.wd3.myworkdayjobs.com/Careers",
                    "last_ok": (date.today() - timedelta(days=10)).isoformat(),
                    "fail_days": 0,
                },
                "workday|Failing=https://fail.wd3.myworkdayjobs.com/Careers": {
                    "collector": "workday",
                    "target": "Failing=https://fail.wd3.myworkdayjobs.com/Careers",
                    "fail_days": 5,
                    "last_try": date.today().isoformat(),
                },
            }
        }
        health_file.write_text(__import__('json').dumps(health_data))
        
        # Mock runtime with health
        class MockRuntime:
            def __init__(self, health_path):
                self.health = TargetHealth(health_path)
        
        collector = WorkdayCollector(settings)
        collector.runtime = MockRuntime(health_file)
        
        sorted_boards = collector._sort_boards_by_health()
        
        # Recent healthy should come first
        assert sorted_boards[0] == "RecentHealthy=https://recent.wd3.myworkdayjobs.com/Careers"
        # Never seen should be in middle
        assert "NeverSeen" in sorted_boards[1] or "NeverSeen" in sorted_boards[2]
        # Failing should be last
        assert sorted_boards[-1] == "Failing=https://fail.wd3.myworkdayjobs.com/Careers"


def test_other_systems_workable_uses_json_api():
    seen = []

    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, json={"description": "<p>SQL and Python</p>", "location": {"country": "India"}})

    job = Job(
        company="Acme",
        role="Data Analyst",
        source="other_systems",
        job_url="https://apply.workable.com/acme/j/ABC123/",
    )
    status, evidence, calls = verify_one(job, _client(handler))
    assert status == "open" and calls == 1
    assert "Workable posting API" in evidence
    assert seen == ["https://apply.workable.com/api/v2/accounts/acme/jobs/ABC123"]
