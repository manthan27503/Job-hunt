"""Build a tailored, one-page resume in your approved LaTeX template.

Two content engines:

  library (default when the content library is available): the wording comes
  from the resume content library (resume/library.py), many complete,
  evidence-checked candidates per section, chosen for the posting by
  resume/compose.py. New wording is allowed there; every line cites facts from
  facts.json and passed resume/validate.py, and is checked again here.

  classic (fallback, and the baseline for comparisons): content is SELECTED
  and ORDERED from the fact bank (facts.json, taken from your six PDFs).
  Nothing is written by the agent:

  * summary: your own summary sentences, in the order of the chosen source
    resume, plus a "Proficient in ..." sentence that names only tools from
    your resumes, the ones the posting asks for first
  * experience and project bullets: one of your own wordings per piece of
    work (the chosen resume's wording first), most relevant to the posting
    first
  * projects: the two that best match the posting, with their GitHub links
  * skills: the template's five one-line skill lines; slot 4 picks between
    your Product & Business, Visualization & Reporting and Business Analysis
    & Consulting lines; items the posting asks for come first in each line
  * certifications, then achievements (the JEE line is optional)

Before anything is written, verify() and verify_summary() re-check the
finished document and raise InventionError if a single line does not trace
back to the bank.

write() renders the PDF with your template (resume/latex.py), reads it back
and checks it. If it runs past one page, content is removed in this order
and the PDF rebuilt (order changed 2026-11-03 so the summary stays full longer):

  1. the optional achievement lines: JEE Advanced rank, then MathBee, then Organizer
  2. the least relevant certification (2 are kept)
  3. the Soft Skills line
  4. library: a shorter summary of nearly the same score
     (classic: the summary sentence that repeats another section)
  5. library: a shorter wording of the longest experience bullet
  6. the second bullet of the last project
  7. another certification (1 is kept)
  8. the second bullet of the first project
  9. the least relevant experience bullet (3 are kept)

A project marked only_if_asked in facts.json (Netflix: Python) is shown only
when the posting asks for that skill. The output file is named
Your_Name_Company_Role_Resume.pdf.

Fonts, sizes, margins and spacing are never changed to make it fit. If it
still does not fit, or any check fails, no file is delivered and the reason
is raised as ResumeBuildError.

If the page fits with room to spare (library engine, nothing removed), the
empty space at the bottom is filled (2026-10-30) with held-back content that
was already evidence-checked: a third bullet for a project, the project that
was left off, and one more line of skills you have that the page does not
show yet. The mix that fills the most space is chosen, the PDF is rebuilt and
checked again, and an addition that does not fit is taken back.

Your original PDFs in resumes/ are never modified.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
from dataclasses import dataclass, field
from itertools import combinations
from pathlib import Path

from core.clock import ist_stamp
from core.models import Job
from resume.bank import Bullet, FactBank, _key, split_skill_line
from resume.picker import Recommendation

# The A/B-testing scope conflict was resolved by you on 2026-10-23 in favour of
# version_b (v5, v6, v7). Disputed claims from any other source are left out
# so a tailored resume never contains both versions.
DISPUTE_VERSION = "v5,v6,v7"
TEMPLATE_SOURCE = "v5,v6,v7"          # wording of the approved template
MAX_FIT_STEPS = 13


class InventionError(RuntimeError):
    """Raised when a generated resume contains a claim not in the fact bank."""


class ResumeBuildError(RuntimeError):
    """Raised when no one-page PDF that passes every check could be built."""


@dataclass
class Block:
    kind: str                 # para, entry, bullet, skill
    text: str = ""
    right: str = ""
    sub: str = ""
    label: str = ""


@dataclass
class Section:
    heading: str
    blocks: list[Block] = field(default_factory=list)


@dataclass
class ProjectPick:
    name: str
    url: str
    stack: str
    bullets: list[Bullet]


@dataclass
class TailoredResume:
    name: str
    contact: str
    summary_parts: list[tuple[str, list[str]]]          # (sentence, phrases in bold)
    experience: list[dict]                               # company, title, dates, place, bullets
    projects: list[ProjectPick]
    skill_lines: list[tuple[str, str]]                   # (label, items)
    certifications: list[Bullet]
    achievements: list[Bullet]
    education: dict = field(default_factory=dict)
    job_id: str = ""
    target: str = ""          # "Role at Company", stored in PDF metadata only
    path: Path | None = None
    used_disputed: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    variant: str = ""
    changes: list[str] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    fit_steps: list[str] = field(default_factory=list)
    fill_steps: list[str] = field(default_factory=list)          # content added to fill a short page
    record: dict = field(default_factory=dict)
    redundant_summary: list[str] = field(default_factory=list)   # sentences that repeat other sections
    engine: str = "classic"                                      # classic or library
    composition: dict = field(default_factory=dict)              # library: what was chosen and why
    alternates: dict = field(default_factory=dict)               # library: shorter options for fitting
    extra_claims: set = field(default_factory=set)               # library: approved candidate texts (normalised)
    extra_skills: set = field(default_factory=set)               # library: evidence-backed skill items
    summary_id: str = ""

    @property
    def summary(self) -> str:
        return " ".join(t for t, _ in self.summary_parts)

    @property
    def jee_removed(self) -> bool:
        return any("JEE" in s for s in self.fit_steps)

    def claims(self) -> list[str]:
        """Every claim placed on the page, for the read-back check."""
        out = [t for t, _ in self.summary_parts]
        for e in self.experience:
            out += [b.text for b in e["bullets"]]
        for p in self.projects:
            out += [p.name] + [b.text for b in p.bullets]
        out += [text for _, text in self.skill_lines]
        out += [b.text for b in self.certifications + self.achievements]
        return out

    @property
    def sections(self) -> list[Section]:
        secs = [Section("Education", [Block(
            "entry", self.education.get("institute", ""), right=self.education.get("dates", ""),
            sub=f"{self.education.get('degree', '')} (GPA: {self.education.get('gpa', '')}) | {self.education.get('place', '')}",
        )])]
        secs.append(Section("Summary", [Block("para", self.summary)]))
        exp: list[Block] = []
        for e in self.experience:
            exp.append(Block("entry", e.get("company", ""), right=e.get("dates", ""),
                             sub=f"{e.get('title', '')} | {e.get('place', '')}"))
            exp += [Block("bullet", b.text) for b in e["bullets"]]
        secs.append(Section("Experience", exp))
        proj: list[Block] = []
        for p in self.projects:
            proj.append(Block("entry", p.name, right=p.stack))
            proj += [Block("bullet", b.text) for b in p.bullets]
        secs.append(Section("Projects", proj))
        secs.append(Section("Skills & Technologies", [Block("skill", t, label=lb) for lb, t in self.skill_lines]))
        secs.append(Section("Certifications", [Block("bullet", b.text) for b in self.certifications]))
        secs.append(Section("Achievements and Social-Engagement", [Block("bullet", b.text) for b in self.achievements]))
        return secs

    @property
    def markdown(self) -> str:
        return render_markdown(self)


# --- ranking ------------------------------------------------------------------

_STOP = set(
    "the and for with from that this your you our are will have has into across using "
    "able work team role data business skills experience strong good years year".split()
)


def _job_terms(job: Job) -> set[str]:
    words = re.findall(r"[a-z][a-z+/#.-]{2,}", f"{job.role} {job.description}".lower())
    return {w.strip(".") for w in words if w not in _STOP}


def _relevance(b: Bullet, wanted: set[str], terms: set[str]) -> int:
    words = set(re.findall(r"[a-z][a-z+/#.-]{2,}", b.text.lower()))
    return 3 * b.matches(wanted) + len(words & terms)


def _rank(bullets: list[Bullet], wanted: set[str], limit: int, terms: set[str] | None = None) -> list[Bullet]:
    """Most relevant first, stable within equal relevance. Disputed bullets sink."""
    terms = terms or set()
    scored = [
        (_relevance(b, wanted, terms), 0 if not b.disputed else -1, -i, b)
        for i, b in enumerate(bullets)
    ]
    scored.sort(key=lambda t: (-t[0], -t[1], t[2]))
    return [t[3] for t in scored[:limit]]


def _one_per_group(bullets: list[Bullet], variant: str) -> list[Bullet]:
    """Keep one wording per piece of work: the chosen resume's wording, else the
    template's, else the first. Order follows the first bullet of each group."""
    groups: dict[str, list[Bullet]] = {}
    order: list[str] = []
    for i, b in enumerate(bullets):
        g = b.group or f"_{i}"
        if g not in groups:
            groups[g] = []
            order.append(g)
        groups[g].append(b)

    def pref(b: Bullet) -> int:
        src = [s.strip() for s in b.source.split(",")]
        if variant and variant in src:
            return 0
        if b.source == TEMPLATE_SOURCE:
            return 1
        return 2

    return [min(groups[g], key=pref) for g in order]


