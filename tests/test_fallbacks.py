"""Tests for the trusted fallback links.

The rule these tests protect: a listing the agent could not confirm must
still lead to a search page on the employer's own site, and never to an
aggregator that lists other people's vacancies.
"""

import csv

from core.fallbacks import (
    FallbackResolver,
    build_fallback_url,
    is_blocked_host,
    needs_fallback,
    resolve_employer_target,
)
from core.models import Job


def _write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def test_aggregators_are_never_a_fallback_domain():
    assert is_blocked_host("linkedin.com")
    assert is_blocked_host("www.naukri.com")
    assert is_blocked_host("jooble.org")
    assert not is_blocked_host("accenture.com")
    assert not is_blocked_host("pwc.wd3.myworkdayjobs.com")


def test_workday_link_becomes_a_workday_search():
    job = Job(company="Accenture", role="Data Analyst",
              job_url="https://accenture.wd103.myworkdayjobs.com/en-US/AccentureCareers/job/Bengaluru")
    settings = type("S", (), {"workday_boards": [], "company_domains": {}})()
    target = resolve_employer_target(job, settings)
    assert target is not None
    assert target.kind == "workday"
    assert target.board == "AccentureCareers"
    url = build_fallback_url(job, settings, target)
    assert url.startswith("https://accenture.wd103.myworkdayjobs.com/AccentureCareers?q=")
    assert "Data+Analyst" in url


def test_company_domains_setting_is_used_for_a_generic_domain(settings):
    settings.company_domains = {"deloitte": "deloitte.com"}
    job = Job(company="Deloitte", role="Business Analyst", job_url="https://naukri.com/job/x")
    resolver = FallbackResolver(settings, llm=None)
    url = resolver.apply(job)
    assert url.startswith("https://www.bing.com/search?q=")
    assert "site%3Adeloitte.com" in url
    assert "Business+Analyst" in url
    assert job.fallback_note == "the domain in your COMPANY_DOMAINS list"


def test_priority_employer_feed_is_used(settings):
    _write_csv(settings.priority_employers_file, [{
        "Rank": "1", "Company": "Capco", "Agent feed": "greenhouse:capco",
        "Official website": "https://www.capco.com",
    }])
    job = Job(company="Capco", role="Data Analyst", job_url="https://linkedin.com/jobs/view/1")
    url = FallbackResolver(settings, llm=None).apply(job)
    assert url == "https://job-boards.greenhouse.io/capco?keyword=Data+Analyst"
    assert job.fallback_note == "the priority employer list"


def test_reference_company_feed_is_used(settings):
    _write_csv(settings.reference_companies_file, [{
        "Ref rank": "1", "Company": "Meesho", "Agent feed": "lever:meesho",
    }])
    job = Job(company="Meesho", role="Analyst", job_url="https://naukri.com/job/y")
    url = FallbackResolver(settings, llm=None).apply(job)
    assert url == "https://jobs.lever.co/meesho?query=Analyst"


def test_aggregator_links_never_produce_a_fallback(settings):
    settings.company_domains = {"naukri": "naukri.com"}
    job = Job(company="Naukri", role="Analyst", job_url="https://naukri.com/job/z")
    assert FallbackResolver(settings, llm=None).apply(job) == ""


def test_the_model_is_asked_only_as_a_last_resort(settings):
    class FakeLLM:
        def __init__(self):
            self.calls = 0

        def available(self):
            return True

        def generate_json(self, prompt, **kwargs):
            self.calls += 1
            return {"careers_url": "https://careers.acme.example/jobs",
                    "search_url": "https://careers.acme.example/jobs?q=Analyst"}

    llm = FakeLLM()
    job = Job(company="Acme", role="Analyst", job_url="https://linkedin.com/jobs/view/9")
    resolver = FallbackResolver(settings, llm=llm)
    url = resolver.apply(job)
    assert url == "https://careers.acme.example/jobs?q=Analyst"
    assert llm.calls == 1
    assert "unverified" in job.fallback_note


def test_the_model_is_not_asked_when_a_local_file_answers(settings):
    class FakeLLM:
        calls = 0

        def available(self):
            return True

        def generate_json(self, prompt, **kwargs):
            FakeLLM.calls += 1
            return {"careers_url": "https://wrong.example/"}

    settings.company_domains = {"acme": "acme.com"}
    job = Job(company="Acme", role="Analyst", job_url="https://linkedin.com/jobs/view/9")
    FallbackResolver(settings, llm=FakeLLM()).apply(job)
    assert FakeLLM.calls == 0


def test_the_model_budget_is_respected(settings):
    class FakeLLM:
        def available(self):
            return True

        def generate_json(self, prompt, **kwargs):
            return {"careers_url": "https://acme.example/careers"}

    settings.fallback_llm_max_calls = 1
    resolver = FallbackResolver(settings, llm=FakeLLM())
    first = Job(company="Acme One", role="Analyst", job_url="https://linkedin.com/jobs/view/1")
    second = Job(company="Acme Two", role="Analyst", job_url="https://linkedin.com/jobs/view/2")
    assert resolver.apply(first)
    assert resolver.apply(second) == ""
    assert resolver.calls == 1


def test_a_company_is_asked_only_once_per_run(settings):
    class FakeLLM:
        calls = 0

        def available(self):
            return True

        def generate_json(self, prompt, **kwargs):
            FakeLLM.calls += 1
            return {"careers_url": "https://acme.example/careers"}

    llm = FakeLLM()
    resolver = FallbackResolver(settings, llm=llm)
    resolver.apply(Job(company="Acme", role="Analyst", job_url="https://linkedin.com/jobs/view/1"))
    resolver.apply(Job(company="Acme", role="Data Analyst", job_url="https://linkedin.com/jobs/view/2"))
    assert llm.calls == 1


def test_a_model_suggested_aggregator_is_refused(settings):
    class FakeLLM:
        def available(self):
            return True

        def generate_json(self, prompt, **kwargs):
            return {"careers_url": "https://www.linkedin.com/company/acme"}

    job = Job(company="Acme", role="Analyst", job_url="https://linkedin.com/jobs/view/1")
    assert FallbackResolver(settings, llm=FakeLLM()).apply(job) == ""


def test_needs_fallback_only_for_unconfirmed_or_aggregated_listings():
    uncertain = Job(company="Acme", role="Analyst", job_url="https://linkedin.com/jobs/view/1",
                    verification="uncertain")
    assert needs_fallback(uncertain)

    aggregator = Job(company="Acme", role="Analyst", job_url="https://naukri.com/job/1",
                     verification="open")
    assert needs_fallback(aggregator)

    official = Job(company="Acme", role="Analyst",
                   job_url="https://acme.wd1.myworkdayjobs.com/careers/job/1", verification="open")
    assert not needs_fallback(official)

    closed = Job(company="Acme", role="Analyst", job_url="https://linkedin.com/jobs/view/1",
                 verification="closed")
    assert not needs_fallback(closed)
