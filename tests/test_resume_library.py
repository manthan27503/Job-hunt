"""The resume content library: evidence, validation, duplicates, selection, generation.

E1  every evidence atom is backed by facts.json; version A of the resolved
    A/B conflict (17+ pages, Google Sheets) is not evidence
E2  the library builds; summaries and skills reach 50 approved; every approved
    candidate re-validates and carries its evidence chain
E3  the validator rejects invented numbers, tools, ownership, results,
    vague lines and the spec's own over-reaching examples
E4  near-duplicates are caught (the spec's Google Sheets pair)
E5  per-job selection: six role types, one verified page each, no fact
    stated twice, gaps never claimed, content differs by role
E6  the local model: failure changes nothing; a good line is validated and
    stored; an invented line is rejected
E7  facts change: the library is re-validated, and a changed number stops it
"""

import json
import re
import shutil
from pathlib import Path

import pytest
from pypdf import PdfReader

from resume import library as L
from resume.bank import FactBank
from resume.compose import CREDIT_ATOMS, compose
from resume.evidence import audit, load_atoms
from resume.latex import find_tectonic, norm
from resume.picker import pick
from resume.tailor import tailor, write
from sample_postings import POSTINGS, job as sample_job

ROOT = Path(__file__).resolve().parent.parent
FACTS = ROOT / "resume" / "facts.json"
needs_tectonic = pytest.mark.skipif(find_tectonic() is None, reason="Tectonic (LaTeX engine) not installed")


@pytest.fixture(scope="module")
def bank():
    return FactBank.load(FACTS)


@pytest.fixture(scope="module")
def lib(bank, tmp_path_factory):
    out = tmp_path_factory.mktemp("lib") / "library.json"
    return L.build(bank, FACTS, out=out, log=False)


def _cand(text, evidence, section="experience", project=""):
    return L.Candidate(id="T", section=section, category=section, family="t", text=text,
                       evidence=evidence, project=project)


# --- E1 ------------------------------------------------------------------------


def test_e1_every_atom_is_backed_by_facts(bank):
    atoms = load_atoms(bank)
    assert audit(bank, atoms) == []
    assert len(atoms) >= 35
    for a in atoms.values():
        assert "17+" not in a.fact_text and "google sheets" not in a.fact_text.lower(), a.id
        assert a.facts and a.fact_text


# --- E2 ------------------------------------------------------------------------


def test_e2_library_counts_and_evidence_chain(lib, bank):
    counts = lib.counts()
    assert counts["summary"]["approved"] >= 50
    assert counts["skills"]["approved"] >= 50
    for cat in ("experience:seo_strategy", "experience:ab_test", "experience:llm", "experience:impact",
                "experience:tracking", "project:Pizza Sales Analysis", "project:Spotify Data Analytics",
                "project:Netflix Content Analytics"):
        assert counts[cat]["approved"] >= 4, cat
    approved = lib.approved()
    assert len(approved) >= 150
    for c in approved:
        assert c.evidence and c.fact_refs and c.source_resumes, c.id
        assert c.validated_at and c.validator_version == L.VALIDATOR_VERSION and c.generation_method, c.id
        assert c.scores.get("quality", 0) > 0, c.id
        fresh = L.Candidate(**{k: getattr(c, k) for k in L.Candidate.__dataclass_fields__})
        L.validate(fresh, lib.atoms, bank)
        assert fresh.approved, (c.id, fresh.errors)


def test_e2_no_approved_line_contains_forbidden_content(lib):
    banned = ["17+", "Google Sheets", "stakeholder", "Snowflake", "JIRA", "Tableau dashboard", "revenue impact",
              "statistical", "—", "–", "led the", "built an automated", "years of"]
    for c in lib.approved():
        text = c.as_text()
        for b in banned:
            assert not re.search(rf"(?<!\w){re.escape(b)}(?!\w)", text, re.I), (c.id, b)