def _usable(bullets: list[Bullet]) -> list[Bullet]:
    return [b for b in bullets if not b.disputed or b.source == DISPUTE_VERSION]


# Tools for the summary's "Proficient in ..." sentence: (as written, skill key).
PROFICIENT = [
    ("SQL", "SQL"), ("Python (Pandas, NumPy)", "Python"), ("Power BI", "Power BI"),
    ("Tableau", "Tableau"), ("Excel", "Excel"), ("Looker Studio", "Looker Studio"),
    ("Google Analytics 4", "Google Analytics"), ("PowerPoint", "PowerPoint"),
]
PROFICIENT_DEFAULT = ["SQL", "Python (Pandas, NumPy)", "Power BI", "Tableau", "Excel"]

SUMMARY_PLANS = {
    "v4": ["intro_b", "predis_b", "@skills", "leadership"],
    "default": ["intro_a", "predis_b", "projects", "@skills"],
}
# Summary sentences that only repeat another section; the first to go when
# the page is full (after the JEE line).
REDUNDANT_SUMMARY_IDS = ("leadership", "projects")


def matched_skill_items(bank: FactBank, job: Job, limit: int = 8) -> list[str]:
    """Skills from your resumes that the posting mentions, best first."""
    text = f" {re.sub(r'[^a-z0-9+#/ ]+', ' ', f'{job.role} {job.description}'.lower())} "
    hits: list[str] = []
    heads: set[str] = set()
    for item in bank.skill_items():
        head, _, inner = item.partition("(")
        head_key = re.sub(r"^ms\s+", "", _key(head))
        if head_key in heads:
            continue
        names = [head] + [p for p in inner.rstrip(")").split(",") if p.strip()]
        for name in names:
            k = " ".join(re.sub(r"[^a-z0-9+#/ ]+", " ", name.lower()).split())
            if k and len(k) >= 2 and f" {k} " in text:
                hits.append(item)
                heads.add(head_key)
                break
    soft = set(split_skill_line(bank.skills.get("soft_skills", "")))
    hits.sort(key=lambda i: i in soft)
    return hits[:limit]


