"""Tailored resumes in the approved LaTeX template: layout, one page, selection.

Test A  baseline reproduction: the generator, given v7's exact content,
        reproduces resumes/..._7.pdf line for line.
Test B  content-only customization does not move the template's styling.
Test C  one-page overflow: detected, the JEE line goes first, PDF re-checked;
        impossible content fails with no file written.
Test D  five role types: selection differs by role, every PDF is one page,
        gaps are never claimed.
"""

import copy
import json
from pathlib import Path

import pytest
from pypdf import PdfReader

from resume import latex
from resume.bank import FactBank
from resume.latex import find_tectonic, pdf_lines
from resume.picker import pick
from resume.tailor import ResumeBuildError, tailor, write
from sample_postings import POSTINGS, job as sample_job

ROOT = Path(__file__).resolve().parent.parent
FACTS = ROOT / "resume" / "facts.json"
V7 = ROOT / "resumes" / "Manthanraj_analyst_resume__Copy__latest_7.pdf"

pytestmark = pytest.mark.skipif(find_tectonic() is None, reason="Tectonic (LaTeX engine) not installed")


@pytest.fixture(scope="module")
def bank():
    return FactBank.load(FACTS)


def _baseline(bank, kind="data_analyst"):
    j = sample_job(kind)
    return j, tailor(j, bank, pick(j, bank), baseline=True)


def _v7_content(doc):
    """v7's exact content: SQL-only languages line, its spelling, no JEE line."""
    doc.skill_lines[0] = ("Languages & Databases", "SQL (PostgreSQL, MySQL)")
    label, text = doc.skill_lines[-1]
    doc.skill_lines[-1] = (label, text.replace("Adaptability", "Adaptibility"))
    doc.achievements = [a for a in doc.achievements if not a.optional]
    return doc


# --- Test A ------------------------------------------------------------------


def test_a_generator_reproduces_the_v7_original(bank, tmp_path):
    _, doc = _baseline(bank)
    built = latex.build(_v7_content(doc), tmp_path / "v7")
    problems, _ = latex.check(built, doc)
    assert problems == []
    pages, original, _ = pdf_lines(V7)
    assert built.pages == pages == 1
    assert len(built.lines) == len(original) == 45
    # Since v7.3 the job title has a 2pt gap below it, so every line after it
    # (line 13, "Growth Marketing Associate") sits 2pt lower than in v7.
    for i, (o, g) in enumerate(zip(original, built.lines)):
        gap = 2.0 if i > 13 else 0.0
        assert abs(o[0] - gap - g[0]) <= 0.5, (o, g)  # baseline position, points
        assert abs(o[1] - g[1]) <= 0.5, (o, g)      # left edge
        assert o[2] == g[2], (o, g)                  # font size


def test_a_template_files_unchanged_compile_to_v7(tmp_path):
    work = tmp_path / "t"
    for rel in ("main.tex", "custom-commands.tex", "src/heading.tex", "src/education.tex", "src/summary.tex",
                "src/experience.tex", "src/projects.tex", "src/skills.tex", "src/achievements.tex",
                "src/socialEngagements.tex"):
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_bytes((latex.TEMPLATE_DIR / rel).read_bytes())
    pdf, _ = latex.compile_tex(work / "main.tex", find_tectonic())
    _, ours, _ = pdf_lines(pdf)
    _, original, _ = pdf_lines(V7)
    assert len(ours) == len(original)
    assert max(abs(a[0] - b[0]) for a, b in zip(ours, original)) <= 0.5


def test_a_copied_text_is_clean(bank, tmp_path):
    _, doc = _baseline(bank)
    built = latex.build(doc, tmp_path / "b")
    assert "‐" not in built.text                     # plain hyphens, ATS readable
    assert "linkedin.com/in/manthanraj-patil-a887a5255" in built.text
    assert "an SEO strategy that" in built.text           # spaces kept next to bold words


# --- Test B ------------------------------------------------------------------


def _layout(built):
    headings = sorted({(round(x, 1), size) for y, x, size, t in built.lines if size >= 11.9})
    lefts = sorted({round(x, 1) for _, x, _, _ in built.lines})
    sizes = sorted({size for _, _, size, _ in built.lines})
    return headings, lefts, sizes


def test_b_reordering_content_keeps_the_styling(bank, tmp_path):
    _, base = _baseline(bank)
    custom = copy.deepcopy(base)
    custom.experience[0]["bullets"].reverse()
    custom.projects.reverse()
    custom.certifications.reverse()
    a = latex.build(base, tmp_path / "a")
    b = latex.build(custom, tmp_path / "b")
    assert a.pages == b.pages == 1
    assert latex.check(b, custom)[0] == []
    assert _layout(a) == _layout(b)                       # same heading style, indents and sizes
    assert a.fonts == b.fonts
    # Same number of lines: nothing was squeezed or re-spaced.
    assert len(a.lines) == len(b.lines)