def test_e2_gaps_are_reported_for_thin_categories(lib):
    gaps = L.evidence_gaps(lib)
    assert "experience:tracking" in gaps and "approved of 50" in gaps["experience:tracking"]
    assert "summary" not in gaps and "skills" not in gaps


# --- E3 ------------------------------------------------------------------------

BAD = [
    ("Worked on data analysis and improved performance.", ["perf_analysis"]),
    ("Used tools to generate insights for the team and the business.", ["perf_analysis"]),
    ("Helped the team make better decisions with performance data and analysis.", ["perf_analysis"]),
    ("Responsible for dashboards and reports on SEO performance data across pages.", ["perf_analysis"]),
    # numbers and results that are not in the evidence
    ("Ran controlled A/B experiments on 12 pages and scaled the validated approach to 30+ pages.", ["ab_design", "ab_hypotheses", "scale_30"]),
    ("Improved output accuracy by 25% by enhancing the existing automated SEO recommendation system with LLM-driven analysis.", ["llm_enhance", "llm_accuracy", "impact_25"]),
    ("Ran controlled A/B experiments on page content and structure that lifted conversion and organic traffic.", ["ab_design"]),
    # tools not shown by the cited evidence
    ("Tracked experiment outcomes and ranking trends in Power BI dashboards to guide roadmap priorities.", ["tracking", "roadmap"]),
    ("Wrote SQL queries in Snowflake to calculate core KPIs such as Revenue, AOV, Orders, and Pizzas Sold.", ["pizza_kpis"]),
    # ownership and seniority
    ("Built an automated SEO recommendation system with LLM-driven analysis, improving output accuracy.", ["llm_enhance", "llm_accuracy"]),
    ("Led a team that tracked experiment outcomes and ranking trends to guide SEO and content roadmap priorities.", ["tracking", "roadmap"]),
    # version A of the resolved conflict
    ("Built and maintained a Google Sheets reporting layer to track experiment outcomes across 17+ pages.", ["tracking"]),
    # the result credited to one thing only
    ("Designed and executed controlled A/B experiments on page content and structure, improving average search ranking position by 25%.", ["ab_design", "impact_25"]),
    # unsupported 'relevance' and 'page-level' (the evidence says accuracy)
    ("Integrated LLM-driven analysis into an automated SEO recommendation system to improve the relevance of page-level optimization recommendations.", ["llm_enhance"]),
]


@pytest.mark.parametrize("text,evidence", BAD)
def test_e3_validator_rejects(text, evidence, lib, bank):
    c = L.validate(_cand(text, evidence), lib.atoms, bank)
    assert not c.approved, text


def test_e3_validator_accepts_new_wording_of_real_facts(lib, bank):
    good = [
        ("Integrated LLM-driven analysis into the existing automated SEO recommendation system, improving the accuracy of its output.",
         ["llm_enhance", "llm_accuracy"]),
        ("Ran controlled A/B experiments on page content and structure across 10 pages and scaled the validated approach to 30+ pages.",
         ["ab_design", "ab_scope", "ab_hypotheses", "scale_30"]),
    ]
    for text, ev in good:
        c = L.validate(_cand(text, ev), lib.atoms, bank)
        assert c.approved, (text, c.errors)


def test_e3_one_sentence_cannot_join_job_and_project(lib, bank):
    text = ("B.Tech from IIT (ISM) Dhanbad with hands-on experience turning data into business decisions. "
            "At Predis.ai, built a Power BI dashboard with KPIs, slicers, and drill-downs to track ranking trends. "
            "Proficient in SQL, Python (Pandas, NumPy), Power BI, Tableau, and Excel.")
    c = L.validate(_cand(text, ["education", "intro_decisions", "predis_role", "pizza_dashboard", "tracking", "skills"],
                         section="summary"), lib.atoms, bank)
    assert not c.approved
    assert any("joins different pieces of work" in e for e in c.errors)


# --- E4 ------------------------------------------------------------------------


