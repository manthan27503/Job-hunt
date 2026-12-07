"""Assisted applying: answers come only from facts.json and your own answers
file, nothing is guessed, and the agent never submits a form."""

import json
import queue
import threading
from pathlib import Path

import pytest

from applying.forms import (
    APPLIED,
    COULDNT,
    NEEDS_YOU,
    ApplicationLog,
    FormField,
    Profile,
    applied_groups,
    closed_reason,
    confirmed,
    form_url,
    load_answers,
    plan_form,
    queue as apply_queue,
    report_data,
    site_of,
)
from core.models import Job
from core.report import APPLIED_END, APPLIED_START, applied_html, refresh_applied

ROOT = Path(__file__).resolve().parents[1]
FACTS = ROOT / "resume" / "facts.json"


def _profile(tmp_path, answers=None) -> Profile:
    path = tmp_path / "apply_answers.json"
    if answers is not None:
        path.write_text(json.dumps({"answers": answers}), encoding="utf-8")
    return Profile.load(FACTS, path)


def _job(**kw) -> Job:
    base = dict(company="Acme", role="Data Analyst", job_url="https://job-boards.greenhouse.io/acme/jobs/1",
                location="Pune, India", verification="open", decision="APPLY", eligibility="eligible", score=70)
    base.update(kw)
    return Job(**base)


def test_sites_and_form_urls():
    assert site_of("https://job-boards.greenhouse.io/acme/jobs/1") == "greenhouse"
    assert site_of("https://boards.greenhouse.io/acme/jobs/1") == "greenhouse"
    assert site_of("https://stripe.com/jobs/search?gh_jid=8364868") == "greenhouse"
    assert site_of("https://jobs.elastic.co/jobs?gh_jid=8337068&gh_jid=8337068") == "greenhouse"
    assert site_of("https://jobs.lever.co/acme/abc") == "lever"
    assert site_of("https://jobs.ashbyhq.com/acme/abc") == "ashby"
    assert site_of("https://example.com/careers?ashby_jid=11111111-2222-3333-4444-555555555555") == "ashby"
    assert site_of("https://jobs.smartrecruiters.com/Acme/7440001") == "smartrecruiters"
    assert site_of("https://acme.wd3.myworkdayjobs.com/x") == ""
    assert site_of("https://www.linkedin.com/jobs/view/1") == ""
    assert form_url("https://stripe.com/jobs/search?gh_jid=8364868", "greenhouse") == "https://stripe.com/jobs/search?gh_jid=8364868"
    assert form_url("https://jobs.lever.co/acme/abc?lever-source=x", "lever") == "https://jobs.lever.co/acme/abc/apply"
    assert form_url("https://jobs.ashbyhq.com/acme/abc", "ashby") == "https://jobs.ashbyhq.com/acme/abc/application"
    assert form_url("https://example.com/careers?ashby_jid=11111111-2222-3333-4444-555555555555", "ashby") == "https://example.com/careers?ashby_jid=11111111-2222-3333-4444-555555555555"


def test_profile_comes_from_facts_only(tmp_path):
    p = _profile(tmp_path)
    facts = json.loads(FACTS.read_text(encoding="utf-8"))
    assert p.full == facts["identity"]["name"]
    assert p.email == facts["identity"]["email"]
    assert p.linkedin.startswith("https://") and "linkedin.com/in/" in p.linkedin
    assert p.grad_year == "2026" and p.school.startswith("Indian Institute of Technology")
    # First run writes an answers file with every answer empty.
    data = json.loads((tmp_path / "apply_answers.json").read_text(encoding="utf-8"))
    assert all(not a["answer"] for a in data["answers"]) and p.extra == []


def test_plan_fills_known_fields_and_leaves_the_rest(tmp_path):
    p = _profile(tmp_path)
    fields = [
        FormField("1", "text", "First Name *", "first_name", required=True),
        FormField("2", "text", "Last Name *", "last_name", required=True),
        FormField("3", "email", "Email *", "email", required=True),
        FormField("4", "tel", "Phone", "phone"),
        FormField("5", "file", "Resume/CV *", "resume", required=True),
        FormField("6", "text", "LinkedIn Profile", "q1"),
        FormField("7", "text", "Name of your university", "q2", required=True),
        FormField("8", "text", "What is your notice period? *", "q3", required=True),
        FormField("9", "select", "Gender", "q4", required=True, options=["Select", "Male", "Female"]),
        FormField("10", "checkbox", "I agree to the privacy policy *", "q5", required=True, options=["I agree"]),
        FormField("11", "text", "Website", "q6"),
        FormField("12", "text", "Preferred name", "q7"),
    ]
    plan = plan_form(fields, p, "C:/r.pdf")
    filled = {f.idx: v for f, v in plan.fill}
    assert filled["1"] == p.first and filled["2"] == p.last and filled["3"] == p.email
    assert filled["4"] == p.phone and filled["6"] == p.linkedin
    assert filled["7"] == p.school  # 'Name of your university' is not your full name
    assert [f.idx for f, _ in plan.upload] == ["5"]
    # Not in your files, demographic, an agreement: all left to you, never guessed.
    assert {f.idx for f in plan.left} == {"8", "9", "10"}
    assert "11" not in filled and "12" not in filled


