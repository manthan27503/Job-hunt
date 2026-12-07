"""Compare the classic resume engine with the content-library engine.

Same six representative postings (tests/sample_postings.py), same source-resume
pick, both engines, real PDFs. Every number below is measured the same way for
both engines:

  skills shown      supported skills the posting asks for that appear on the page
  required shown    the same, for required skills only
  duties shown      the posting's duties visible on the page, out of the duties
                    your evidence can show at all
  keywords used     the posting's words on the page, out of those your facts contain
  specificity       numbers + tools per experience/project bullet
  repeated facts    facts stated in more than one experience bullet (a result's
                    credits excepted)
  wording overlap   highest word overlap between two experience bullets
  gaps claimed      skills you do not have that appear on the page (must be 0)
  cross-job overlap how alike the summary + experience text is between different
                    postings (lower = more tailored)

Writes drafts/resume-demo/library-comparison/ (PDFs, comparison.json, REPORT.md).
Run: .venv\\Scripts\\python.exe tools\\compare_resume_engines.py
"""

from __future__ import annotations

import json
import shutil
import sys
from itertools import combinations
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from resume import library as L  # noqa: E402
from resume.bank import FactBank  # noqa: E402
from resume.compose import CREDIT_ATOMS  # noqa: E402
from resume.evidence import tokens  # noqa: E402
from resume.latex import pdf_lines  # noqa: E402
from resume.picker import bank_text, pick  # noqa: E402
from resume.requirements import RESPONSIBILITIES, SKILLS, find, shown  # noqa: E402
from resume.tailor import tailor, write  # noqa: E402
from resume.validate import _cue_hit, detect_tools  # noqa: E402
from sample_postings import POSTINGS, job as sample_job  # noqa: E402

OUT = ROOT / "drafts" / "resume-demo" / "library-comparison"
FACTS = ROOT / "resume" / "facts.json"


def _bullets(doc) -> tuple[list[str], list[str]]:
    exp = [b.text for e in doc.experience for b in e["bullets"]]
    proj = [b.text for p in doc.projects for b in p.bullets]
    return exp, proj


def _atoms_in(text: str, atoms) -> set[str]:
    tools = detect_tools(text)
    return {a.id for a in atoms.values()
            if a.owner == "predis" and a.family != "context" and _cue_hit(a, text, tools)}


def measure(kind: str, engine: str, doc, path: Path, rec, lib, bank) -> dict:
    from pypdf import PdfReader

    text = PdfReader(str(path)).pages[0].extract_text()
    req = rec.requirements
    supported = list(req.skills_supported)
    required = [s for s in req.skills_required if s in supported]
    exp, proj = _bullets(doc)

    possible_duties = set()
    for c in lib.approved():
        possible_duties |= set(c.competencies)
    duties = [d for d in req.responsibilities if d in possible_duties]
    duties_shown = [d for d in duties if find(RESPONSIBILITIES[d], text)]

    # Words compared by stem ("dashboards" = "dashboard"), and PDF kerning splits
    # ("T ableau") repaired, so the measure is fair to both engines.
    from resume.picker import clean_pdf_text
    from resume.validate import stem

    text = clean_pdf_text(text)
    fact_words = {stem(t) for t in tokens(bank_text(bank))}
    reachable = {stem(t) for t in req.terms if stem(t) in fact_words and len(t) > 3}
    page_words = {stem(t) for t in tokens(text)}

    per_bullet = []
    for b in exp + proj:
        nums = len(__import__("re").findall(r"\d[\d,]*\+?%?", b))
        per_bullet.append(nums + len(detect_tools(b)))

    atom_sets = [_atoms_in(b, lib.atoms) - CREDIT_ATOMS for b in exp]
    counts: dict[str, int] = {}
    for s in atom_sets:
        for a in s:
            counts[a] = counts.get(a, 0) + 1
    repeated = sorted(a for a, n in counts.items() if n > 1)
    overlap = max((L.jaccard(L.norm_tokens(a), L.norm_tokens(b)) for a, b in combinations(exp, 2)), default=0.0)

    _, lines, _ = pdf_lines(path)
    lowest = min(y for y, _, _, _ in lines) if lines else 0
    return {
        "posting": kind, "engine": engine, "pdf": str(path.relative_to(ROOT)),
        "pages": len(PdfReader(str(path)).pages), "checks": doc.record.get("format_checks"),
        "fit_steps": doc.fit_steps, "bottom_gap_pt": round(lowest, 1),
        "skills_shown": f"{sum(1 for s in supported if shown(s, text))}/{len(supported)}",
        "skills_shown_pct": round(100 * sum(1 for s in supported if shown(s, text)) / len(supported), 1) if supported else None,
        "required_shown_pct": round(100 * sum(1 for s in required if shown(s, text)) / len(required), 1) if required else None,
        "duties_shown": f"{len(duties_shown)}/{len(duties)}",
        "duties_shown_pct": round(100 * len(duties_shown) / len(duties), 1) if duties else None,
        "keywords_used_pct": round(100 * len(reachable & page_words) / len(reachable), 1) if reachable else None,
        "specificity_per_bullet": round(sum(per_bullet) / len(per_bullet), 2) if per_bullet else 0,
        "repeated_facts": repeated,
        "max_wording_overlap": round(overlap, 2),
        "gaps_claimed": [g for g in rec.gaps if find(SKILLS[g], text)],
        "summary": doc.summary,
        "experience": exp,
        "projects": [p.name for p in doc.projects],
        "skills_lines": [f"{lb}: {tx}" for lb, tx in doc.skill_lines],
    }


