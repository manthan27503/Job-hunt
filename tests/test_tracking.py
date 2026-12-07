"""Persistent job tracking: history, statuses and the 'new vs already shown' split."""

import csv

from core.clock import ist_date
from core.models import FIELDNAMES, Job
from core.report import split_sections
from storage.csv_store import CsvStore


def test_round_trip_keeps_new_fields(tmp_path):
    store = CsvStore(tmp_path / "jobs.csv")
    j = Job(company="Okta", role="Data Analyst", source="greenhouse", job_url="https://g/1",
            verification="open", verified_at="2026-10-22 15:04 IST", posted_verified=True,
            role_relevance=100, eligibility="eligible", req_id="R-9", status="APPLIED")
    store.save({j.job_id: j})
    back = store.load()[j.job_id]
    assert back.verification == "open" and back.posted_verified is True
    assert back.role_relevance == 100 and back.status == "APPLIED" and back.req_id == "R-9"


def test_old_csv_without_new_columns_still_loads(tmp_path):
    path = tmp_path / "jobs.csv"
    old_cols = ["company", "role", "source", "job_url", "job_id", "score", "decision", "status", "notes"]
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=old_cols)
        w.writeheader()
        w.writerow({"company": "T1D", "role": "Junior Analyst", "source": "hackernews", "job_url": "u",
                    "job_id": "abc123", "score": "51", "decision": "APPLY_LATER", "status": "SCORED", "notes": ""})
    jobs = CsvStore(path).load()
    assert jobs["abc123"].score == 51 and jobs["abc123"].verification == ""
    CsvStore(path).save(jobs)  # rewrites with the full header
    header = path.read_text(encoding="utf-8").splitlines()[0].split(",")
    assert header == FIELDNAMES


def test_upsert_keeps_your_status_and_verified_date(tmp_path):
    store = CsvStore(tmp_path / "jobs.csv")
    j = Job(company="M", role="Analyst", source="workday", job_url="https://w/1",
            posted_at="2026-10-20", posted_verified=True, status="APPLIED", description="full text " * 50)
    store.save({j.job_id: j})
    again = Job(company="M", role="Analyst", source="workday", job_url="https://w/1",
                posted_at="2026-09-22", posted_verified=False, description="thin")
    jobs, new, dupes = store.upsert([again])
    kept = jobs[j.job_id]
    assert (new, dupes) == (0, 1)
    assert kept.status == "APPLIED"
    assert kept.posted_at == "2026-10-20" and kept.posted_verified
    assert kept.description.startswith("full text")


def test_closed_job_that_reappears_is_rechecked_not_assumed_open(tmp_path):
    store = CsvStore(tmp_path / "jobs.csv")
    j = Job(company="M", role="Analyst", source="greenhouse", job_url="https://g/1", verification="closed", closed_at="x")
    store.save({j.job_id: j})
    jobs, _, _ = store.upsert([Job(company="M", role="Analyst", source="greenhouse", job_url="https://g/1")])
    assert jobs[j.job_id].verification == "" and "reappeared" in jobs[j.job_id].notes


def _main(**kw):
    base = dict(company="A", role="Data Analyst", source="workday", verification="open",
                decision="APPLY", eligibility="eligible", score=80, location="Pune, India")
    base.update(kw)
    return Job(job_url=f"https://x/{kw.get('company', 'A')}{kw.get('role', '')}", **base)


def test_report_splits_new_from_already_shown():
    today = ist_date()
    fresh = _main(company="Fresh")
    shown_today = _main(company="Today", reported_at=today)
    shown_before = _main(company="Before", reported_at="2026-01-01")
    applied = _main(company="Applied", status="APPLIED")
    dup = _main(company="Dup", dup_of="x")
    unverified = _main(company="Agg", source="jooble", verification="uncertain")
    ineligible = _main(company="Senior", eligibility="ineligible")
    # Verified open, but the location cannot be confirmed as India. With the
    # fix this is no longer counted as "employer could not verify the vacancy":
    # vacancy confirmation and India/location eligibility are separate questions,
    # so it is excluded from the uncertain section.
    unplaced = _main(company="Unplaced", eligibility="stretch", location="Some Tower 7")
    jobs = {j.job_id: j for j in (fresh, shown_today, shown_before, applied, dup, unverified, ineligible, unplaced)}
    new, earlier, uncertain = split_sections(jobs, today)
    assert {j.company for j in new} == {"Fresh", "Today"}
    assert {j.company for j in earlier} == {"Before"}
    assert {j.company for j in uncertain} == {"Agg"}