def test_yes_no_and_long_questions_get_no_profile_answer(tmp_path):
    p = _profile(tmp_path)
    fields = [
        FormField("1", "combobox", "Are you currently subject to a Non-Compete with your current employer?",
                  required=True),
        FormField("2", "text", "Current company"),
        FormField("3", "combobox", "Country", required=True),
        FormField("4", "text", "Legal Address - City", required=True),
        FormField("5", "text", "Legal Address - Street Address 1", required=True),
        FormField("6", "combobox", "Degree"),
    ]
    plan = plan_form(fields, p, "")
    filled = {f.idx: v for f, v in plan.fill}
    assert "1" not in filled and filled["2"] == p.company
    assert filled["3"] == "India" and filled["4"] == "Pune"
    assert [f.idx for f in plan.left] == ["1", "5"]
    assert "Bachelor's Degree" in plan.alts["6"]


def test_your_own_answers_are_used(tmp_path):
    p = _profile(tmp_path, [
        {"question_contains": ["notice period"], "answer": "Immediate"},
        {"question_contains": ["authorized to work in india"], "answer": "Yes"},
        {"question_contains": ["expected ctc"], "answer": ""},  # empty: still yours to answer
    ])
    fields = [
        FormField("1", "text", "What is your notice period?", required=True),
        FormField("2", "radio", "Are you legally authorized to work in India?", required=True, options=["Yes", "No"]),
        FormField("3", "text", "Expected CTC", required=True),
    ]
    plan = plan_form(fields, p, "")
    assert {f.idx: v for f, v in plan.fill} == {"1": "Immediate", "2": "Yes"}
    assert [f.idx for f in plan.left] == ["3"]


def test_answers_depend_on_the_job(tmp_path):
    p = _profile(tmp_path, [
        {"question_contains": ["desired salary"], "answer": "13 LPA", "answer_remote": "11 LPA"},
        {"question_contains": ["authorized to work"], "answer": "Yes", "only_if_job_in_india": True},
        {"question_contains": ["sponsor"], "answer": "No", "only_if_job_in_india": True},
    ])
    fields = [
        FormField("1", "text", "What is your desired salary?", required=True),
        FormField("2", "combobox", "Are you authorized to work lawfully in the country for which you are applying?",
                  required=True),
        FormField("3", "select", "Will you now or in the future require us to sponsor a visa?", required=True,
                  options=["Select", "Yes", "No"]),
        FormField("4", "text", "Are you authorized to work in India?", required=True),
    ]
    pune = _job(location="Pune, Maharashtra, India")
    remote_in = _job(location="Remote, India", remote=True)
    remote_us = _job(location="Remote - United States", remote=True)
    got = lambda job: {f.idx: v for f, v in plan_form(fields, p, "", job=job).fill}  # noqa: E731
    assert got(pune) == {"1": "13 LPA", "2": "Yes", "3": "No", "4": "Yes"}
    assert got(remote_in)["1"] == "11 LPA" and got(remote_in)["2"] == "Yes"
    # A job abroad: work permit and sponsorship are left to you, unless the question names India.
    assert got(remote_us) == {"1": "11 LPA", "4": "Yes"}
    p.extra[0]["skip"] = ["month"]
    monthly = [FormField("1", "text", "What are your salary expectations? (gross monthly) desired salary", required=True)]
    assert plan_form(monthly, p, "", job=pune).fill == []


def test_choice_lists_and_filled_fields(tmp_path):
    p = _profile(tmp_path)
    fields = [
        FormField("1", "select", "Highest degree", options=["--", "High school", "Bachelor's Degree", "Master's Degree"]),
        FormField("2", "text", "Email", filled=True),
        FormField("3", "radio", "Can we text your phone?", required=True, options=["Yes", "No"]),
    ]
    plan = plan_form(fields, p, "")
    assert [(f.idx, v) for f, v in plan.fill] == [("1", "Bachelor's Degree")]
    assert [f.idx for f in plan.left] == ["3"]  # the phone number is not a yes/no answer


