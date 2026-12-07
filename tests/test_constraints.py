"""Standing rules for this codebase, checked on every test run.

* no email sending code (drafts only)
* no email guessing, no Hunter.io / Clearbit style finders
* no LinkedIn or Naukri scraping
* Predis.ai stays blocked
* no em or en dashes in user-facing text the agent writes
"""

import re
from pathlib import Path

from dotenv import dotenv_values

from collectors import available
from enrichment.blocklist import Blocklist

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIRS = ["collectors", "core", "enrichment", "intelligence", "observability", "outreach", "resume", "storage"]


def _sources():
    files = [ROOT / "cli.py", ROOT / "config.py"]
    for d in SOURCE_DIRS:
        files += list((ROOT / d).glob("*.py"))
    return files


def test_no_email_sending_code():
    for f in _sources():
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import smtplib|from smtplib)", text, re.M), f
        assert ".sendmail(" not in text and "send_message(" not in text, f


def test_no_email_guessing_or_finder_services():
    for f in _sources():
        low = f.read_text(encoding="utf-8").lower()
        for banned in ("hunter.io", "clearbit", "snov.io", "apollo.io", "rocketreach", "first.last@", "{first}.{last}"):
            if banned in low:
                # Only allowed inside the docstring that explains why it is not done.
                assert f.name == "contacts.py" and banned == "first.last@", (f, banned)


def test_no_linkedin_or_naukri_collectors():
    names = " ".join(available()).lower()
    assert "linkedin" not in names and "naukri" not in names
    for f in (ROOT / "collectors").glob("*.py"):
        low = f.read_text(encoding="utf-8").lower()
        assert "linkedin.com/jobs" not in low and "naukri.com/" not in low, f


def test_linkedin_and_naukri_pages_are_never_fetched():
    # Their links may appear inside GitHub sheets; every HTTP client refuses them.
    import pytest

    from collectors.base import BlockedHostError, make_client

    with make_client() as c:
        for url in ("https://www.linkedin.com/jobs/view/1/", "https://in.linkedin.com/jobs/view/x-1",
                    "https://www.naukri.com/job-listings-x-123456789"):
            with pytest.raises(BlockedHostError):
                c.get(url)


def test_no_mailbox_reading():
    # You read LinkedIn and Naukri alert emails yourself; the agent does not.
    for f in _sources():
        text = f.read_text(encoding="utf-8")
        assert not re.search(r"^\s*(import (imaplib|poplib)|from (imaplib|poplib))", text, re.M), f


def test_predis_is_blocked_in_env_and_by_the_blocklist():
    env = dotenv_values(ROOT / ".env", encoding="utf-8-sig")
    blocked = [b.strip() for b in (env.get("BLOCKED_COMPANIES") or "").split(",")]
    assert any(b.lower().startswith("predis") for b in blocked)
    bl = Blocklist(blocked)
    for name in ("Predis.ai", "Predis AI Pvt Ltd", "predis-ai", "PREDIS"):
        assert bl.blocks(name), name
    assert not bl.blocks("Predictive Labs")


def test_env_is_plain_utf8_without_bom_and_parses():
    raw = (ROOT / ".env").read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    raw.decode("utf-8")
    env = dotenv_values(ROOT / ".env")
    assert env.get("ENABLED_COLLECTORS") == (
        "greenhouse,lever,ashby,workday,smartrecruiters,other_systems,careers_pages,github_sheets,jooble")


def test_bom_tolerant_loading(tmp_path):
    p = tmp_path / ".env"
    p.write_bytes(b"\xef\xbb\xbfYOUR_NAME=Test\nENABLED_COLLECTORS=jooble\n")
    env = dotenv_values(p, encoding="utf-8-sig")
    assert env["YOUR_NAME"] == "Test"


def test_drafts_never_contain_long_dashes(settings):
    from core.models import Job
    from outreach.drafts import draft_for

    job = Job(company="Deutsche Bank", role="Branch Operations Analyst – NCT", source="workday",
              job_url="https://db.wd3.myworkdayjobs.com/x", location="Pune, India",
              matched_skills="SQL, Excel", description="SQL — Excel")
    path = draft_for(job, settings, llm=None)
    text = path.read_text(encoding="utf-8")
    assert "–" not in text and "—" not in text


def test_no_long_dashes_in_generated_text_sources():
    # Templates in these modules end up in drafts and reports.
    for rel in ("outreach/composer.py", "outreach/drafts.py", "core/report.py", "resume/tailor.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        body = re.sub(r"_DASHES = re\.compile\(.*?\)", "", text)
        assert "—" not in body and "–" not in body, rel