def proficient_sentence(asked: list[str]) -> str:
    """'Proficient in SQL, Python (Pandas, NumPy), Power BI, Tableau, and Excel.'
    Tools the posting asks for come first; only tools from your resumes."""
    by_key = {k: shown for shown, k in PROFICIENT}
    items = [by_key[s] for s in asked if s in by_key]
    for d in PROFICIENT_DEFAULT:
        if d not in items:
            items.append(d)
    items = items[:5]
    return f"Proficient in {', '.join(items[:-1])}, and {items[-1]}."


def build_summary(bank: FactBank, families: list[str], job: Job, variant: str = "", asked: list[str] | None = None) -> str:
    """Your summary sentences in the chosen resume's order, plus the skills sentence."""
    by_id = {s["id"]: s for s in bank.summaries if s.get("id")}
    plan = SUMMARY_PLANS.get(variant, SUMMARY_PLANS["default"])
    out: list[str] = []
    for sid in plan:
        if sid == "@skills":
            out.append(proficient_sentence(asked or []))
        elif sid in by_id:
            out.append(by_id[sid]["text"])
    return " ".join(out)


def _split_sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text.strip()) if s.strip()]


def _skill_lines(bank: FactBank, asked: list[str], families: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    from resume.requirements import SKILLS, find

    changes: list[str] = []
    slots: dict[int, list[dict]] = {}
    for ln in bank.skill_lines:
        slots.setdefault(int(ln.get("slot", 9)), []).append(ln)
    out = []
    # Lines that never change, so an alternative only earns credit for
    # posting skills that no other line already shows.
    fixed = " ".join(opts[0]["text"] for opts in slots.values() if len(opts) == 1)
    for slot in sorted(slots):
        options = slots[slot]

        def fit(ln: dict) -> tuple:
            new = sum(1 for s in asked if find(SKILLS[s], ln["text"]) and not find(SKILLS[s], fixed))
            fam = len(set(ln.get("tags", [])) & set(families[:1]))
            return (new, fam, bool(ln.get("default")))

        best = max(options, key=fit)
        if not best.get("default"):
            changes.append(f"skills line '{best['label']}' used instead of the template's slot-{slot} line")
        items = split_skill_line(best["text"])
        front = [i for i in items if any(find(SKILLS[s], i) for s in asked)]
        if front and front != items[:len(front)]:
            items = front + [i for i in items if i not in front]
            changes.append(f"'{best['label']}': items the posting asks for moved first")
        out.append((best["label"], ", ".join(items) + "."))
    return out, changes


def tailor(job: Job, bank: FactBank, rec: Recommendation, baseline: bool = False,
           library=None, llm=None) -> TailoredResume:
    """Build the content for this job. With a content library (and not
    baseline) the library engine writes it; otherwise the classic engine
    selects and orders your own sentences. baseline=True reproduces the
    template's own content and order (used to test the layout)."""
    if library is not None and not baseline:
        return tailor_from_library(job, bank, rec, library, llm=llm)
    return _tailor_classic(job, bank, rec, baseline)


def _tailor_classic(job: Job, bank: FactBank, rec: Recommendation, baseline: bool = False) -> TailoredResume:
    families = rec.families or ["ba"]
    wanted = set(families)
    terms = _job_terms(job)
    req = rec.requirements
    asked = list(getattr(req, "skills_supported", []) or [])
    variant = "" if baseline else rec.variant
    changes: list[str] = []
    omitted: list[str] = []

    ident = bank.identity
    contact = " | ".join(x for x in (ident.get("phone"), ident.get("email"), ident.get("linkedin"), ident.get("github")) if x)

    # Summary
    summary = build_summary(bank, families, job, variant, [] if baseline else asked)
    bold_of = {s["text"]: list(s.get("bold", [])) for s in bank.summaries}
    parts = [(s, bold_of.get(s, [])) for s in _split_sentences(summary)]
    if variant == "v4":
        changes.append("summary follows v4 (Business Analyst / consulting positioning), with the resolved Predis.ai wording")

    # Experience
    disputed_used = [t for t, _ in parts if any(s.get("disputed") and s["text"] == t for s in bank.summaries)]
    experience = []
    for exp in bank.experience:
        pool_b = _usable(exp["bullets"])
        if baseline:   # the template's own content only, not lines you added later
            pool_b = [b for b in pool_b if not b.source.startswith("user:")]
        chosen = _one_per_group(pool_b, variant)
        if not baseline:
            ranked = _rank(chosen, wanted, len(chosen), terms)
            if [b.text for b in ranked] != [b.text for b in chosen]:
                changes.append(f"{exp.get('company')}: bullets reordered, most relevant to the posting first")
            chosen = ranked
        disputed_used += [b.text for b in chosen if b.disputed]
        experience.append({
            "company": exp.get("company", ""), "title": exp.get("title", ""),
            "dates": exp.get("dates", ""), "place": exp.get("place", ""), "bullets": chosen,
        })

    # Projects: two, the chosen resume's own projects get a head start.
    own = set(bank.variants.get(rec.variant, {}).get("projects", [])) if not baseline else set()
    from resume.requirements import SKILLS, find

    def proj_score(p: dict) -> float:
        rel = sum(_relevance(b, wanted, terms) for b in _usable(p["bullets"]))
        tools = sum(3 for s in asked if find(SKILLS[s], f"{p.get('name', '')} {p.get('stack', '')}"))
        return rel + tools + (6 if p.get("name") in own else 0)

    # A project with `only_if_asked` (Netflix: Python) appears only when the posting asks for it.
    pool = [p for p in bank.projects if not p.get("only_if_asked") or any(s in asked for s in p["only_if_asked"])] \
        if not baseline else [p for p in bank.projects if p.get("name") in ("Pizza Sales Analysis", "Spotify Data Analytics")]
    ranked_p = pool if baseline else sorted(pool, key=lambda p: -proj_score(p))
    projects = []
    for p in ranked_p[:2]:
        bl = _one_per_group(_usable(p["bullets"]), variant)
        bl = bl[:2] if baseline else _rank(bl, wanted, 2, terms)
        projects.append(ProjectPick(p.get("name", ""), p.get("url", ""), p.get("display_stack") or p.get("stack", ""), bl))
    if not baseline:
        default_names = ["Pizza Sales Analysis", "Spotify Data Analytics"]
        names = [p.name for p in projects]
        if names != default_names:
            changes.append(f"projects shown: {', '.join(names)} (template: {', '.join(default_names)})")
        omitted += [f"project '{p.get('name')}' (less relevant to this posting)" for p in ranked_p[2:]]

    # Skills
    if baseline:
        lines = [(ln["label"], ln["text"]) for ln in bank.skill_lines if ln.get("default")]
    else:
        lines, skill_changes = _skill_lines(bank, asked, families)
        changes += skill_changes

    # Certifications and achievements
    certs = list(bank.certifications) if baseline else _rank(bank.certifications, wanted, len(bank.certifications), terms)
    # The template's own content is the PR and JEE lines; later additions only in tailored resumes.
    ach = _achievement_order([b for b in bank.achievements if not b.optional or b.drop_order <= 1] if baseline
                             else bank.achievements)

    doc = TailoredResume(
        name=ident.get("name", ""),
        contact=contact,
        summary_parts=parts,
        experience=experience,
        projects=projects,
        skill_lines=lines,
        certifications=certs,
        achievements=ach,
        education=dict(bank.education),
        job_id=job.job_id,
        target=f"{job.role} at {job.company}",
        used_disputed=disputed_used,
        keywords=matched_skill_items(bank, job),
        variant=rec.variant,
        changes=changes,
        omitted=omitted,
        redundant_summary=[s["text"] for s in bank.summaries if s.get("id") in REDUNDANT_SUMMARY_IDS],
    )
    _verify(doc, bank)
    return doc


# --- the library engine --------------------------------------------------------

KEY_PHRASES = ("SEO strategy", "A/B experiments", "A/B testing", "A/B tests", "LLM-driven analysis",
               "LLM-driven automation")


def _bold(text: str, metrics: list[str], section: str) -> list[str]:
    """Bold in the template's style: the institute and the numbers in the
    summary; one key phrase plus the numbers (with their unit) in experience;
    nothing in project bullets."""
    if section == "project":
        return []
    out: list[str] = []
    if section == "summary":
        if "IIT (ISM) Dhanbad" in text:
            out.append("IIT (ISM) Dhanbad")
        # "10", "30+", "25%", "20,000+" as in the template; not the "30" of "30-member"
        return out + [m for m in dict.fromkeys(metrics) if re.search(rf"(?<![\w]){re.escape(m)}(?![\w-])", text)]
    phrase = next((p for p in KEY_PHRASES if p in text), "")
    if phrase:
        out.append(phrase)
    for m in metrics:
        unit = re.search(rf"(?<![\w]){re.escape(m)} (pages|tracks|titles)\b", text)
        out.append(unit.group(0) if unit else m)
    return out


def _bullet(c, section: str) -> Bullet:
    return Bullet(text=c.text, tags=list(c.job_families), source=f"library:{c.id}", group=c.family,
                  bold=_bold(c.text, c.metrics, section), code=["GROUP BY"] if "GROUP BY" in c.text else [],
                  cid=c.id)


def _skill_config_lines(cand, asked: list[str]) -> tuple[list[tuple[str, str]], list[str]]:
    from resume.requirements import SKILLS, find

    out, changes = [], []
    for ln in cand.lines:
        items = list(ln["items"])
        front = [i for i in items if any(find(SKILLS[s], i) for s in asked)]
        if front and front != items[:len(front)]:
            items = front + [i for i in items if i not in front]
            changes.append(f"'{ln['label']}': items the posting asks for moved first")
        out.append((ln["label"], ", ".join(items) + "."))
    return out, changes


def tailor_from_library(job: Job, bank: FactBank, rec: Recommendation, library, llm=None) -> TailoredResume:
    """Choose the strongest evidence-backed wording for this posting."""
    from resume import library as L
    from resume.compose import compose
    from resume.validate import sentences

    req = rec.requirements
    comp = compose(job, req, library, llm=llm, bank=bank)
    if comp.summary is None or not comp.experience:
        raise InventionError("content library has no approved summary or experience bullets")

    # Re-check every chosen line against today's facts before it can be used.
    chosen = [comp.summary.cand] + [s.cand for s in comp.experience] + \
             [s.cand for _, items in comp.projects for s in items] + ([comp.skills.cand] if comp.skills else [])
    for c in chosen:
        fresh = L.Candidate(**{k: getattr(c, k) for k in L.Candidate.__dataclass_fields__})
        L.validate(fresh, library.atoms, bank)
        if not fresh.approved:
            raise InventionError(f"library line {c.id} no longer passes the evidence check: {fresh.errors[:2]}")

    families = rec.families or ["ba"]
    wanted = set(families)
    terms = _job_terms(job)
    asked = list(getattr(req, "skills_supported", []) or [])
    ident = bank.identity
    contact = " | ".join(x for x in (ident.get("phone"), ident.get("email"), ident.get("linkedin"), ident.get("github")) if x)

    s = comp.summary.cand
    parts = [(t, _bold(t, s.metrics, "summary")) for t in sentences(s.text)]

    exp_head = bank.experience[0] if bank.experience else {}
    experience = [{
        "company": exp_head.get("company", ""), "title": exp_head.get("title", ""),
        "dates": exp_head.get("dates", ""), "place": exp_head.get("place", ""),
        "bullets": [_bullet(x.cand, "experience") for x in comp.experience],
    }]

    by_name = {p.get("name"): p for p in bank.projects}
    projects = []
    for name, items in comp.projects:
        p = by_name.get(name, {})
        projects.append(ProjectPick(name, p.get("url", ""), p.get("display_stack") or p.get("stack", ""),
                                    [_bullet(x.cand, "project") for x in items]))

    changes = [f"summary {s.id} ({comp.summary.total}/100): " + "; ".join(comp.summary.reasons[:3])]
    changes += [f"experience {x.cand.id} ({x.total}/100): " + "; ".join(x.reasons[:3]) for x in comp.experience]
    changes += [f"project {name}: " + ", ".join(f"{x.cand.id} ({x.total})" for x in items) for name, items in comp.projects]
    if comp.skills:
        lines, skill_changes = _skill_config_lines(comp.skills.cand, asked)
        changes.append(f"skills {comp.skills.cand.id} ({comp.skills.total}/100): {comp.skills.cand.family}")
        changes += skill_changes
    else:
        lines, skill_changes = _skill_lines(bank, asked, families)
        changes += skill_changes
    shown_names = {name for name, _ in comp.projects}
    omitted = [f"project '{p.get('name')}' (less relevant to this posting)" for p in bank.projects
               if p.get("name") not in shown_names]

    certs = _rank(bank.certifications, wanted, len(bank.certifications), terms)
    ach = _achievement_order(bank.achievements)

    extra ={_key(c.text) for c in library.approved() if c.text}
    extra.add(_key(s.text))   # a fuller summary (compose._extend_summary), re-validated above
    extra_skills = set()
    for c in library.approved("skills"):
        for ln in c.lines:
            extra_skills |= set(ln.get("items", []))

    alternates = {
        "summary": [(a.cand.text, a.cand.metrics, a.cand.id, a.total) for a in comp.summary_alternates],
        "experience": {cid: [(a.cand.text, a.cand.metrics, a.cand.id, a.total, a.cand.job_families, a.cand.family)
                             for a in alts] for cid, alts in comp.experience_alternates.items()},
        "scores": {x.cand.id: x.total for x in comp.experience} | {s.id: comp.summary.total},
        "fill": _fill_content(comp, job, bank, by_name),
    }
    doc = TailoredResume(
        name=ident.get("name", ""), contact=contact, summary_parts=parts, experience=experience,
        projects=projects, skill_lines=lines, certifications=certs, achievements=ach,
        education=dict(bank.education), job_id=job.job_id, target=f"{job.role} at {job.company}",
        keywords=comp.keywords, variant=rec.variant, changes=changes, omitted=omitted,
        engine="library", composition=comp.record(), alternates=alternates,
        extra_claims=extra, extra_skills=extra_skills, summary_id=s.id,
    )
    _verify(doc, bank)
    return doc


EXTRA_SKILLS_LABEL = "Additional Skills"
SOFT_LABELS = ("Soft Skills", "Professional Skills")


def _fill_content(comp, job: Job, bank: FactBank, by_name: dict) -> dict:
    """Held-back, evidence-checked content for a page that ends short."""
    from resume.evidence import skill_item_ok
    from resume.validate import SKILL_EXTRA

    projects = {name: [_bullet(x.cand, "project") for x in trio] for name, trio in comp.fill_projects.items()}
    spare = []
    for name, pair in comp.spare_projects:
        p = by_name.get(name, {})
        spare.append(ProjectPick(name, p.get("url", ""), p.get("display_stack") or p.get("stack", ""),
                                 [_bullet(x.cand, "project") for x in pair]))

    # Skill items from the configurations that suit this posting best, the
    # ones the posting names first. Each must be a skill your resumes show.
    text = f" {re.sub(r'[^a-z0-9+#/ ]+', ' ', f'{job.role} {job.description}'.lower())} "
    items: list[str] = []
    for s in comp.skills_ranked[:8]:
        for ln in s.cand.lines:
            if ln.get("label") in SOFT_LABELS:
                continue
            for it in ln.get("items", []):
                if it not in items and skill_item_ok(it, bank, SKILL_EXTRA):
                    items.append(it)

    def named(item: str) -> bool:
        head, _, inner = item.partition("(")
        for name in [head] + inner.rstrip(")").split(","):
            k = " ".join(re.sub(r"[^a-z0-9+#/ ]+", " ", name.lower()).split())
            if len(k) >= 2 and f" {k} " in text:
                return True
        return False

    items.sort(key=lambda i: not named(i))   # stable: config order within each group
    return {"projects": projects, "spare": spare, "skills": items}


def _achievement_order(items: list[Bullet]) -> list[Bullet]:
    """Required lines first, then the optional ones, the last to be dropped
    first (Organizer, MathBee, then the JEE line, which is dropped first)."""
    return sorted(items, key=lambda b: (b.optional, -b.drop_order if b.optional else 0))


def _verify(doc: TailoredResume, bank: FactBank) -> None:
    """The guarantee. Anything that did not come from the bank, or from the
    evidence-checked content library, stops the write."""
    invented = bank.verify(doc.markdown, doc.extra_claims, doc.extra_skills) + \
        bank.verify_summary(doc.summary, doc.extra_claims)
    if invented:
        raise InventionError(
            "Tailored resume contained claims not found in the fact bank: " + " | ".join(invented[:3])
        )


def render_markdown(doc: TailoredResume) -> str:
    lines = [f"# {doc.name}", "", doc.contact, ""]
    for sec in doc.sections:
        lines += [f"## {sec.heading}", ""]
        for b in sec.blocks:
            if b.kind == "para":
                lines += [b.text, ""]
            elif b.kind == "entry":
                lines.append(f"**{b.text}** | {b.right}  " if b.right else f"**{b.text}**")
                if b.sub:
                    lines.append(b.sub)
                lines.append("")
            elif b.kind == "bullet":
                lines.append(f"- {b.text}")
            elif b.kind == "skill":
                lines.append(f"- **{b.label}:** {b.text}")
        lines.append("")
    return "\n".join(lines)


# --- fitting on one page --------------------------------------------------------


def _fit_steps(doc: TailoredResume):
    """Content to remove, lowest priority first. Each step returns a description,
    or None when it has nothing to remove."""

    def drop_optional(rank: int):
        """Optional achievement lines in the order facts.json gives (drop_order):
        the JEE line first, then MathBee, then Organizer."""
        def step():
            opts = sorted((b for b in doc.achievements if b.optional), key=lambda b: b.drop_order)
            pick = [b for b in opts if b.drop_order == rank] or ([] if rank else opts[:1])
            if not pick:
                return None
            b = pick[0]
            doc.achievements.remove(b)
            if "JEE" in b.text:
                return "removed the optional JEE Advanced rank line"
            return f"removed the optional achievement line '{b.text[:40]}...'"
        return step

    def drop_cert(keep: int):
        def step():
            if len(doc.certifications) > keep:
                b = doc.certifications.pop()
                return f"removed certification '{b.text.split(':')[0]}'"
            return None
        return step

    def drop_soft_skills():
        for i, (label, _) in enumerate(doc.skill_lines):
            if label == "Soft Skills":
                doc.skill_lines.pop(i)
                return "removed the Soft Skills line"
        return None

    def drop_summary_sentence():
        """The summary sentence that only repeats another section (your
        projects, or the PR role and certifications)."""
        for i, (t, _) in enumerate(doc.summary_parts):
            if t in doc.redundant_summary:
                doc.summary_parts.pop(i)
                return f"removed summary sentence repeated elsewhere on the page: '{t[:40]}...'"
        return None

    def drop_project_bullet(which: int):
        def step():
            if doc.projects:
                p = doc.projects[which]
                if len(p.bullets) > 1:
                    b = p.bullets.pop()
                    return f"removed a {p.name} bullet: '{b.text[:40]}...'"
            return None
        return step

    def drop_exp_bullet():
        for e in doc.experience:
            if len(e["bullets"]) > 3:
                b = e["bullets"].pop()
                return f"removed the least relevant experience bullet: '{b.text[:40]}...'"
        return None

    def shorter_summary():
        """Library: a summary at least 12% shorter that scores nearly as well."""
        from resume.validate import sentences

        alts = doc.alternates.get("summary") or []
        current = doc.summary
        best = doc.alternates.get("scores", {}).get(doc.summary_id, 0)
        for text, metrics, cid, sc in alts:
            if len(text) <= 0.88 * len(current) and sc >= 0.85 * best:
                doc.summary_parts = [(t, _bold(t, metrics, "summary")) for t in sentences(text)]
                doc.changes.append(f"summary {cid} used instead of {doc.summary_id} to fit one page")
                old, doc.summary_id = doc.summary_id, cid
                return f"used a shorter summary ({cid} instead of {old}, {len(text)} vs {len(current)} chars)"
        return None

    def shorter_bullet():
        """Library: the longest experience bullet in a shorter wording of the same work."""
        options = doc.alternates.get("experience") or {}
        scores = doc.alternates.get("scores", {})
        for e in doc.experience:
            for i, b in sorted(enumerate(e["bullets"]), key=lambda t: -len(t[1].text)):
                for text, metrics, cid, sc, fams, fam in options.get(b.cid, []):
                    if sc >= 0.8 * scores.get(b.cid, 0) and len(text) < len(b.text) - 20:
                        nb = Bullet(text=text, tags=list(fams), source=f"library:{cid}", group=fam,
                                    bold=_bold(text, metrics, "experience"), cid=cid)
                        e["bullets"][i] = nb
                        return f"used a shorter wording of an experience bullet ({cid} instead of {b.cid})"
        return None

    # 2026-11-03: the summary is kept whole for longer (you asked for fuller
    # summaries); optional achievements, a certification and the Soft Skills
    # line go before it is shortened.
    return [drop_optional(1), drop_optional(2), drop_optional(3), drop_optional(0), drop_cert(2), drop_soft_skills,
            shorter_summary, drop_summary_sentence, shorter_bullet,
            drop_project_bullet(-1), drop_cert(1), drop_project_bullet(0), drop_exp_bullet]


# --- filling a short page -------------------------------------------------------

# Measured on the v7 template: a one-line bullet or skills line, and a project
# block (heading plus two bullets). A full page ends with its last baseline
# about 38pt above the bottom edge.
BULLET_PT = 13.3
SKILL_LINE_PT = 12.0
PROJECT_PT = 48.5
FILL_FLOOR_PT = 38.0
FILL_ATTEMPTS = 3


def _skill_keys(text: str) -> set[str]:
    """Keys of every skill named in a skills line, sub-items included."""
    keys = set()
    for item in split_skill_line(text.rstrip(".")):
        head, _, inner = item.partition("(")
        for name in [head] + inner.rstrip(")").split(","):
            k = re.sub(r"^ms\s+", "", _key(name))
            if k:
                keys.add(k)
    return keys


def _extra_skill_line(doc: TailoredResume) -> tuple[str, str] | None:
    """One more line of skills you have that the page does not show yet."""
    from resume.validate import SKILL_LINE_CHARS

    shown = set()
    for _, text in doc.skill_lines:
        shown |= _skill_keys(text)
    picked: list[str] = []
    for item in (doc.alternates.get("fill") or {}).get("skills", []):
        keys = _skill_keys(item)
        if not keys or keys & shown:
            continue
        line = f"{EXTRA_SKILLS_LABEL}: {', '.join(picked + [item])}."
        if len(line) > SKILL_LINE_CHARS:
            continue
        picked.append(item)
        shown |= keys
    return (EXTRA_SKILLS_LABEL, ", ".join(picked) + ".") if len(picked) >= 3 else None


def _fill_options(doc: TailoredResume) -> list[tuple[str, float, object, str]]:
    """(description, estimated height in pt, apply, group) for each addition, in
    the order of preference: third project bullets, the left-off project (two
    or three bullets; one group, so only one of them), skills."""
    fill = doc.alternates.get("fill") or {}
    opts: list[tuple[str, float, object, str]] = []
    for p in doc.projects:
        trio = (fill.get("projects") or {}).get(p.name)
        if not trio or len(trio) <= len(p.bullets) or {b.text for b in p.bullets} >= {b.text for b in trio}:
            continue
        new = [b for b in trio if b.text not in {x.text for x in p.bullets}]

        def apply(name=p.name, trio=trio):
            for q in doc.projects:
                if q.name == name:
                    q.bullets = [copy.copy(b) for b in trio]
        opts.append((f"added a third {p.name} bullet: '{new[0].text[:50]}...'",
                     BULLET_PT * (len(trio) - len(p.bullets)), apply, p.name))
    shown = {p.name for p in doc.projects}
    spare = next((p for p in fill.get("spare") or [] if p.name not in shown), None)
    if spare is not None:
        trio = (fill.get("projects") or {}).get(spare.name)
        versions = [spare] + ([ProjectPick(spare.name, spare.url, spare.stack, list(trio))]
                              if trio and len(trio) > len(spare.bullets) else [])
        for version in versions:
            def add_project(p=version):
                doc.projects.append(copy.deepcopy(p))
                doc.omitted = [o for o in doc.omitted if f"'{p.name}'" not in o]
            opts.append((f"added project '{version.name}' ({len(version.bullets)} bullets)",
                         PROJECT_PT + BULLET_PT * (len(version.bullets) - 2), add_project, "spare"))
    line = _extra_skill_line(doc)
    if line is not None:
        def add_line(line=line):
            at = next((i for i, (lb, _) in enumerate(doc.skill_lines) if lb in SOFT_LABELS), len(doc.skill_lines))
            doc.skill_lines.insert(at, line)
        opts.append((f"added skills line '{line[0]}: {line[1][:60]}...'", SKILL_LINE_PT, add_line, "skills"))
    return opts


def _fill_page(doc: TailoredResume, b, work: Path, tectonic: Path | None):
    """Fill the empty space under a page that passed every check. Returns the
    build to use: the filled one if it passes, else the original."""
    from resume import latex

    if doc.fit_steps or not b.lines:
        return b
    opts = _fill_options(doc)
    budget = min(y for y, *_ in b.lines) - FILL_FLOOR_PT
    if not opts or budget < min(o[1] for o in opts):
        return b
    saved = copy.deepcopy((doc.projects, doc.skill_lines, doc.omitted))
    subsets = [c for r in range(len(opts), 0, -1) for c in combinations(range(len(opts)), r)
               if len({opts[i][3] for i in c}) == len(c)]
    for _ in range(FILL_ATTEMPTS):
        fitting = [c for c in subsets if sum(opts[i][1] for i in c) <= budget]
        if not fitting:
            break
        # Most space filled; on a tie, the additions earlier in the order of preference.
        combo = max(fitting, key=lambda c: (round(sum(opts[i][1] for i in c), 1), tuple(-i for i in c)))
        for i in combo:
            opts[i][2]()
        nb = latex.build(doc, work, tectonic)
        problems, _ = latex.check(nb, doc)
        if not problems:
            doc.fill_steps = [opts[i][0] for i in combo]
            doc.changes += [f"page fill: {s}" for s in doc.fill_steps]
            return nb
        # Did not fit: anything at least this large will not fit either.
        budget = sum(opts[i][1] for i in combo) - 0.1
        doc.projects, doc.skill_lines, doc.omitted = copy.deepcopy(saved)
    doc.projects, doc.skill_lines, doc.omitted = copy.deepcopy(saved)
    return latex.build(doc, work, tectonic)


def output_name(job: Job, when: str | None = None, name: str = "") -> str:
    """Your_Name_Company_Role_Resume.pdf, filesystem safe and readable.
    `name` is the candidate's name from facts.json; without it the file
    starts with the company. (`when` is accepted for compatibility and ignored.)"""
    def part(text: str, limit: int) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:limit] or "x"

    person = re.sub(r"[^A-Za-z0-9]+", "_", name or "").strip("_")[:40]
    prefix = f"{person}_" if person else ""
    return f"{prefix}{part(job.company, 30)}_{part(job.role, 50)}_Resume.pdf"