def test_html_report_opens_links_in_new_tab_and_shows_every_row(tmp_path):
    from core.models import RunResult
    from core.report import render_html, render_markdown

    draft = tmp_path / "070-co-data-analyst.md"
    draft.write_text("## Note\nhello", encoding="utf-8")
    earlier = [_main(company=f"Old{i}", reported_at="2026-01-01", score=60 + i % 30) for i in range(45)]
    earlier[0].draft_path = str(draft)
    unc = [_main(company=f"Unc{i}", source="jooble", verification="uncertain",
                 verify_evidence="could not re-check today (Workday check failed (HTTP 403))") for i in range(35)]
    jobs = {j.job_id: j for j in earlier + unc}
    result = RunResult(errors=[f"problem {i}" for i in range(45)])

    page = render_html(jobs, result, [])
    assert "<base target='_blank'>" in page.split("</head>")[0]
    for j in earlier:  # no job is cut off; each has a full card
        assert f"<div class='card' data-id='{j.job_id}'" in page
    for j in unc:
        assert f"<code>{j.job_id[:8]}</code>" in page
    assert page.count("<div class='card' data-id=") == len(earlier)
    assert "<summary>Email or cover-note draft</summary><pre>hello</pre>" in page
    assert "HTTP 403" in page
    assert "5 more in logs" in page

    md = render_markdown(jobs, result, [])
    assert all(j.job_id[:8] in md for j in earlier + unc)
    assert md.count("- **Match score:**") == len(earlier)
    assert "```text\nhello\n```" in md
    assert "5 more in logs" in md


def test_a_job_that_stays_open_does_not_lose_recency_points():
    """Seen live: 15 of 254 recommended jobs fell out of the report within
    10 days only because their posting date got older while still open."""
    from datetime import timedelta

    from core.clock import now_utc
    from intelligence.rules import W_RECENCY, _recency_note, _recency_points

    def ago(days):
        return (now_utc() - timedelta(days=days)).isoformat(timespec="seconds")

    # Found 2 days after posting, still listed 28 days later: full points.
    kept = _main(posted_at=ago(30), first_seen=ago(28))
    assert _recency_points(kept) == W_RECENCY
    assert "found within a week of posting" in _recency_note(kept)
    # Found today but already 30 days old: still marked down as before.
    late = _main(posted_at=ago(30))
    assert _recency_points(late) == round(W_RECENCY * 0.25)
    # No posting date: unchanged.
    assert _recency_points(_main(first_seen=ago(20))) == round(W_RECENCY * 0.5)


def test_still_open_jobs_get_the_same_card_as_new_ones():
    """Asked 2026-10-29: earlier jobs were one table row each, with far less
    detail than new jobs. They now get the full card, plus the day first shown."""
    from core.models import RunResult
    from core.report import CARRY_NOTE, render_html, render_markdown

    new = _main(company="New", reason="new reason")
    old = _main(company="Old", reported_at="2026-01-01", reason="old reason", missing_skills="Tableau",
                verify_evidence="Workday reports canApply=true", verified_at="2026-10-29 14:31 IST")
    jobs = {j.job_id: j for j in (new, old)}
    md = render_markdown(jobs, RunResult(), [])
    earlier_part = md.split("## Still open from earlier", 1)[1].split("## Uncertain", 1)[0]
    assert CARRY_NOTE in earlier_part
    assert "### 2. Old: Data Analyst" in earlier_part  # numbering carries on after the new jobs
    for label in ("Apply", "Your status", "Match score", "Eligibility", "Location", "Experience asked", "Pay", "Posted",
                  "Why it matches", "Missing requirements or risks", "HR contact", "Verification", "Mark it"):
        assert f"- **{label}:**" in earlier_part
    assert "- **First shown in a report:** 2026-01-01 (" in earlier_part
    assert "old reason" in earlier_part and "Tableau" in earlier_part and "canApply=true" in earlier_part
    assert "First shown" not in md.split("## Still open from earlier", 1)[0]  # new jobs unchanged

    page = render_html(jobs, RunResult(), [])
    earlier_html = page.split("<h2 id='still-open-from-earlier'>Still open from earlier</h2>", 1)[1].split("<h2 id='uncertain'>", 1)[0]
    assert "<h3>2. Old: Data Analyst</h3><div class='mark'" in earlier_html
    assert "<dt>First shown in a report</dt><dd>2026-01-01 (" in earlier_html
    assert "<dt>Why it matches</dt><dd>old reason</dd>" in earlier_html


def test_new_jobs_get_pdfs_and_drafts_before_older_ones():
    from core.engine import new_first

    older_high = _main(company="Old", score=95, reported_at="2026-01-01")
    new_low = _main(company="New", score=70)
    today_mid = _main(company="Today", score=80, reported_at=ist_date())
    order = sorted([older_high, new_low, today_mid], key=new_first)
    assert [j.company for j in order] == ["Today", "New", "Old"]