def test_pick_option_with_greenhouse_lists():
    """Option texts copied from a real Greenhouse form (2026-10-27)."""
    from applying.forms import pick_option

    phone_country = ["United States +1", "British Indian Ocean Territory +246", "India +91", "Indonesia +62",
                     "British Indian Ocean Territory+246", "India+91"]
    assert pick_option(phone_country, "India") == "India +91"
    assert pick_option(["India", "British Indian Ocean Territory", "Indonesia"], "India") == "India"
    assert pick_option(["Associate's Degree", "Bachelor's Degree", "Engineer's Degree"], "Bachelor's Degree") \
        == "Bachelor's Degree"
    assert pick_option(["Associate's Degree", "Bachelor's Degree", "Master's Degree"], "Degree") == ""  # ambiguous
    assert pick_option(["Engineering", "Engineering Management"], "Engineering") == "Engineering"
    assert pick_option(["Yes", "No"], "Yes") == "Yes"
    assert pick_option(["Bengaluru, Karnataka, India", "Pune, Maharashtra, India"], "Pune") \
        == "Pune, Maharashtra, India"


def test_confirmation_must_be_new():
    jd = "Great team. Thank you for applying! We review every application."
    assert not confirmed("https://jobs.lever.co/a/b/apply", jd, jd)
    assert confirmed("https://jobs.lever.co/a/b/thanks", "", "")
    assert confirmed("https://x/apply", "Your application has been submitted.", "Apply for this job")
    assert closed_reason(404, "") and closed_reason(403, "")
    assert "closed" in closed_reason(200, "Sorry, this job is no longer accepting applications")
    assert closed_reason(200, "Apply for this job") == ""


def test_queue_and_log(tmp_path):
    log = ApplicationLog(tmp_path / "applications.jsonl")
    good = _job()
    workday = _job(role="BA", job_url="https://acme.wd3.myworkdayjobs.com/x")
    unverified = _job(role="DA2", verification="uncertain")
    done = _job(role="DA3", status="APPLIED")
    refused = _job(role="DA4", job_url="https://jobs.lever.co/acme/z")
    jobs = {j.job_id: j for j in (good, workday, unverified, done, refused)}
    log.add(refused, COULDNT, "the site refused the browser (HTTP 403)")
    assert [j.job_id for j in apply_queue(jobs, log)] == [good.job_id]
    assert refused.job_id in [j.job_id for j in apply_queue(jobs, log, retry=True)]
    assert [j.job_id for j in apply_queue(jobs, log, only=refused.job_id[:8])] == [refused.job_id]

    log.add(good, NEEDS_YOU, "you skipped it", unanswered=["Expected CTC"])
    log.add(good, APPLIED, how="agent-filled, you submitted")
    log.add(good, NEEDS_YOU, "a later failed retry does not undo an application")
    good.status = "APPLIED"
    g = applied_groups(jobs, log)
    assert [r["job_id"] for r in g[APPLIED]] == [good.job_id, done.job_id]  # done: marked by hand, no log line
    assert [r["job_id"] for r in g[COULDNT]] == [refused.job_id]
    assert g[NEEDS_YOU] == []
    good.status = "SCORED"  # undone with mark --status SCORED
    assert good.job_id not in [r["job_id"] for r in applied_groups(jobs, log)[APPLIED]]

    # A job that previously had a non-applied attempt in the log but was later marked APPLIED
    # (e.g. via Chrome Agent or sibling reconciliation) must still appear under APPLIED.
    refused.status = "APPLIED"
    refused.notes = "Applied via Chrome Agent"
    g2 = applied_groups(jobs, log)
    assert any(r["job_id"] == refused.job_id for r in g2[APPLIED])
    assert refused.job_id not in [r["job_id"] for r in g2[COULDNT]]


