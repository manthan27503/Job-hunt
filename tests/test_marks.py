"""Your status ticks in the HTML report (asked 2026-10-29): exactly four choices
per job, saved to jobs.csv through the local helper, never lost to a run."""

import json
import re
import threading
import urllib.error
import urllib.request

from core.marks import CHOICES, choice_of, make_server, record, replay, stamp, status_for, token
from core.models import Job
from core.report import referral_section, render_html, render_markdown, split_sections
from storage.csv_store import CsvStore


def _job(**kw):
    base = dict(company="A", role="Data Analyst", source="workday", verification="open",
                decision="APPLY", eligibility="eligible", score=80, location="Pune, India")
    base.update(kw)
    return Job(job_url=f"https://x/{base['company']}", **base)


def _page(jobs):
    from core.models import RunResult

    return render_html({j.job_id: j for j in jobs}, RunResult(), [], ticks_key="k")


def test_every_job_has_exactly_the_four_choices_and_starts_on_not_checked():
    new = _job(company="New")
    old = _job(company="Old", reported_at="2026-01-01")
    unc = _job(company="Unc", source="jooble", verification="uncertain")
    page = _page([new, old, unc])
    assert list(CHOICES.values()) == ["Not checked yet", "Applied", "Referral", "Not interested"]
    for j in (new, old, unc):
        radios = re.findall(rf"<input type='radio' name='m-{j.job_id}' value='(\w+)'( checked)?>", page)
        assert [v for v, _ in radios] == list(CHOICES)
        assert [v for v, c in radios if c] == ["unchecked"]
    assert page.count("type='radio'") == 3 * 4  # no other options anywhere


def test_referral_stays_in_the_report_applied_and_not_interested_leave():
    ref = _job(company="Ref", status="REFERRAL", reported_at="2026-01-01")
    app = _job(company="App", status="APPLIED")
    no = _job(company="No", status="NOT_RELEVANT")
    jobs = {j.job_id: j for j in (ref, app, no)}
    new, earlier, unc = split_sections(jobs)
    assert new + earlier + unc == []  # Referral has its own section
    assert [j.company for j in referral_section(jobs)] == ["Ref"]
    page = _page([ref])
    assert f"name='m-{ref.job_id}' value='referral' checked" in page
    assert "Referral: <b data-count='referral'>1</b>" in page
    from core.models import RunResult

    md = render_markdown({ref.job_id: ref}, RunResult(), [])
    assert "- **Your status:** Referral" in md and "referral 1" in md


def test_referral_jobs_get_their_own_section_with_full_cards():
    """Asked 2026-10-30: Referral jobs come back every run, with the same label,
    in their own section like the older jobs."""
    from core.models import RunResult

    new = _job(company="New")
    old = _job(company="Old", reported_at="2026-01-01")
    ref_open = _job(company="RefOpen", status="REFERRAL", reported_at="2026-01-01", score=60)
    ref_unc = _job(company="RefUnc", status="REFERRAL", source="jooble", verification="uncertain", score=90)
    ref_closed = _job(company="RefClosed", status="REFERRAL", verification="closed", decision="SKIP", score=95)
    jobs = {j.job_id: j for j in (new, old, ref_open, ref_unc, ref_closed)}
    assert [j.company for j in referral_section(jobs)] == ["RefOpen", "RefUnc", "RefClosed"]

    page = render_html(jobs, RunResult(), [], ticks_key="k")
    sec = page.split("<h2 id='waiting-for-referral'>Waiting for referral</h2>", 1)[1].split("<h2 id='still-open-from-earlier'>", 1)[0]
    for j in (ref_open, ref_unc, ref_closed):
        assert f"<div class='card' data-id='{j.job_id}' data-mark='referral'>" in sec
        assert f"name='m-{j.job_id}' value='referral' checked" in sec
        assert page.count(f"data-id='{j.job_id}'") == 1  # shown once, only here
    assert "employer has closed this job" in sec
    # Order on the page: new, referral, older.
    assert page.index("New today") < page.index("Waiting for referral") < page.index("Still open from earlier")
    assert "Referral: <b data-count='referral'>3</b>" in page
    assert "Not checked yet: <b data-count='unchecked'>2</b>" in page

    md = render_markdown(jobs, RunResult(), [])
    msec = md.split("## Waiting for referral", 1)[1].split("\n## ", 1)[0]
    assert msec.count("- **Your status:** Referral") == 3 and "RefClosed" in msec
    assert "### 2. RefOpen" in msec and "### 5. Old" in md  # numbering carries on

    page = render_html({new.job_id: new}, RunResult(), [], ticks_key="k")
    assert "None. Tick Referral on a job" in page


