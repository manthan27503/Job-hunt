"""Resume factual constraints and PDF generation."""

import json
import re
from pathlib import Path

import pytest

from core.models import Job
from resume.bank import FactBank, audit_against_pdfs, split_skill_line
from resume.latex import find_tectonic
from resume.picker import pick
from resume.tailor import InventionError, output_name, tailor, write

ROOT = Path(__file__).resolve().parent.parent
FACTS = ROOT / "resume" / "facts.json"
RESUMES = ROOT / "resumes"


@pytest.fixture(scope="module")
def bank():
    return FactBank.load(FACTS)


def _job(**kw):
    base = dict(company="Mastercard", role="Associate Data Analyst", source="workday",
                job_url="https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Pune/Associate-Data-Analyst_R-1",
                description="SQL, Power BI, Excel, Snowflake, dbt, Looker and stakeholder reporting. 0-2 years experience.",
                location="Pune, India")
    base.update(kw)
    return Job(**base)


def test_all_six_resumes_present_and_every_claim_traces_back(bank):
    res = audit_against_pdfs(bank, RESUMES)
    assert res["missing_files"] == [], res["missing_files"]
    assert res["read"] == 6
    assert res["unsupported"] == [], res["unsupported"]
    # lines you told the agent directly (2026-11-03 dashboards) are listed, not checked against PDFs
    assert any("Looker Studio" in t for t in res["user_stated"])


def test_audit_catches_an_invented_skill(bank):
    fake = FactBank.load(FACTS)
    fake.skills = dict(fake.skills)
    fake.skills["languages_databases"] += ", Snowflake, Apache Spark"
    res = audit_against_pdfs(fake, RESUMES)
    flagged = {t for _, t, _ in res["unsupported"]}
    assert "Snowflake" in flagged and "Apache Spark" in flagged


def test_tailored_resume_adds_no_skill_absent_from_resumes(bank):
    doc = tailor(_job(), bank, pick(_job(), bank))
    md = doc.markdown
    # The posting asks for these; they are not in your resumes, so they must not appear.
    for tool in ("Snowflake", "dbt", "Looker,"):
        assert tool not in md
    items = bank.skill_items()
    assert doc.keywords, "the posting's SQL / Power BI / Excel should have matched"
    assert all(kw in items for kw in doc.keywords)


def test_every_bullet_is_verbatim_from_the_bank(bank):
    doc = tailor(_job(), bank, pick(_job(), bank))
    known = set()
    for e in bank.experience:
        known |= {b.text for b in e["bullets"]}
    for p in bank.projects:
        known |= {b.text for b in p["bullets"]}
    known |= {b.text for b in bank.certifications + bank.achievements}
    for sec in doc.sections:
        for b in sec.blocks:
            if b.kind == "bullet":
                assert b.text in known


def test_summary_only_uses_verified_sentences(bank):
    doc = tailor(_job(role="Associate Consultant", description="consulting stakeholder PowerPoint strategy"), bank,
                 pick(_job(role="Associate Consultant"), bank))
    assert bank.verify_summary(doc.summary) == []


def test_verify_summary_rejects_invention(bank):
    assert bank.verify_summary("Led a team of 12 analysts at Google.")
    assert bank.verify_summary("Relevant skills: SQL (PostgreSQL, MySQL) and Snowflake.")
    assert not bank.verify_summary("Relevant skills: SQL (PostgreSQL, MySQL), Excel (Pivot Tables, Power Query) and Tableau.")


def test_verify_rejects_tampered_bullet(bank):
    doc = tailor(_job(), bank, pick(_job(), bank))
    tampered = doc.markdown.replace("Improved average ranking position by 25%", "Improved average ranking position by 60%")
    assert tampered != doc.markdown
    assert bank.verify(tampered)


def test_verify_rejects_tampered_summary_metric(bank):
    doc = tailor(_job(), bank, pick(_job(), bank))
    assert bank.verify_summary(doc.summary) == []
    assert bank.verify_summary(doc.summary.replace("by 25%", "by 60%"))


def test_disputed_versions_are_never_mixed(bank):
    for role in ("Associate Data Analyst", "Business Analyst", "Product Analyst", "Associate Consultant"):
        doc = tailor(_job(role=role), bank, pick(_job(role=role), bank))
        md = doc.markdown
        has_b = "30+ pages" in md or "10 pages" in md
        has_a = "17+ pages" in md
        assert not (has_a and has_b), role


def test_tailor_refuses_when_the_bank_is_tampered(bank, monkeypatch):
    import sys

    t = sys.modules["resume.tailor"]  # the package re-exports a function named tailor

    def fake_summary(*_a, **_k):
        return "Managed a 40 person analytics team at McKinsey."

    monkeypatch.setattr(t, "build_summary", fake_summary)
    with pytest.raises(InventionError):
        tailor(_job(), bank, pick(_job(), bank))