def test_applied_tab_in_report_and_refresh(tmp_path):
    log = ApplicationLog(tmp_path / "a.jsonl")
    j = _job()
    log.add(j, APPLIED)
    j.status = "APPLIED"
    data = report_data({j.job_id: j}, log)
    page = applied_html(data)
    assert "Acme" in page and "id='tab-applied'" in page
    # A report written before the tab existed gets the tabs added once, then refreshed in place.
    old = tmp_path / "REPORT-latest.html"
    old.write_text("<html><head></head><body><h1>Job report</h1></body></html>", encoding="utf-8")
    (tmp_path / "REPORT-latest.md").write_text("# Job report\n", encoding="utf-8")
    refresh_applied(tmp_path, data)
    refresh_applied(tmp_path, data)
    html = old.read_text(encoding="utf-8")
    assert html.count(APPLIED_START) == 1 and html.count(APPLIED_END) == 1
    assert "id='tab-jobs'" in html and "<h1>Job report</h1>" in html
    md = (tmp_path / "REPORT-latest.md").read_text(encoding="utf-8")
    assert md.count("\n## Applied\n") == 1 and md.count(APPLIED_START) == 1 and "Acme" in md


def test_load_answers_ignores_empty(tmp_path):
    path = tmp_path / "a.json"
    path.write_text(json.dumps({"answers": [{"question_contains": "Notice Period", "answer": "30 days"},
                                            {"question_contains": ["x"], "answer": " "}]}), encoding="utf-8")
    assert load_answers(path) == [{"phrases": ["notice period"], "answer": "30 days"}]


def test_no_submit_code():
    """The browser part must never press Submit or Enter."""
    src = (ROOT / "applying" / "browser.py").read_text(encoding="utf-8")
    code = "\n".join(line for line in src.splitlines() if not line.strip().startswith("#"))
    assert "submit()" not in code and "requestSubmit" not in code
    assert 'press("Enter")' not in code and "press('Enter')" not in code
    assert "type=submit" not in code and "type='submit'" not in code


FORM = """
<html><body>
<h1>Data Analyst</h1><p>Thank you for applying to Acme jobs.</p>
<form id="f" onsubmit="window.sent = true; return false;">
  <label for="fn">First Name *</label><input id="fn" name="first_name" required>
  <label for="ln">Last Name *</label><input id="ln" name="last_name" required>
  <label for="em">Email *</label><input id="em" type="email" name="email" required>
  <div class="application-question"><label><div class="application-label">Current company</div>
    <input name="org"></label></div>
  <label for="cv">Resume/CV *</label><input id="cv" type="file" name="resume" required>
  <label for="np">Notice period *</label><input id="np" name="q1" required>
  <label for="deg">Degree</label><select id="deg"><option>--</option><option>Bachelor's Degree</option></select>
  <fieldset><legend>Do you need sponsorship? *</legend>
    <label><input type="radio" name="sp" value="y" required>Yes</label><label><input type="radio" name="sp" value="n">No</label>
  </fieldset>
  <label><input type="checkbox" name="agree" required> I agree to the privacy policy *</label>
  <div class="select__control"><label for="dg2">Degree</label>
    <input id="dg2" role="combobox" aria-autocomplete="list"><div id="dg2list"></div></div>
  <button type="submit">Submit application</button>
</form>
<script>
  // Works like a search-as-you-type list: options appear only for what you typed.
  const all = ["High School", "Bachelor's Degree", "Master's Degree"];
  const box = document.getElementById('dg2'), list = document.getElementById('dg2list');
  box.addEventListener('input', () => {
    const t = box.value.toLowerCase(); list.innerHTML = '';
    if (!t) return;
    for (const o of all.filter(o => o.toLowerCase().includes(t))) {
      const d = document.createElement('div'); d.setAttribute('role', 'option'); d.textContent = o;
      d.onclick = () => { window.picked = o; list.innerHTML = ''; box.value = ''; }; list.appendChild(d);
    }
  });
  document.getElementById('f').addEventListener('keydown', e => { if (e.key === 'Enter') window.sent = true; });
</script>
</body></html>
"""


