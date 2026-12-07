"""The HN parser must classify header segments, not trust their position."""

import httpx

from collectors.hackernews import HackerNewsCollector, classify_segment, parse_header


def _parse(head: str, body: str = "We are hiring data people. " * 5):
    col = HackerNewsCollector(settings=None)
    return col._parse_comment(f"{head}<p>{body}", "123", 1_700_000_000)


def test_lateral_location_is_not_the_role():
    # Real bad output was: company="Lateral", role="Berlin, Germany", location="Onsite"
    job = _parse("Lateral | Berlin, Germany | Onsite")
    assert job.company == "Lateral"
    assert job.location.startswith("Berlin, Germany")
    assert job.role == "See posting"          # no role was stated, none invented
    assert "Onsite" not in job.role


def test_roblox_location_and_employment_type():
    # Real bad output was: company="Roblox", role="San Mateo, CA", location="Full Time"
    job = _parse("Roblox | San Mateo, CA | Full Time")
    assert job.company == "Roblox"
    assert job.location == "San Mateo, CA"
    assert job.role == "See posting"
    assert "Full Time" not in job.location


def test_role_found_wherever_it_sits():
    company, role, location, extras = parse_header(
        "Acme | Remote (US) | Senior Data Engineer | $150k-$180k | Full-time"
    )
    assert company == "Acme"
    assert role == "Senior Data Engineer"
    assert "Remote" in location
    assert any("$150k" in e for e in extras)


def test_conventional_order_still_works():
    company, role, location, _ = parse_header("Stripe | Data Analyst | Bengaluru, India | Hybrid")
    assert (company, role) == ("Stripe", "Data Analyst")
    assert location.startswith("Bengaluru, India")


def test_segment_kinds():
    assert classify_segment("Onsite") == "mode"
    assert classify_segment("Onsite (currently temporarily remote)") == "mode"
    assert classify_segment("Full Time") == "employment"
    assert classify_segment("Full-Time") == "employment"
    assert classify_segment("Berlin, Germany") == "location"
    assert classify_segment("San Mateo, CA") == "location"
    assert classify_segment("Backend Engineer") == "role"
    assert classify_segment("jobs@acme.com") == "email"
    assert classify_segment("$120k - $160k") == "salary"


def test_header_is_first_paragraph_not_whole_post():
    long_body = "Lots of text about the company and its mission. " * 20
    job = _parse("Lateral | Berlin, Germany | Onsite", long_body)
    assert "mission" not in job.location


def test_latest_thread_uses_date_sorted_search():
    """The relevance-ranked endpoint returned a 2020 thread. The collector
    must call search_by_date and pick the newest who-is-hiring story."""
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, json={"hits": [
            {"title": "Ask HN: Who is hiring? (October 2026)", "objectID": "999", "created_at_i": 1_790_000_000},
            {"title": "Ask HN: Who wants to be hired? (October 2026)", "objectID": "998", "created_at_i": 1_790_000_100},
            {"title": "Ask HN: Who is hiring? (March 2020)", "objectID": "22665398", "created_at_i": 1_585_000_000},
        ]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tid = HackerNewsCollector(settings=None)._latest_thread_id(client)
    assert tid == 999
    assert "search_by_date" in calls[0]