def main() -> None:
    bank = FactBank.load(FACTS)
    lib = L.load(bank, FACTS)
    if OUT.exists():
        shutil.rmtree(OUT)
    rows: list[dict] = []
    docs: dict[tuple[str, str], object] = {}
    for kind in POSTINGS:
        j = sample_job(kind)
        rec = pick(j, bank)
        for engine in ("classic", "library"):
            doc = tailor(j, bank, rec, library=lib if engine == "library" else None)
            path = write(j, doc, OUT / engine, rec=rec, bank=bank)
            rows.append(measure(kind, engine, doc, path, rec, lib, bank))
            docs[(kind, engine)] = doc
            print(f"{kind:20s} {engine:8s} {rows[-1]['pages']} page, {rows[-1]['checks']}")

    def cross(engine: str) -> float:
        texts = [set(tokens(" ".join([r["summary"]] + r["experience"]))) for r in rows if r["engine"] == engine]
        pairs = [L.jaccard(a, b) for a, b in combinations(texts, 2)]
        return round(sum(pairs) / len(pairs), 3)

    def avg(engine: str, key: str) -> float:
        vals = [r[key] for r in rows if r["engine"] == engine and r[key] is not None]
        return round(sum(vals) / len(vals), 1) if vals else 0.0

    summary = {}
    for engine in ("classic", "library"):
        summary[engine] = {
            "skills_shown_pct": avg(engine, "skills_shown_pct"),
            "required_shown_pct": avg(engine, "required_shown_pct"),
            "duties_shown_pct": avg(engine, "duties_shown_pct"),
            "keywords_used_pct": avg(engine, "keywords_used_pct"),
            "specificity_per_bullet": avg(engine, "specificity_per_bullet"),
            "repeated_facts_total": sum(len(r["repeated_facts"]) for r in rows if r["engine"] == engine),
            "max_wording_overlap_avg": round(sum(r["max_wording_overlap"] for r in rows if r["engine"] == engine) / len(POSTINGS), 2),
            "gaps_claimed_total": sum(len(r["gaps_claimed"]) for r in rows if r["engine"] == engine),
            "one_page_and_checks_passed": sum(1 for r in rows if r["engine"] == engine and r["pages"] == 1 and r["checks"] == "passed"),
            "cross_job_overlap": cross(engine),
            "distinct_summaries": len({r["summary"] for r in rows if r["engine"] == engine}),
            "distinct_experience_sets": len({tuple(sorted(r["experience"])) for r in rows if r["engine"] == engine}),
        }

    # The same evidence, worded for different postings (library engine).
    examples: dict[str, dict[str, str]] = {"A/B experiments": {}, "LLM enhancement": {}, "SEO strategy": {}}
    for kind in POSTINGS:
        doc = docs[(kind, "library")]
        for b in (b for e in doc.experience for b in e["bullets"]):
            c = lib.by_id(b.cid)
            fam = c.family if c else ""
            key = {"ab_test": "A/B experiments", "llm": "LLM enhancement", "seo_strategy": "SEO strategy"}.get(fam)
            if key and kind not in examples[key]:
                examples[key][kind] = b.text

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "comparison.json").write_text(json.dumps({"summary": summary, "rows": rows, "examples": examples},
                                                     indent=2, ensure_ascii=False), encoding="utf-8")
    md = ["# Classic vs content-library resume engine", "",
          "Six representative postings, same source-resume pick, both engines, real one-page PDFs.", "",
          "| measure | classic | library |", "|---|---|---|"]
    labels = [("one_page_and_checks_passed", "PDFs one page, all checks passed (of 6)"),
              ("skills_shown_pct", "supported skills shown, %"), ("required_shown_pct", "required skills shown, %"),
              ("duties_shown_pct", "posting duties shown, %"), ("keywords_used_pct", "posting keywords used, %"),
              ("specificity_per_bullet", "numbers + tools per bullet"), ("repeated_facts_total", "facts repeated across bullets"),
              ("max_wording_overlap_avg", "highest bullet-to-bullet overlap"), ("gaps_claimed_total", "missing skills claimed"),
              ("cross_job_overlap", "text overlap between different postings"),
              ("distinct_summaries", "different summaries (of 6)"), ("distinct_experience_sets", "different experience sections (of 6)")]
    for key, label in labels:
        md.append(f"| {label} | {summary['classic'][key]} | {summary['library'][key]} |")
    md += ["", "## Per posting", "", "| posting | engine | skills | duties | keywords % | repeated facts | fit steps |",
           "|---|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['posting']} | {r['engine']} | {r['skills_shown']} | {r['duties_shown']} | {r['keywords_used_pct']} | "
                  f"{', '.join(r['repeated_facts']) or '-'} | {'; '.join(r['fit_steps']) or '-'} |")
    md += ["", "## Same evidence, different postings (library engine)", ""]
    for key, per in examples.items():
        md += [f"### {key}", ""]
        for kind, text in per.items():
            md.append(f"- **{kind}**: {text}")
        md.append("")
    (OUT / "REPORT.md").write_text("\n".join(md), encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