GREENHOUSE_LIKE = """
<html><body><form id="f" onsubmit="window.sent = true; return false;">
<label for="first_name">First Name*</label><input id="first_name" aria-required="true">
<div class="select__control"><label for="country">Country*</label>
  <input id="country" role="combobox" aria-required="true"><div class="menu"></div></div>
<input type="tel" id="phone" aria-label="Phone">
<ul class="iti__country-list iti__hide" style="display:none">
  <li role="option" class="iti__country">India+91</li><li role="option" class="iti__country">Afghanistan+93</li></ul>
<div class="select__control"><label for="degree--0">Degree</label><input id="degree--0" role="combobox"><div class="menu"></div></div>
<div class="select__control"><label for="discipline--0">Discipline</label><input id="discipline--0" role="combobox"><div class="menu"></div></div>
<div class="select__control"><label for="school--0">School</label><input id="school--0" role="combobox"><div class="menu"></div></div>
<button type="submit">Submit application</button>
</form>
<script>
  const lists = {
    "country": ["United States +1", "British Indian Ocean Territory +246", "India +91", "Indonesia +62"],
    "degree--0": ["High School", "Associate's Degree", "Bachelor's Degree", "Master's Degree", "Engineer's Degree"],
    "discipline--0": ["Biology", "Computer Science", "Engineering", "Engineering Management"],
    "school--0": ["Indian Institute of Technology - Delhi", "Indian School of Mines", "IIT Bombay"],
  };
  window.chosen = {};
  for (const [id, all] of Object.entries(lists)) {
    const box = document.getElementById(id), menu = box.parentElement.querySelector('.menu');
    box.addEventListener('input', () => {
      const t = box.value.toLowerCase(); menu.innerHTML = '';
      for (const o of all.filter(o => t && o.toLowerCase().includes(t))) {
        const d = document.createElement('div'); d.setAttribute('role', 'option'); d.textContent = o;
        d.onclick = () => { window.chosen[id] = o; menu.innerHTML = ''; box.value = ''; }; menu.appendChild(d);
      }
    });
  }
  document.getElementById('f').addEventListener('keydown', e => { if (e.key === 'Enter') window.sent = true; });
</script></body></html>
"""


def test_greenhouse_style_dropdowns(tmp_path):
    """Search-as-you-type lists as Greenhouse builds them, with the hidden phone-country list on the page."""
    pytest.importorskip("playwright")
    from applying.browser import ApplySession, Keys, _fields

    class NoKeys(Keys):
        def __init__(self):
            self.q = queue.Queue()

    try:
        session = ApplySession(_profile(tmp_path), lambda *_: None, wait_minutes=1, headless=True, keys=NoKeys())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Edge not available: {exc}")
    try:
        page = session.context.new_page()
        page.set_content(GREENHOUSE_LIKE)
        fields, ids, _ = _fields(page)
        plan = plan_form(fields, session.profile, "", job=_job())
        done, failed = session._fill(page, plan, ids)
        assert failed == []
        assert page.evaluate("window.chosen") == {
            "country": "India +91", "degree--0": "Bachelor's Degree",
            "discipline--0": "Engineering", "school--0": "Indian School of Mines",
        }
        assert page.evaluate("window.sent === true") is False
    finally:
        session.close()


def test_fills_a_real_form_and_never_submits(tmp_path):
    pytest.importorskip("playwright")
    from applying.browser import ApplySession, Keys, _fields

    class NoKeys(Keys):
        def __init__(self):
            self.q = queue.Queue()

    try:
        session = ApplySession(_profile(tmp_path), lambda *_: None, wait_minutes=1, headless=True, keys=NoKeys())
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Edge not available: {exc}")
    resume = tmp_path / "r.pdf"
    resume.write_bytes(b"%PDF-1.4\n%%EOF\n")
    try:
        page = session.context.new_page()
        page.set_content(FORM)
        fields, ids, sign_in = _fields(page)
        assert not sign_in
        plan = plan_form(fields, session.profile, str(resume))
        done, failed = session._fill(page, plan, ids)
        assert not failed
        assert page.input_value("#fn") == session.profile.first
        assert page.input_value("#em") == session.profile.email
        assert page.input_value("[name=org]") == session.profile.company
        assert page.eval_on_selector("#cv", "e => e.files.length") == 1
        assert page.eval_on_selector("#deg", "e => e.value") == "Bachelor's Degree"
        assert page.input_value("#np") == ""  # not in your files
        assert not page.is_checked("[name=agree]") and not page.is_checked("[name=sp]")
        # "Bachelor of Technology" is not in the list; the next wording that is gets picked.
        assert page.evaluate("window.picked") == "Bachelor's Degree"
        assert {f.question for f in plan.left} == {"notice period", "do you need sponsorship?",
                                                   "i agree to the privacy policy"}
        assert page.evaluate("window.sent === true") is False

        # The job text already said "Thank you for applying"; only a new confirmation counts.
        baseline = page.inner_text("body")
        session.keys.q.put("")  # typed before the form was ready: ignored
        threading.Timer(1.5, lambda: session.keys.q.put("")).start()  # you press Enter: skip
        att = session._watch(page, done, ["Notice period"], baseline)
        assert att.result == NEEDS_YOU and att.reason == "you skipped it"
        page.evaluate("setTimeout(() => { document.body.innerHTML = '<h2>Application submitted</h2>'; }, 300)")
        att = session._watch(page, done, [], baseline)
        assert att.result == APPLIED
    finally:
        session.close()
