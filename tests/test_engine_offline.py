"""Whole pipeline, offline: fake sources, mocked employer APIs, temp folders."""

import httpx
import pytest

import core.engine as engine_mod
from core.models import Job, SourceResult
from core.engine import Engine

DESC = ("You will build SQL queries, Power BI dashboards and Excel KPI reporting for stakeholders. "
        "0-2 years of experience. Python is a plus.")


def wd(role, req, location="Pune, India"):
    return Job(company="Mastercard", role=role, source="workday", location=location, description=DESC,
               job_url=f"https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Pune/{role.replace(' ', '-')}_{req}",
               req_id=req, posted_at="2099-01-01")


class FakeCollector:
    def __init__(self, name, jobs=None, error=""):
        self.name, self._jobs, self._error = name, jobs or [], error

    def run(self, client):
        if self._error:
            return SourceResult(name=self.name, error=self._error, complete=False)
        return SourceResult(name=self.name, jobs=[Job(**{k: getattr(j, k) for k in ("company", "role", "source", "location", "description", "job_url", "req_id", "posted_at", "original_source")}) for j in self._jobs])


def _handler(request: httpx.Request) -> httpx.Response:
    url = str(request.url)
    if "/wday/cxs/" in url:
        return httpx.Response(200, json={"jobPostingInfo": {
            "canApply": True, "posted": True, "startDate": "2026-10-21", "location": "Pune, India",
            "jobDescription": DESC,
        }})
    return httpx.Response(404)


@pytest.fixture
def wired(settings, monkeypatch):
    collectors = [
        FakeCollector("workday", [
            wd("Associate Data Analyst", "R-1"),
            wd("Business Analyst", "R-2"),
            wd("Data Analyst", "R-3", location="New York, NY"),          # abroad: filtered
            wd("Payroll Analyst", "R-4"),                                 # off-target: filtered
        ]),
        FakeCollector("jooble", [
            Job(company="Predis.ai", role="Data Analyst", source="jooble", location="Pune, India",
                description=DESC, job_url="https://jooble.org/desc/1"),   # blocked employer
            Job(company="Mastercard", role="Associate Data Analyst", source="jooble", location="Pune, India",
                description=DESC, job_url="https://jooble.org/desc/2"),   # duplicate of R-1
            Job(company="NTT DATA", role="Data Analyst", source="jooble", location="Bengaluru, India",
                description=DESC, job_url="https://jooble.org/desc/3", original_source="careers-inc.nttdata.com"),
        ]),
        FakeCollector("greenhouse", error="RuntimeError: all boards failed: x (HTTP 404)"),
    ]
    monkeypatch.setattr(engine_mod, "build", lambda s: collectors)
    monkeypatch.setattr(engine_mod, "make_client", lambda *a, **k: httpx.Client(transport=httpx.MockTransport(_handler)))
    return settings


def test_full_run(wired):
    s = wired
    result = Engine(s).run()
    jobs = Engine(s).all_jobs()
    by_role = {(j.source, j.role): j for j in jobs.values()}

    # A failed source is reported, the others' results are kept.
    assert any("greenhouse" in e for e in result.errors)
    assert ("workday", "Associate Data Analyst") in by_role

    # Blocked employer never stored. Abroad and off-target titles filtered.
    assert not any(j.company.lower().startswith("predis") for j in jobs.values())
    assert result.blocked == 1
    assert ("workday", "Payroll Analyst") not in by_role
    assert ("workday", "Data Analyst") not in by_role
    assert result.filtered_out == 2

    # Verified with the employer, deduplicated across sources.
    ada = by_role[("workday", "Associate Data Analyst")]
    assert ada.verification == "open" and ada.posted_verified and ada.verified_at.endswith("IST")
    assert by_role[("jooble", "Associate Data Analyst")].dup_of == ada.job_id
    assert by_role[("jooble", "Data Analyst")].verification == "uncertain"

    # Tailored PDF and draft for the verified match, recorded in the tracker.
    assert ada.decision in ("APPLY", "APPLY_LATER")
    assert ada.tailored_resume.endswith(".pdf")
    assert ada.resume_variant
    assert ada.draft_path
    assert result.pdfs_generated >= 1

    # Report written and lists it.
    md = (s.draft_dir / "REPORT-latest.md").read_text(encoding="utf-8")
    assert "Mastercard: Associate Data Analyst" in md
    assert ada.job_url in md
    assert "NTT DATA" in md  # in the uncertain section
    assert (s.draft_dir / "REPORT-latest.html").exists()
    assert ada.reported_at


def test_marked_job_leaves_the_report(wired):
    s = wired
    Engine(s).run()
    eng = Engine(s)
    jobs = eng.all_jobs()
    target = next(j for j in jobs.values() if j.role == "Associate Data Analyst" and j.source == "workday")
    target.status = "APPLIED"
    eng.csv.save(jobs)

    Engine(s).run()
    md = (s.draft_dir / "REPORT-latest.md").read_text(encoding="utf-8")
    assert "Mastercard: Associate Data Analyst" not in md
    assert Engine(s).all_jobs()[target.job_id].status == "APPLIED"


