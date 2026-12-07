"""Full job text for short listings from the other job systems (offline)."""

import json

import httpx

from collectors.other_systems import detail_text, fill_thin_descriptions, needs_detail
from core.models import Job

ZOHO_URL = "https://acme.zohorecruit.in/jobs/Careers/123/Data-Analyst?source=CareerSite"
LD_URL = "https://careers.acme.com/global/en/job/JR1/Data-Analyst"


def _client(pages: dict[str, str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        for key, body in pages.items():
            if url.startswith(key.split("?")[0]):
                return httpx.Response(200, text=body)
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_zoho_escaped_script_data_is_read():
    body = ('<script>var x = "\\x22Job_Description\\x22:\\x22<b>Experience : Min. 3yrs<br\\/>'
            'SQL and Tableau reporting for clients.</b>\\x22,\\x22City\\x22:\\x22Chennai\\x22";</script>')
    with _client({ZOHO_URL: body}) as c:
        text = detail_text(c, ZOHO_URL)
    assert "Min. 3yrs" in text and "<b>" not in text


def test_jsonld_description_and_footer_trim():
    desc = "We need 0-2 years of experience in SQL and Power BI. " * 12
    ld = {"@type": "JobPosting", "title": "Data Analyst", "description": f"<p>{desc}</p>"}
    body = (f"<html><script type='application/ld+json'>{json.dumps(ld)}</script>"
            f"<div>{desc} Similar jobs: Senior Analyst 8+ years</div></html>")
    with _client({LD_URL: body}) as c:
        text = detail_text(c, LD_URL)
    assert text.startswith("We need 0-2 years") and "8+ years" not in text


def test_fill_replaces_short_text_only():
    desc = "Bachelor's degree with 3-5 years of experience in reporting. " * 10
    ld = {"@type": "JobPosting", "title": "Data Analyst", "description": desc}
    body = f"<script type='application/ld+json'>{json.dumps(ld)}</script>"
    short = Job(company="Acme", role="Data Analyst", source="other_systems", job_url=LD_URL,
                description="Data Analyst. Pune.", location="Pune, India")
    long = Job(company="Acme", role="BI Analyst", source="other_systems", job_url=LD_URL + "2",
               description="x" * 500, location="Pune, India")
    assert needs_detail(short) and not needs_detail(long)
    with _client({LD_URL: body}) as c:
        changed = fill_thin_descriptions([short, long], c)
    assert changed == [short]
    assert "3-5 years" in short.description and long.description == "x" * 500