def test_a_run_does_not_overwrite_referral(settings):
    from intelligence.decider import decide

    j = _job(company="Ref", status="REFERRAL", description="SQL Excel Power BI dashboards")
    decide(j, settings)
    assert j.status == "REFERRAL"


def test_choice_and_status_map_both_ways():
    j = _job()
    for c in ("applied", "referral", "not_interested"):
        j.status = status_for(j, c)
        assert choice_of(j) == c
    j.status = status_for(j, "unchecked")
    assert j.status == "SCORED" and choice_of(j) == "unchecked"
    j.draft_path = "drafts/x.md"
    assert status_for(j, "unchecked") == "DRAFTED"


def _post(port, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mark", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "text/plain"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_helper_saves_ticks_to_the_record(settings):
    store = CsvStore(settings.data_dir / "jobs.csv")
    j = _job(status="SCORED")
    store.save({j.job_id: j})
    srv = make_server(settings, port=0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        key = token(settings.data_dir)
        assert _post(port, {"token": "wrong", "job_id": j.job_id, "choice": "applied"})[0] == 403
        assert _post(port, {"token": key, "job_id": j.job_id, "choice": "maybe"})[0] == 400
        assert _post(port, {"token": key, "job_id": "nope", "choice": "applied"})[0] == 404
        assert store.load()[j.job_id].status == "SCORED"  # nothing changed so far

        code, answer = _post(port, {"token": key, "job_id": j.job_id, "choice": "referral"})
        assert code == 200 and answer["status"] == "REFERRAL"
        assert store.load()[j.job_id].status == "REFERRAL"
        _post(port, {"token": key, "job_id": j.job_id, "choice": "applied"})
        assert store.load()[j.job_id].status == "APPLIED"
        _post(port, {"token": key, "job_id": j.job_id, "choice": "unchecked"})
        assert store.load()[j.job_id].status == "SCORED"
    finally:
        srv.shutdown()
        srv.server_close()
    log = (settings.data_dir / "report_marks.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(x)["status"] for x in log] == ["REFERRAL", "APPLIED", "SCORED"]
    applied = (settings.data_dir / "applications.jsonl").read_text(encoding="utf-8")
    assert "ticked in the report" in applied


def test_ticks_made_during_a_run_survive_its_save(settings):
    j = _job(status="SCORED")
    jobs = {j.job_id: j}
    import time

    record(settings.data_dir, j.job_id, "NOT_RELEVANT", "old tick, already in jobs.csv")
    time.sleep(1.1)
    loaded_at = stamp()
    time.sleep(1.1)
    record(settings.data_dir, j.job_id, "APPLIED", "ticked in the report")
    assert replay(jobs, settings.data_dir, loaded_at) == 1
    assert j.status == "APPLIED"


def test_filter_buttons_and_mark_script_work_in_browser(tmp_path):
    import pytest

    pytest.importorskip("playwright")
    from playwright.sync_api import sync_playwright

    new = _job(company="New")
    ref = _job(company="Ref", status="REFERRAL")
    unc = _job(company="Unc", source="jooble", verification="uncertain")
    html_path = tmp_path / "report.html"
    html_path.write_text(_page([new, ref, unc]), encoding="utf-8")

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(channel="msedge")
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Edge not available: {exc}")
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.goto(html_path.resolve().as_uri())
            assert errors == []

            def visible_ids():
                return page.evaluate(
                    "() => [...document.querySelectorAll('[data-id][data-mark]')]"
                    ".filter(el => !el.hidden).map(el => el.dataset.id)"
                )

            assert set(visible_ids()) == {new.job_id, ref.job_id, unc.job_id}
            page.locator("[data-show='referral']").click()
            assert visible_ids() == [ref.job_id]
            assert page.locator("[data-show='referral']").evaluate("b => b.classList.contains('on')")

            page.locator("[data-show='unchecked']").click()
            assert set(visible_ids()) == {new.job_id, unc.job_id}

            page.locator("[data-show='applied']").click()
            assert visible_ids() == []

            page.locator("[data-show='all']").click()
            assert set(visible_ids()) == {new.job_id, ref.job_id, unc.job_id}
        finally:
            browser.close()