def test_remote_abroad_and_unread_generic_titles_reach_the_report(settings, monkeypatch):
    # Seen 2026-10-24: "Remote - US" jobs were dropped as abroad, and Workday
    # rows like "Process Analyst" with no text were dropped as off-target unread.
    remote = wd("Data Analyst", "R-7", location="Remote - US")
    thin = wd("Process Analyst", "R-8", location="3 Locations")
    thin.description = ""

    def handler(request):
        url = str(request.url)
        if "/wday/cxs/" in url:
            loc = "Remote - US" if "R-7" in url else "Pune, India"
            return httpx.Response(200, json={"jobPostingInfo": {
                "canApply": True, "posted": True, "startDate": "2026-10-21", "location": loc,
                "jobDescription": DESC}})
        return httpx.Response(404)

    monkeypatch.setattr(engine_mod, "build", lambda s: [FakeCollector("workday", [remote, thin])])
    monkeypatch.setattr(engine_mod, "make_client", lambda *a, **k: httpx.Client(transport=httpx.MockTransport(handler)))
    result = Engine(settings).run()
    jobs = {j.role: j for j in Engine(settings).all_jobs().values()}
    assert result.filtered_out == 0
    assert jobs["Data Analyst"].verification == "open"
    assert "check that they hire from India" in jobs["Data Analyst"].risks
    pa = jobs["Process Analyst"]
    assert pa.verification == "open" and "Pune" in pa.location and pa.role_relevance == 40
    md = (settings.draft_dir / "REPORT-latest.md").read_text(encoding="utf-8")
    assert "Mastercard: Data Analyst" in md and "Remote - US" in md


def test_never_checked_jobs_are_verified_before_rechecks(settings):
    from core.engine import Engine as E

    eng = E.__new__(E)
    eng.s = settings
    old = Job(company="A", role="Data Analyst", source="workday", job_url="https://a.wd1.myworkdayjobs.com/x/job/1",
              score=90, role_relevance=100, eligibility="eligible", verification="open",
              verified_at="2026-01-01 10:00 IST", description=DESC)
    new = Job(company="B", role="Data Analyst", source="workday", job_url="https://b.wd1.myworkdayjobs.com/x/job/2",
              score=55, role_relevance=100, eligibility="eligible", description=DESC)
    unread_low = Job(company="C", role="Process Analyst", source="workday", job_url="https://c.wd1.myworkdayjobs.com/x/job/3",
                     score=20, role_relevance=30, eligibility="stretch", description="")
    order = eng.verification_candidates({j.job_id: j for j in (old, new, unread_low)})
    assert [j.company for j in order] == ["B", "C", "A"]


def test_every_report_job_gets_a_tailored_pdf(settings, monkeypatch, tmp_path):
    """Seen live: only 35 of 177 verified-open jobs and none of 84 uncertain
    ones had a tailored PDF, because a run made at most 12."""
    import logging
    from types import SimpleNamespace

    eng = Engine.__new__(Engine)
    eng.s = settings
    eng.s.tailor_resumes, eng.s.dry_run = True, False
    eng.bank = object()
    eng._library, eng._library_loaded = None, True
    eng.llm = SimpleNamespace(available=lambda: False)
    eng.log = logging.getLogger("test")
    eng.on_event = lambda *a, **k: None
    rec = SimpleNamespace(variant="v4", file="v4.pdf", confidence="high", score=80, why="fits", warnings=[])
    built: list[str] = []

    def fake_write(job, doc, out, rec=None, bank=None):
        built.append(job.company)
        path = tmp_path / f"{job.job_id}.pdf"
        path.write_bytes(b"%PDF-1.4")
        return path

    monkeypatch.setattr(engine_mod, "pick_resume", lambda job, bank, d: rec)
    monkeypatch.setattr(engine_mod, "tailor", lambda *a, **k: SimpleNamespace(jee_removed=False))
    monkeypatch.setattr(engine_mod, "write_resume", fake_write)

    def jobs():
        main = [Job(company=f"Open{i}", role="Data Analyst", source="workday", job_url=f"https://w/{i}",
                    verification="open", decision="APPLY", eligibility="eligible", location="Pune, India",
                    score=70 + i) for i in range(15)]
        unsure = Job(company="Unsure", role="Data Analyst", source="jooble", job_url="https://j/1",
                     verification="uncertain", decision="APPLY_LATER", eligibility="eligible",
                     location="Pune, India", score=99)
        weak = Job(company="Weak", role="Data Analyst", source="workday", job_url="https://w/x",
                   verification="open", decision="WATCH", eligibility="eligible", location="Pune, India")
        return {j.job_id: j for j in main + [unsure, weak]}

    eng.s.max_tailored_per_run = 0          # no cap: every job the report shows
    _, made = eng.match_resumes(jobs())
    assert made == 16 and "Unsure" in built and "Weak" not in built

    built.clear()
    eng.s.max_tailored_per_run = 3          # a cap still works; verified-open jobs go first
    _, made = eng.match_resumes(jobs())
    assert made == 3 and "Unsure" not in built


def test_second_run_does_not_duplicate_pdfs_or_drafts(wired):
    s = wired
    Engine(s).run()
    pdfs_1 = sorted(p.name for p in s.tailored_dir.glob("*.pdf"))
    r2 = Engine(s).run()
    pdfs_2 = sorted(p.name for p in s.tailored_dir.glob("*.pdf"))
    assert pdfs_1 == pdfs_2
    assert r2.pdfs_generated == 0 and r2.drafted == 0