def _record(job: Job, doc: TailoredResume, rec: Recommendation | None, build, path: Path | None,
            problems: list[str], warnings: list[str], status: str) -> dict:
    req = getattr(rec, "requirements", None) if rec else None
    library_part = {}
    if doc.engine == "library":
        comp = doc.composition or {}
        library_part = {
            "content_engine": "library",
            "selected_content": {k: comp.get(k) for k in ("summary", "experience", "projects", "skills")},
            "summary_runners_up": comp.get("summary_runners_up", []),
            "requirements_shown_on_page": comp.get("requirements_addressed", {}),
            "requirements_not_shown": comp.get("requirements_not_shown", []),
            "keywords_incorporated": comp.get("keywords_incorporated", []),
            "new_candidates": comp.get("new_candidates", []) or (
                ["none: the local model is not running"] if comp.get("requirements_not_shown") else []),
            "final_summary_id": doc.summary_id,
            "final_experience_ids": [b.cid for e in doc.experience for b in e["bullets"]],
        }
    else:
        library_part = {"content_engine": "classic"}
    return {
        **library_part,
        "job_id": job.job_id,
        "company": job.company,
        "role": job.role,
        "job_url": job.job_url,
        "source_resume": doc.variant,
        "source_file": (rec.file if rec else ""),
        "selection_reason": (rec.why if rec else ""),
        "fit_score": (rec.score if rec else None),
        "all_scores": [{"resume": s.variant, "score": s.total, "parts": s.parts} for s in (rec.scores if rec else [])],
        "requirements": req.summary() if req is not None else {},
        "requirements_addressed": list(getattr(req, "skills_supported", []) or []),
        "gaps_not_claimed": list(getattr(req, "skills_missing", []) or []),
        "changes": doc.changes,
        "omitted": doc.omitted + doc.fit_steps,
        "jee_line_removed": doc.jee_removed,
        "one_page_steps": doc.fit_steps,
        "page_fill_steps": doc.fill_steps,
        "final_projects": [{"project": p.name, "bullets": [bl.cid or bl.text[:40] for bl in p.bullets]}
                           for p in doc.projects],
        "space_below_pt": (round(min(y for y, *_ in build.lines) - FILL_FLOOR_PT, 1)
                           if build and build.lines else None),
        "output": str(path) if path else "",
        "format": "pdf (LaTeX template v7, US Letter)" if path else "",
        "page_count": build.pages if build else None,
        "format_checks": "passed" if status == "ok" else "; ".join(problems) or status,
        "warnings": warnings,
        "claims_verified": ("every line traced to facts.json" + (" (library lines through cited evidence atoms)"
                                                                  if doc.engine == "library" else ""))
        if status != "invented" else "failed",
        "text_extraction": "selectable text, every claim found" if status == "ok" else "see format_checks",
        "generated_at": ist_stamp(),
        "status": status,
    }


