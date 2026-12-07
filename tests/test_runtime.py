"""Run reliability (resume, dropped connection, caches, source health), your own
careers links, and the readers for the other job systems."""

import csv
import json
from datetime import date, timedelta

import httpx
import pytest
from openpyxl import Workbook

from collectors.base import Collector
from collectors.careers import CareersPagesCollector
from collectors.other_systems import OtherSystemsCollector, parse_entry
from core.employers import apply_rotation, EmployerList
from core.models import Job, RunResult
from core.portals import feed_from_url, load_my_links, merged_portal_rows
from core.runtime import Checkpoint, HttpCache, NetGuard, RunContext, TargetHealth, keep_awake
from enrichment.verify import verify_one

HEADER = ["No.", "Company", "Careers portal", "How the agent reads it", "Agent feed"]


def _portals(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({h: r.get(h, "") for h in HEADER})
    return path


def _my_links(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    ws = wb.active
    ws.title = "Your links"
    ws.append(["Company", "Your careers link", "Why the agent cannot read it now"])
    for r in rows:
        ws.append(list(r))
    wb.save(path)
    return path


# -- links --------------------------------------------------------------------------------

@pytest.mark.parametrize("url,feed", [
    ("https://barclays.wd3.myworkdayjobs.com/en-US/External_Career_Site_Barclays/job/123",
     "workday:https://barclays.wd3.myworkdayjobs.com/External_Career_Site_Barclays"),
    ("https://job-boards.greenhouse.io/capco/jobs/123", "greenhouse:capco"),
    ("https://jobs.lever.co/atlan/abc", "lever:atlan"),
    ("https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001/requisitions",
     "oracle:https://jpmc.fa.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1001"),
    ("https://innofied.zohorecruit.in/jobs/Careers/31467/Business-Analyst", "zoho:https://innofied.zohorecruit.in/jobs/Careers"),
    ("https://azilen.zohorecruit.in", "zoho:https://azilen.zohorecruit.in/jobs/Careers"),
    ("https://cloudthat.keka.com/careers/jobdetails/1", "keka:https://cloudthat.keka.com/careers/"),
    ("https://apply.workable.com/blue-altair/j/0770DA56CD/", "workable:blue-altair"),
    ("https://careers-pinkerton.icims.com/jobs/3213/x/job", "icims:https://careers-pinkerton.icims.com"),
    ("https://cr2.bamboohr.com/careers/211", "bamboohr:cr2"),
    ("https://inorg-global.breezy.hr/p/abc", "breezy:inorg-global"),
    ("https://jobs.jobvite.com/webmd/jobs", "jobvite:webmd"),
    ("https://acme.teamtailor.com/jobs", "teamtailor:acme"),
    ("https://flick2know.freshteam.com/jobs", "freshteam:flick2know"),
    ("https://www.acme.com/careers", ""),
])
def test_feed_from_url(url, feed):
    assert feed_from_url(url) == feed


def test_your_links_are_merged_into_the_daily_list(settings):
    settings.company_portals_file = _portals(settings.company_portals_file, [
        {"No.": 1, "Company": "Acme Analytics", "How the agent reads it": "not readable (no website)"},
        {"No.": 2, "Company": "Beta Corp", "How the agent reads it": "not readable (no careers page)"},
        {"No.": 3, "Company": "Gamma Ltd", "How the agent reads it": "not readable (no website)"},
    ])
    _my_links(settings.my_careers_links_file, [
        ("Acme Analytics", "https://acme.example/careers", ""),
        ("Beta Corp", "https://ejgk.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_3", ""),
        ("Gamma Ltd", "https://www.linkedin.com/company/gamma/jobs", ""),
        ("Delta New", "apply.workable.com/delta", ""),
    ])
    mine = load_my_links(settings.my_careers_links_file)
    assert "linkedin" in mine["gamma"]["note"].lower()
    rows = {r["Company"]: r for r in merged_portal_rows(settings)}
    assert rows["Acme Analytics"]["How the agent reads it"] == "careers page"
    assert rows["Beta Corp"]["Agent feed"].startswith("oracle:")
    assert rows["Gamma Ltd"]["How the agent reads it"].startswith("not readable")  # LinkedIn never used
    assert rows["Delta New"]["Agent feed"] == "workable:delta"
    assert [r["Company"] for r in CareersPagesCollector(settings).rows] == ["Acme Analytics"]

    settings.enabled_collectors = ["other_systems", "careers_pages"]
    s = apply_rotation(settings, date(2026, 10, 23), EmployerList([]))
    assert "Beta Corp=oracle:https://ejgk.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_3" in settings.other_feeds
    assert "Delta New=workable:delta" in settings.other_feeds
    assert s["portals"]["your_links"] == 3
    assert parse_entry("EY / EY GDS=successfactors:https://careers.ey.com") == ("EY / EY GDS", "successfactors",
                                                                               "https://careers.ey.com")


# -- checkpoint, connection guard, health ----------------------------------------------------

class Boards(Collector):
    name = "boards"

    def __init__(self, settings, fail=()):
        super().__init__(settings)
        self.calls = []
        self.fail = set(fail)

    def fetch(self, client):
        jobs, warns = self.each_target(["a", "b", "c"], self.one, workers=1)
        self.last_warnings = warns
        return jobs

    def one(self, t):
        self.calls.append(t)
        if t in self.fail:
            raise httpx.HTTPStatusError("x", request=httpx.Request("GET", "http://x"), response=httpx.Response(404))
        return [Job(company=f"Co {t}", role="Business Analyst", source=self.name, job_url=f"https://x/{t}")]


def test_interrupted_run_is_resumed(settings, tmp_path):
    rt = RunContext(tmp_path)
    col = Boards(settings)
    col.runtime = rt
    col.fetch(None)
    assert col.calls == ["a", "b", "c"]
    # The run was cut off before finishing: a new run reuses all three answers.
    rt2 = RunContext(tmp_path)
    col2 = Boards(settings)
    col2.runtime = rt2
    jobs = col2.fetch(None)
    assert col2.calls == [] and len(jobs) == 3 and rt2.checkpoint.resumed == 3
    rt2.finish()  # a completed run removes the checkpoint
    rt3 = RunContext(tmp_path)
    assert rt3.checkpoint.done == {}
    rt4 = RunContext(tmp_path, fresh=True)
    assert rt4.checkpoint.done == {}


def test_old_checkpoint_is_ignored(tmp_path):
    p = tmp_path / "cp.jsonl"
    p.write_text(json.dumps({"started": "2020-01-01T00:00:00+00:00"}) + "\n" +
                 json.dumps({"c": "x", "t": "y", "jobs": []}) + "\n", encoding="utf-8")
    assert Checkpoint(p).done == {}


def test_dropped_connection_waits_then_retries(settings, tmp_path):
    rt = RunContext(tmp_path)
    states = iter([False, True])  # offline at first check, back on the next poll
    rt.net = NetGuard(max_wait_minutes=1, check=lambda: next(states), poll_seconds=0)
    col = Boards(settings)
    col.runtime = rt
    tries = {"n": 0}

    def flaky(t):
        tries["n"] += 1
        if tries["n"] == 1:
            raise httpx.ConnectError("down")
        return [Job(company="Co", role="Data Analyst", source="boards", job_url=f"https://x/{t}")]

    jobs, warns = col.each_target(["a"], flaky, workers=1)
    assert len(jobs) == 1 and not warns and rt.net.waits == 1


def test_connection_that_never_returns_is_not_blamed_on_the_board(settings, tmp_path):
    rt = RunContext(tmp_path)
    rt.net = NetGuard(max_wait_minutes=0, check=lambda: False, poll_seconds=0)
    col = Boards(settings)
    col.runtime = rt

    def down(t):
        raise httpx.ConnectError("down")

    jobs, warns = col.each_target(["a", "b"], down, workers=1)
    assert jobs == [] and rt.net.offline and all("no internet" in w for w in warns)
    assert rt.health.rows == {}           # no failure recorded against the employers
    assert rt.checkpoint.done == {}       # nothing saved, so the next run fetches them


def test_gone_board_is_skipped_then_retried_weekly(tmp_path):
    h = TargetHealth(tmp_path / "h.json")
    d0 = date(2026, 10, 1)
    for i in range(5):
        h.record("workday", "acme", 0, "HTTP 404", gone=True, today=d0 + timedelta(days=i))
    last = d0 + timedelta(days=4)
    assert h.should_skip("workday", "acme", today=last + timedelta(days=1))
    assert not h.should_skip("workday", "acme", today=last + timedelta(days=7))
    att = h.attention(today=last)
    assert att and "failing 5 days" in att[0]["why"]
    h.record("workday", "acme", 3, today=last + timedelta(days=7))
    assert not h.should_skip("workday", "acme", today=last + timedelta(days=8))
    # Two failures on the same day count once.
    h.record("lever", "beta", 0, "HTTP 500", today=d0)
    h.record("lever", "beta", 0, "HTTP 500", today=d0)
    assert h.rows["lever|beta"]["fail_days"] == 1


def test_empty_for_weeks_is_flagged(tmp_path):
    h = TargetHealth(tmp_path / "h.json")
    d0 = date(2026, 9, 1)
    h.record("careers_pages", "Acme=https://acme/careers", 0, today=d0)
    h.record("careers_pages", "Acme=https://acme/careers", 0, today=d0 + timedelta(days=20))
    att = h.attention(today=d0 + timedelta(days=20))
    assert att and "no jobs at all for 20 days" in att[0]["why"]


def test_unchanged_careers_page_reuses_job_details(settings, tmp_path):
    page = ('<html><a href="/careers/jobs/101">Business Analyst</a>'
            '<a href="/careers/jobs/102">Data Analyst</a></html>')
    hits = []

    def handler(req):
        hits.append(req.url.path)
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="")
        if req.url.path == "/careers":
            return httpx.Response(200, text=page)
        return httpx.Response(200, text="<p>Location Pune. SQL and Excel.</p>" + "x" * 50)

    import collectors.careers as cmod

    cmod._robots.clear()  # other tests read the same made-up site
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    col = CareersPagesCollector(settings)
    col.runtime = RunContext(tmp_path)
    jobs, _ = col.fetch_company(client, "Acme", "https://acme.example/careers")
    assert len(jobs) == 2 and hits.count("/careers/jobs/101") == 1
    col.runtime.save()
    cmod._robots.clear()
    hits.clear()
    col.runtime = RunContext(tmp_path)  # next day: cache read back from disk
    jobs2, _ = col.fetch_company(client, "Acme", "https://acme.example/careers")
    assert len(jobs2) == 2 and "SQL" in jobs2[0].description
    assert hits == ["/careers"]  # robots.txt and both job pages came from the cache


def test_cache_entries_expire(tmp_path):
    c = HttpCache(tmp_path / "c.json")
    c.data["details"]["old"] = {"desc": "x", "day": "2020-01-01"}
    c.put("details", "new", {"desc": "y"})
    c.save()
    c2 = HttpCache(tmp_path / "c.json")
    assert "old" not in c2.data["details"] and "new" in c2.data["details"]


def test_keep_awake_is_harmless():
    with keep_awake() as ok:
        assert ok in (True, False)


# -- other job systems --------------------------------------------------------------------

def test_oracle_reader_keeps_india_postings(settings):
    settings.workday_terms = ["analyst"]
    listing = {"items": [{"requisitionList": [
        {"Id": "1", "Title": "Business Analyst", "PostedDate": "2026-10-20", "PrimaryLocationCountry": "IN",
         "PrimaryLocation": "Gurgaon, Haryana, India", "secondaryLocations": []},
        {"Id": "2", "Title": "Analyst", "PostedDate": "2026-10-20", "PrimaryLocationCountry": "US",
         "PrimaryLocation": "New York, NY", "secondaryLocations": []},
    ]}]}

    def handler(req):
        if "Details" in req.url.path:
            return httpx.Response(200, json={"items": [{"ExternalDescriptionStr": "<p>SQL, Power BI</p>"}]})
        return httpx.Response(200, json=listing)

    col = OtherSystemsCollector(settings)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    jobs = col.fetch_entry(client, "KPMG=oracle:https://ejgk.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_3")
    assert [j.role for j in jobs] == ["Business Analyst"]
    j = jobs[0]
    assert j.company == "KPMG" and j.source == "other_systems" and j.posted_at == "2026-10-20" and j.posted_verified
    assert j.job_url.endswith("/sites/CX_3/job/1") and "Power BI" in j.description
    assert "Oracle Recruiting" in j.original_source


def test_workable_and_zoho_readers(settings):
    zoho_html = ('<input type="hidden" value="[{&#34;id&#34;:&#34;9&#34;,&#34;Posting_Title&#34;:&#34;Data Analyst&#34;,'
                 '&#34;City&#34;:&#34;Pune&#34;,&#34;Country&#34;:&#34;India&#34;,&#34;Date_Opened&#34;:&#34;2026-10-01&#34;,'
                 '&#34;Publish&#34;:true}]">')

    def handler(req):
        if "workable" in req.url.host:
            return httpx.Response(200, json={"results": [{"title": "Business Analyst", "shortcode": "AB12",
                                                          "location": {"city": "Pune", "country": "India"},
                                                          "published": "2026-10-10T00:00:00Z"}]})
        return httpx.Response(200, text=zoho_html)

    col = OtherSystemsCollector(settings)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    w = col.fetch_entry(client, "Blue Altair=workable:blue-altair")
    assert w[0].job_url == "https://apply.workable.com/blue-altair/j/AB12/" and "Pune" in w[0].location
    z = col.fetch_entry(client, "Innofied=zoho:https://innofied.zohorecruit.in/jobs/Careers")
    assert z[0].role == "Data Analyst" and z[0].location == "Pune, India" and z[0].posted_at == "2026-10-01"


def test_other_system_jobs_listed_today_are_open():
    j = Job(company="KPMG", role="Analyst", source="other_systems", job_url="https://x/job/1",
            original_source="KPMG job system (Oracle Recruiting)")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    status, evidence, calls = verify_one(j, client, {j.job_id})
    assert status == "open" and "Oracle Recruiting" in evidence and calls == 0
    status, _, _ = verify_one(j, client, set())
    assert status == "uncertain"


def test_smartrecruiters_postings_are_now_checked():
    j = Job(company="Visa", role="Analyst", source="smartrecruiters", job_url="https://jobs.smartrecruiters.com/Visa/7443")
    gone = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert verify_one(j, gone)[0] == "closed"
    live = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"active": True})))
    assert verify_one(j, live)[0] == "open"


def test_report_lists_sources_needing_attention(tmp_path):
    from core.report import render_markdown

    notes = {"attention": [{"collector": "workday", "target": "Acme=https://acme.wd3.myworkdayjobs.com/x",
                            "why": "failing 4 days in a row (HTTP 404)", "last_ok": "2026-10-01"}],
             "resumed": 12, "cache_hits": {"pages": 300, "details": 40}, "net_waits": 1, "skipped": [],
             "list_age_days": 45}
    md = render_markdown({}, RunResult(), [], notes=notes)
    assert "needing attention" in md and "failing 4 days" in md
    assert "12 company boards" in md and "300 careers pages" in md and "refresh-companies" in md