def test_e4_spec_pair_is_a_near_duplicate():
    a = _cand("Built a Google Sheets report to track experiment outcomes across 17+ pages.", ["tracking"])
    b = _cand("Created a Google Sheets reporting layer for monitoring experiments on more than 17 pages.", ["tracking"])
    a.category = b.category = "experience:tracking"
    assert L.near_duplicate(a, b)


def test_e4_library_has_no_kept_near_duplicates(lib):
    for cat in lib.counts():
        kept = lib.approved(category=cat)
        for i, a in enumerate(kept):
            for b in kept[i + 1:]:
                assert not L.near_duplicate(a, b), (a.id, b.id)


def test_e4_injected_duplicate_is_marked(lib, bank, tmp_path):
    twin = next(c for c in lib.approved("experience") if c.id == "EX-LL-08")
    copy = L.Candidate(id="DUP-1", section="experience", category=twin.category, family=twin.family,
                       text="Added LLM-driven analysis to the existing SEO recommendation system, "
                            "improving the accuracy of its output.",
                       evidence=list(twin.evidence), angle="other", generation_method="test")
    local = L.Library(list(lib.candidates), atoms=lib.atoms, path=tmp_path / "l.json")
    local.add(copy, bank)
    assert copy.status == "duplicate" and copy.duplicate_of == "EX-LL-08"


def test_e4_one_line_wording_wins_over_a_longer_twin(lib):
    # Same facts: the two-line EX-LL-02 gives way to the one-line EX-LL-08.
    assert lib.by_id("EX-LL-08").approved
    assert lib.by_id("EX-LL-02").status == "duplicate" and lib.by_id("EX-LL-02").duplicate_of == "EX-LL-08"


# --- E5 ------------------------------------------------------------------------


@needs_tectonic
@pytest.mark.parametrize("kind", list(POSTINGS))
def test_e5_each_role_gets_a_verified_library_resume(kind, lib, bank, tmp_path):
    j = sample_job(kind)
    rec = pick(j, bank)
    doc = tailor(j, bank, rec, library=lib)
    path = write(j, doc, tmp_path, rec=rec, bank=bank)
    reader = PdfReader(str(path))
    text = reader.pages[0].extract_text()
    assert len(reader.pages) == 1
    record = doc.record
    assert record["status"] == "ok" and record["content_engine"] == "library"
    assert record["format_checks"] == "passed"
    # every line is an approved library candidate; a fuller summary ("SU-16+J5")
    # is an approved summary plus one sentence-bank sentence, validated as a whole
    sid = record["final_summary_id"]
    base, _, added = sid.partition("+")
    assert lib.by_id(base) is not None and lib.by_id(base).approved, sid
    if added:
        whole = L.Candidate(id=sid, section="summary", category="summary", family="summary", text=doc.summary,
                            evidence=sorted({a for a in lib.atoms if a in record["selected_content"]["summary"]["evidence"]}))
        assert L.validate(whole, lib.atoms, bank).approved, whole.errors
    for cid in record["final_experience_ids"]:
        assert lib.by_id(cid) is not None and lib.by_id(cid).approved, cid
    for p in doc.projects:
        for b in p.bullets:
            assert lib.by_id(b.cid).approved
            assert norm(b.text) in norm(text)
    # no fact stated twice across the experience bullets (credits excepted)
    seen: list[str] = []
    for cid in record["final_experience_ids"]:
        seen += [a for a in lib.by_id(cid).evidence if a not in L.CONTEXT_ATOMS and a not in CREDIT_ATOMS]
    assert len(seen) == len(set(seen)), seen
    # gaps are reported, never claimed
    from resume.requirements import SKILLS, find

    for gap in rec.gaps:
        assert not find(SKILLS[gap], text), gap
    assert set(record["gaps_not_claimed"]) == set(rec.gaps)
    # the record explains the choice
    assert record["selected_content"]["summary"]["why"] or record["selected_content"]["summary"]["parts"]
    assert all(e["evidence"] for e in record["selected_content"]["experience"])