# --- Test C ------------------------------------------------------------------


def test_c_overflow_drops_the_jee_line_first(bank, tmp_path):
    j, doc = _baseline(bank)
    netflix = next(p for p in bank.projects if p["name"].startswith("Netflix"))
    from resume.tailor import ProjectPick

    doc.projects.append(ProjectPick(netflix["name"], netflix["url"], netflix["stack"], list(netflix["bullets"][:2])))
    path = write(j, doc, tmp_path, bank=bank)
    assert doc.fit_steps, "three projects should not fit; the overflow must be detected"
    assert doc.fit_steps[0] == "removed the optional JEE Advanced rank line"
    assert len(PdfReader(str(path)).pages) == 1
    text = PdfReader(str(path)).pages[0].extract_text()
    assert "JEE Advanced" not in text
    assert "netflix" in latex.norm(text)                    # relevant content kept ("fl" is a ligature)
    record = json.loads((tmp_path / "records" / f"{path.stem}.json").read_text(encoding="utf-8"))
    assert record["jee_line_removed"] is True and record["page_count"] == 1


def test_c_jee_line_kept_when_it_fits_and_never_added_back(bank, tmp_path):
    j, doc = _baseline(bank)
    path = write(j, doc, tmp_path / "with", bank=bank)
    assert "JEE Advanced 2022" in PdfReader(str(path)).pages[0].extract_text()
    j2, doc2 = _baseline(bank, "product_analyst")
    doc2.achievements = [a for a in doc2.achievements if not a.optional]
    path2 = write(j2, doc2, tmp_path / "without", bank=bank)
    assert "JEE" not in PdfReader(str(path2)).pages[0].extract_text()


def test_c_content_that_cannot_fit_fails_without_a_file(bank, tmp_path):
    j, doc = _baseline(bank)
    doc.experience[0]["bullets"] = doc.experience[0]["bullets"] * 5   # 20 bullets
    with pytest.raises(ResumeBuildError):
        write(j, doc, tmp_path)
    assert not list(tmp_path.glob("*.pdf"))
    log = (tmp_path / "resume_log.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(log[-1])["status"] == "failed"


# --- Test D ------------------------------------------------------------------


@pytest.mark.parametrize("kind", list(POSTINGS))
def test_d_each_role_gets_a_verified_one_page_resume(bank, tmp_path, kind):
    j = sample_job(kind)
    rec = pick(j, bank)
    doc = tailor(j, bank, rec)
    path = write(j, doc, tmp_path, rec=rec, bank=bank)
    text = PdfReader(str(path)).pages[0].extract_text()
    assert len(PdfReader(str(path)).pages) == 1
    assert bank.verify(doc.markdown) == [] and bank.verify_summary(doc.summary) == []
    for gap in rec.gaps:                                    # asked for, not in your resumes
        assert gap not in ("Python", "SQL")
        if gap in ("Snowflake", "JIRA", "Mixpanel/Amplitude", "Salesforce"):
            assert gap.split("/")[0] not in text
    record = doc.record
    assert record["status"] == "ok" and record["source_resume"] == rec.variant
    assert record["selection_reason"] and record["fit_score"] == rec.score
    assert len(record["all_scores"]) == 6


def test_d_selection_depends_on_the_role(bank):
    chosen = {kind: pick(sample_job(kind), bank).variant for kind in POSTINGS}
    assert chosen["data_analyst"] == "latest"              # the only resume with the Python/Pandas project
    assert chosen["business_analyst"] == "v4"               # BA and consulting positioning
    assert chosen["consulting_analyst"] == "v4"
    assert chosen["product_analyst"] in ("v5", "v6", "v7")  # product and SaaS metrics wording
    assert chosen["growth_analyst"] in ("v5", "v6", "v7")
    assert len(set(chosen.values())) >= 3


def test_d_python_posting_gets_the_python_project(bank):
    j = sample_job("data_analyst")
    doc = tailor(j, bank, pick(j, bank))
    assert "Netflix Content Analytics" in [p.name for p in doc.projects]


def test_d_gaps_are_reported_not_claimed(bank):
    rec = pick(sample_job("data_analyst"), bank)
    assert {"R", "Snowflake", "Statistics"} <= set(rec.gaps)
    doc = tailor(sample_job("data_analyst"), bank, rec)
    assert "Snowflake" not in doc.markdown


# --- escaping ----------------------------------------------------------------


def test_escape_handles_latex_specials():
    assert latex.escape("50% & $5 #1 a_b") == r"50\% \& \$5 \#1 a\_b"
    assert latex.styled("improving by 25% overall", ["25%"]) == r"improving by \textbf{25\%} overall"
    assert latex.styled("using GROUP BY, CTEs", code=["GROUP BY"]) == r"using \texttt{GROUP BY}, CTEs"
    assert latex.styled("on 10 pages and 100 rows", ["10"]) == r"on \textbf{10} pages and 100 rows"