needs_tectonic = pytest.mark.skipif(find_tectonic() is None, reason="Tectonic (LaTeX engine) not installed")


@needs_tectonic
def test_original_resumes_are_not_modified(bank, tmp_path):
    before = {p.name: p.read_bytes() for p in RESUMES.glob("*.pdf")}
    doc = tailor(_job(), bank, pick(_job(), bank))
    write(_job(), doc, tmp_path, bank=bank)
    after = {p.name: p.read_bytes() for p in RESUMES.glob("*.pdf")}
    assert before == after


@needs_tectonic
def test_pdf_generation_and_validation(bank, tmp_path):
    from pypdf import PdfReader

    job = _job()
    rec = pick(job, bank)
    doc = tailor(job, bank, rec)
    path = write(job, doc, tmp_path, rec=rec, bank=bank)
    assert path.exists() and path.read_bytes()[:5] == b"%PDF-"
    assert path.name == "Manthanraj_Patil_Mastercard_Associate-Data-Analyst_Resume.pdf"
    reader = PdfReader(str(path))
    assert len(reader.pages) == 1
    from resume.latex import FORMAT_TAG

    assert reader.metadata["/Subject"] == f"jobhunt:{job.job_id} {FORMAT_TAG}"
    text = "".join(p.extract_text() for p in reader.pages)
    assert "Manthanraj Patil" in text
    assert "Tailored for" not in text  # the mapping lives in metadata, not on the page
    record = json.loads((tmp_path / "records" / f"{path.stem}.json").read_text(encoding="utf-8"))
    assert record["status"] == "ok" and record["page_count"] == 1 and record["source_resume"] == rec.variant
    assert (tmp_path / "tex" / f"{path.stem}.tex").exists()


@needs_tectonic
def test_pdf_for_a_different_job_never_overwrites(bank, tmp_path):
    a = _job()
    b = _job(job_url="https://mastercard.wd1.myworkdayjobs.com/CorporateCareers/job/Pune/Associate-Data-Analyst_R-2")
    pa = write(a, tailor(a, bank, pick(a, bank)), tmp_path)
    pb = write(b, tailor(b, bank, pick(b, bank)), tmp_path)
    assert pa != pb and pa.exists() and pb.exists()


@needs_tectonic
def test_validation_detects_wrong_job(bank, tmp_path):
    from resume import latex

    job = _job()
    doc = tailor(job, bank, pick(job, bank))
    built = latex.build(doc, tmp_path / "b")
    doc.job_id = "someotherjob"
    problems, _ = latex.check(built, doc)
    assert any("metadata" in p for p in problems)


def test_output_name_is_filesystem_safe():
    name = output_name(Job(company="S&P Global", role="Analyst, Data/Insights (Hybrid)"))
    assert name == "S-P-Global_Analyst-Data-Insights-Hybrid_Resume.pdf"
    named = output_name(Job(company="S&P Global", role="Analyst"), name="Manthanraj Patil")
    assert named == "Manthanraj_Patil_S-P-Global_Analyst_Resume.pdf"


def test_skill_line_split_respects_brackets():
    assert split_skill_line("SQL (PostgreSQL, MySQL), Python (Pandas, NumPy).") == [
        "SQL (PostgreSQL, MySQL)", "Python (Pandas, NumPy)"]


def test_facts_json_has_predis_as_history_not_target():
    raw = json.loads(FACTS.read_text(encoding="utf-8"))
    assert raw["experience"][0]["company"] == "Predis.ai"


def test_output_name_starts_with_your_name():
    from resume.tailor import output_name

    assert output_name(Job(company="Mastercard", role="Associate Data Analyst"), name="Manthanraj Patil") == \
        "Manthanraj_Patil_Mastercard_Associate-Data-Analyst_Resume.pdf"


def test_optional_achievements_drop_in_order(bank):
    from resume.tailor import _achievement_order, _fit_steps

    ach = _achievement_order(bank.achievements)
    assert not ach[0].optional and "JEE" in ach[-1].text

    class Doc:
        achievements = list(ach)
        certifications, skill_lines, summary_parts, projects, experience = [], [], [], [], []
        redundant_summary, alternates, changes = [], {}, []

    doc = Doc()
    steps = _fit_steps(doc)
    first = [steps[i]() for i in range(3)]
    assert "JEE" in first[0] and "MathBee" in first[1] and "Organizer" in first[2]
    assert [a.optional for a in doc.achievements] == [False]