def test_e5_content_differs_by_role(lib, bank):
    picks = {}
    for kind in POSTINGS:
        j = sample_job(kind)
        comp = compose(j, pick(j, bank).requirements, lib)
        picks[kind] = (comp.summary.cand.id, tuple(sorted(s.cand.id for s in comp.experience)),
                       tuple(n for n, _ in comp.projects), comp.skills.cand.id)
    assert len({p[0] for p in picks.values()}) >= 4                      # summaries
    assert len({p[1] for p in picks.values()}) >= 4                      # experience sets
    assert len({p[3] for p in picks.values()}) >= 3                      # skills sections
    assert "Netflix Content Analytics" in picks["data_analyst"][2]       # Python posting, Python project


def test_e5_scores_follow_the_weights(lib, bank):
    j = sample_job("business_analyst")
    comp = compose(j, pick(j, bank).requirements, lib)
    for s in [comp.summary] + comp.experience:
        assert set(s.parts) == {"responsibilities", "skills", "evidence", "methods", "clarity"}
        assert s.parts["responsibilities"] <= 30 and s.parts["skills"] <= 25 and s.parts["evidence"] <= 20
        assert s.parts["methods"] <= 15 and s.parts["clarity"] <= 10
        assert abs(sum(s.parts.values()) - s.total) < 0.2


# --- E6 ------------------------------------------------------------------------


class FakeLLM:
    model = "fake:test"

    def __init__(self, payload, up=True):
        self.payload, self.up, self.calls = payload, up, 0

    def available(self):
        return self.up

    def generate_json(self, prompt, system="", **kwargs):
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class _Gap:
    def __init__(self, uncovered):
        self.uncovered = uncovered


def _local_lib(lib, tmp_path):
    return L.Library(list(lib.candidates), atoms=lib.atoms, path=tmp_path / "library.json",
                     fingerprint=lib.fingerprint)


def test_e6_model_down_or_broken_changes_nothing(lib, bank, tmp_path):
    from resume.generate import fill_gaps

    local = _local_lib(lib, tmp_path)
    before = len(local.candidates)
    j = sample_job("product_analyst")
    for llm in (FakeLLM(None, up=False), FakeLLM(None), FakeLLM({"nope": 1}), FakeLLM(RuntimeError("boom"))):
        out = fill_gaps(j, _Gap(["experimentation"]), local, llm, bank)
        assert out and all(r["status"] in ("skipped", "failed") for r in out), out
    assert len(local.candidates) == before


def test_e6_generated_lines_are_validated_before_storing(lib, bank, tmp_path):
    from resume.generate import fill_gaps

    local = _local_lib(lib, tmp_path)
    payload = {"candidates": [
        {"text": "Used performance data to test hypotheses through controlled A/B experiments on 10 pages.",
         "evidence": ["perf_analysis", "ab_design", "ab_scope", "ab_hypotheses"]},
        {"text": "Ran A/B experiments on 50 pages that raised conversion by 40% for key stakeholders.",
         "evidence": ["ab_design"]},
    ]}
    out = fill_gaps(sample_job("product_analyst"), _Gap(["experimentation"]), local, FakeLLM(payload), bank)
    statuses = {r["text"][:20]: r["status"] for r in out if r.get("text")}
    assert list(statuses.values()) == ["approved", "rejected"]
    new = [c for c in local.candidates if c.generation_method == "ollama"]
    assert len(new) == 2 and new[0].approved and new[0].origin_job and new[0].model == "fake:test"
    assert not new[1].approved and any("50" in e or "conversion" in e for e in new[1].errors)
    saved = json.loads((tmp_path / "library.json").read_text(encoding="utf-8"))
    assert any(c["id"] == new[0].id for c in saved["candidates"])
    assert (tmp_path / "generation_log.jsonl").exists()