def write(job: Job, tailored: TailoredResume, out_dir: Path, rec: Recommendation | None = None,
          bank: FactBank | None = None, tectonic: Path | None = None) -> Path:
    """Render the PDF in your template, shrink content until it fits one page,
    check it, and return its path. Raises ResumeBuildError (no file written)
    when no PDF passes. A record of what was done is saved next to the PDF."""
    from resume import latex

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / ".build" / re.sub(r"[^A-Za-z0-9]+", "", job.job_id or "job")[:24]
    doc = tailored
    steps = _fit_steps(doc)
    b = None
    problems: list[str] = []
    warnings: list[str] = []
    try:
        for _ in range(MAX_FIT_STEPS + 1):
            b = latex.build(doc, work, tectonic)
            problems, warnings = latex.check(b, doc)
            if not problems:
                break
            if b.pages <= 1:
                break   # not a length problem; shrinking content would not fix it
            done = None
            while steps and done is None:
                done = steps.pop(0)()
            if done is None:
                break
            doc.fit_steps.append(done)
        if b is not None and not problems:
            b = _fill_page(doc, b, work, tectonic)
            problems, warnings = latex.check(b, doc)
        if bank is not None:
            _verify(doc, bank)
    except latex.LatexError as exc:
        problems = [str(exc)]

    if problems or b is None:
        record = _record(job, doc, rec, b, None, problems, warnings, "failed")
        _log(out_dir, record)
        doc.record = record
        shutil.rmtree(work, ignore_errors=True)
        raise ResumeBuildError("resume failed checks: " + "; ".join(problems[:3]))

    path = out_dir / output_name(job, name=doc.name)
    if path.exists():
        from resume.pdf import pdf_job_id

        if pdf_job_id(path) != job.job_id:
            path = path.with_name(f"{path.stem}_{job.job_id[:6]}.pdf")
    shutil.copy2(b.pdf, path)
    tex_dir = out_dir / "tex"
    tex_dir.mkdir(exist_ok=True)
    (tex_dir / f"{path.stem}.tex").write_text(latex.flatten(work), encoding="utf-8")
    record = _record(job, doc, rec, b, path, [], warnings, "ok")
    rec_dir = out_dir / "records"
    rec_dir.mkdir(exist_ok=True)
    (rec_dir / f"{path.stem}.json").write_text(json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
    _log(out_dir, record)
    shutil.rmtree(work, ignore_errors=True)
    doc.path = path
    doc.record = record
    return path


def _log(out_dir: Path, record: dict) -> None:
    with open(out_dir / "resume_log.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