@needs_tectonic
def test_e6_resume_still_builds_when_the_model_fails(lib, bank, tmp_path):
    local = _local_lib(lib, tmp_path)
    j = sample_job("business_analyst")
    rec = pick(j, bank)
    doc = tailor(j, bank, rec, library=local, llm=FakeLLM(RuntimeError("model crashed")))
    path = write(j, doc, tmp_path / "out", rec=rec, bank=bank)
    assert len(PdfReader(str(path)).pages) == 1
    assert doc.record["status"] == "ok"
    for n in doc.record["new_candidates"]:
        assert isinstance(n, str) or n["status"] in ("skipped", "failed")


def test_e5_report_and_drafts_link_only_validated_pdfs(tmp_path):
    from pypdf import PdfWriter

    from core.models import Job
    from core.report import validated_resume
    from outreach.drafts import validated_tailored

    def pdf(name, subject):
        w = PdfWriter()
        w.add_blank_page(612, 792)
        w.add_metadata({"/Subject": subject})
        path = tmp_path / name
        with open(path, "wb") as fh:
            w.write(fh)
        return str(path)

    from resume.latex import FORMAT_TAG

    old = Job(company="A", role="B", job_url="https://example.invalid/a", source="test",
              tailored_resume=pdf("old.pdf", "jobhunt:abc"))
    two_line = Job(company="A", role="B", job_url="https://example.invalid/c", source="test",
                   tailored_resume=pdf("two-line.pdf", "jobhunt:abc latex-v7"))
    new = Job(company="A", role="B", job_url="https://example.invalid/b", source="test",
              tailored_resume=pdf("new.pdf", f"jobhunt:abc {FORMAT_TAG}"))
    assert validated_resume(old) == "" and validated_tailored(old) == ""
    # Made before one-line bullets: rebuilt on the next run, not linked meanwhile.
    assert validated_resume(two_line) == ""
    assert validated_resume(new) == new.tailored_resume == validated_tailored(new)


# --- E7 ------------------------------------------------------------------------


def test_e8_every_bullet_chosen_is_one_line_and_says_what_changed(lib, bank):
    from resume.validate import ONE_LINE_CHARS, states_outcome

    for kind in POSTINGS:
        j = sample_job(kind)
        comp = compose(j, pick(j, bank).requirements, lib)
        bullets = comp.experience + [x for _, items in comp.projects for x in items]
        assert len(comp.experience) >= 4, kind
        for s in bullets:
            assert len(s.cand.text) <= ONE_LINE_CHARS, (kind, s.cand.id)
            assert states_outcome(s.cand.text), (kind, s.cand.id)


def test_e8_outcome_check():
    from resume.validate import states_outcome

    assert states_outcome("Segmented sales by category and size in an interactive Power BI dashboard to identify revenue drivers.")
    assert states_outcome("Improved average ranking position by 25% by combining an SEO strategy, A/B testing, and LLM-driven automation.")
    assert not states_outcome("Analyzed streaming metrics across 20,000+ Spotify tracks by artist and album.")
    assert not states_outcome("Performed exploratory data analysis on 7,000+ Netflix titles using Python and Pandas.")


@needs_tectonic
@pytest.mark.parametrize("kind", ["data_analyst", "business_analyst"])
def test_e8_no_bullet_wraps_on_the_page(kind, lib, bank, tmp_path):
    """Measured in the real PDF, bold included."""
    from resume.latex import pdf_lines

    if kind not in POSTINGS:
        pytest.skip(f"no sample posting '{kind}'")
    j = sample_job(kind)
    rec = pick(j, bank)
    path = write(j, tailor(j, bank, rec, library=lib), tmp_path, rec=rec, bank=bank)
    pages, lines, _ = pdf_lines(path)
    assert pages == 1
    section, wrapped = "", []
    for _y, x, _s, text in lines:
        head = text.split()[0] if text.split() else ""
        if head in ("Education", "Summary", "Experience", "Projects", "Skills", "Certiﬁcations", "Certifications",
                    "Achievements"):
            section = head
            continue
        if section in ("Experience", "Projects") and not text.startswith("•") and x > 60:
            wrapped.append(text)
    assert not wrapped, wrapped


@needs_tectonic
@pytest.mark.parametrize("kind", list(POSTINGS))
def test_e9_short_page_is_filled_without_repeating_a_fact(kind, lib, bank, tmp_path):
    """No more than a line of empty space under the last line (2026-10-30),
    and the added content is approved and never repeats a fact in a project."""
    from resume.tailor import SKILL_LINE_PT

    j = sample_job(kind)
    rec = pick(j, bank)
    doc = tailor(j, bank, rec, library=lib)
    write(j, doc, tmp_path, rec=rec, bank=bank)
    record = doc.record
    assert record["format_checks"] == "passed"
    if not record["one_page_steps"]:
        assert record["space_below_pt"] < SKILL_LINE_PT + 2, (record["space_below_pt"], record["page_fill_steps"])
    for p in doc.projects:
        atoms = [a for b in p.bullets for a in lib.by_id(b.cid).evidence if a not in L.CONTEXT_ATOMS]
        assert len(atoms) == len(set(atoms)), (p.name, atoms)


def test_e7_changed_facts_revalidate_the_library(bank, tmp_path):
    facts = tmp_path / "facts.json"
    shutil.copy(FACTS, facts)
    out = tmp_path / "library.json"
    first = L.build(FactBank.load(facts), facts, out=out, log=False)
    raw = json.loads(facts.read_text(encoding="utf-8"))
    raw["identity"]["location"] = "Pune, India"
    facts.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    again = L.load(FactBank.load(facts), facts, path=out)
    assert again.fingerprint != first.fingerprint
    assert again.counts() == first.counts()


def test_e7_a_changed_number_stops_the_library(tmp_path):
    facts = tmp_path / "facts.json"
    text = FACTS.read_text(encoding="utf-8").replace("by 25%", "by 20%")
    facts.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="evidence file does not match"):
        L.build(FactBank.load(facts), facts, out=tmp_path / "library.json", log=False)


# --- E8 (2026-11-03): fuller summaries, Python project only when asked ---------------


def _no_python(kind):
    j = sample_job(kind)
    j.description = re.sub(r"(?i)\b(python|pandas|numpy)\b", "Excel", j.description)
    j.role = re.sub(r"(?i)\bpython\b", "Excel", j.role)
    return j


@pytest.mark.parametrize("kind", list(POSTINGS))
def test_e8_netflix_only_when_the_posting_asks_for_python(kind, lib, bank):
    j = _no_python(kind)
    comp = compose(j, pick(j, bank).requirements, lib, bank=bank)
    names = [n for n, _ in comp.projects] + [n for n, _ in comp.spare_projects] + list(comp.fill_projects)
    assert "Netflix Content Analytics" not in names
    assert "Netflix" not in comp.summary.cand.text
    j.description += "\nRequired: Python (Pandas, NumPy) for data analysis."
    comp = compose(j, pick(j, bank).requirements, lib, bank=bank)
    assert "Netflix Content Analytics" in [n for n, _ in comp.projects] + [n for n, _ in comp.spare_projects]


@pytest.mark.parametrize("kind", list(POSTINGS))
def test_e8_summary_has_four_sentences_and_validates(kind, lib, bank):
    from resume.validate import sentences

    j = sample_job(kind)
    comp = compose(j, pick(j, bank).requirements, lib, bank=bank)
    s = comp.summary.cand
    assert len(sentences(s.text)) == 4, s.text
    fresh = L.Candidate(**{k: getattr(s, k) for k in L.Candidate.__dataclass_fields__})
    assert L.validate(fresh, lib.atoms, bank).approved, fresh.errors
    shown = {L.PROJECT_OWNER[n] for n, _ in comp.projects}
    for a in s.evidence:   # it names no project that is not on the page
        owner = lib.atoms[a].owner
        assert owner not in L.PROJECT_OWNER.values() or owner in shown, a


def test_e8_new_projects_are_in_the_library(lib):
    for name in ("Data Cleaning Project", "Customer Purchase Behavior Analysis"):
        ready = [c for c in lib.approved("project") if c.project == name and L.page_ready(c)]
        assert len(ready) >= 3, name
