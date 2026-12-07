"""Pick the best of your six resumes for a job, and say why.

For every job the posting is read into requirements (resume/requirements.py)
and compared against the text of each original resume PDF, section by
section. Each resume gets an explainable score out of 100:

  role alignment     25  the posting's role families vs what the resume is positioned for
  experience         20  the posting's duties evidenced in the resume's Experience section
  skills             25  the skills the posting asks for that the resume shows
  projects           15  posting skills and duties evidenced in the resume's Projects
  education           5  same degree in every resume; 0 when the posting needs an MBA/Master's
  coverage           10  share of the posting's vocabulary found anywhere in the resume

Ties go to the resume closest to the approved template (v6, then v7, v5,
v4, latest, v3), because it needs the fewest changes. The chosen resume
decides which of your own wordings the tailored resume starts from; every
tailored resume is then laid out in the approved v7 LaTeX template.

Pure rules: the same posting always gets the same pick, and the reason and
every part of the score are recorded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from core.models import Job
from resume.bank import FactBank

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RESUME_DIR = ROOT / "resumes"

# Role families. A posting can belong to several; weights are summed.
FAMILY_SIGNALS: dict[str, list[str]] = {
    "ba": [
        "business analyst", "business analysis", "requirements", "stakeholder",
        "business process", "functional analyst", "business systems",
        "process improvement", "business operations", "decision support",
        "business performance", "mis analyst", "business insights",
        "requirements gathering", "user stories", "gap analysis",
    ],
    "da": [
        "data analyst", "data analytics", "sql", "python", "pandas",
        "exploratory data analysis", "eda", "data cleaning", "etl",
        "data quality", "analytics associate", "data insights",
        "querying", "datasets", "statistical",
    ],
    "bi": [
        "business intelligence", "power bi", "tableau", "looker", "dashboard",
        "reporting analyst", "bi analyst", "dax", "data visualization",
        "reporting and analytics", "mis", "kpi reporting",
    ],
    "consulting": [
        "consultant", "consulting", "advisory", "strategy analyst",
        "management consulting", "client-facing", "transformation",
        "structured problem solving", "market research", "powerpoint",
        "stakeholder management", "presentations", "engagement",
        "corporate strategy", "risk consulting", "business advisory",
    ],
    "product": [
        "product analyst", "product operations", "product data",
        "a/b test", "ab testing", "experimentation", "funnel",
        "user behaviour", "user behavior", "cohort", "retention",
        "product metrics", "north star",
    ],
    "growth": [
        "growth analyst", "growth", "marketing analytics", "seo",
        "revenue operations", "revops", "sales operations",
        "campaign", "acquisition", "conversion rate", "cro",
        "customer analytics", "marketing data", "operations analyst",
    ],
}

# Signals that a posting is above this candidate's level. Used to warn.
TOO_SENIOR = re.compile(
    r"\b(senior|sr\.?|staff|principal|lead\b|manager|head of|director|"
    r"5\+?\s*years|6\+?\s*years|7\+?\s*years|8\+?\s*years|10\+?\s*years)\b",
    re.I,
)

# Closest to the approved template first: fewest changes on a tie.
TEMPLATE_CLOSENESS = ["v6", "v7", "v5", "v4", "latest", "v3"]

WEIGHTS = {"role": 25, "experience": 20, "skills": 25, "projects": 15, "education": 5, "coverage": 10}


@dataclass
class VariantScore:
    variant: str
    file: str
    total: float
    parts: dict[str, float]
    evidence: list[str] = field(default_factory=list)   # posting skills this resume shows


@dataclass
class Recommendation:
    variant: str
    file: str
    confidence: str            # strong, reasonable, weak
    families: list[str]
    why: str
    warnings: list[str]
    should_tailor: bool
    score: float = 0.0
    scores: list[VariantScore] = field(default_factory=list)
    requirements: object = None                          # resume.requirements.Requirements
    gaps: list[str] = field(default_factory=list)        # asked for, not in any of your resumes


def classify(job: Job) -> dict[str, int]:
    """Score each role family against the posting. Title counts triple."""
    title = (job.role or "").lower()
    body = (job.description or "").lower()
    scores: dict[str, int] = {}
    for family, signals in FAMILY_SIGNALS.items():
        n = 0
        for sig in signals:
            if sig in title:
                n += 3
            elif sig in body:
                n += 1
        if n:
            scores[family] = n
    return scores


# --- your six resumes, read once per process and re-read when a file changes ---

_SOURCE_CACHE: dict[tuple, dict[str, str]] = {}

_HEADINGS = [
    ("summary", r"summary"),
    ("experience", r"experience"),
    ("projects", r"projects"),
    ("skills", r"(?:core )?skills & technologies"),
    ("certifications", r"certifications(?: and achievements)?"),
    ("achievements", r"achievements(?: and social-engagement)?"),
    ("education", r"education"),
]


def clean_pdf_text(text: str) -> str:
    text = (text.replace("ﬁ", "fi").replace("ﬂ", "fl").replace("ﬀ", "ff")
            .replace("’", "'").replace("–", "-").replace("—", "-"))
    return re.sub(r"\bT (?=[a-z])", "T", text)  # "T echnology" -> "Technology"


def read_sections(path: Path, project_names: list[str]) -> dict[str, str]:
    """Split one resume PDF into sections by its headings."""
    key = (str(path), path.stat().st_mtime_ns, path.stat().st_size)
    if key in _SOURCE_CACHE:
        return _SOURCE_CACHE[key]
    from pypdf import PdfReader

    text = clean_pdf_text("\n".join(p.extract_text() or "" for p in PdfReader(str(path)).pages))
    sections: dict[str, list[str]] = {"header": []}
    current = "header"
    starts = tuple(n.lower() for n in project_names)
    for line in text.splitlines():
        low = line.strip().lower()
        hit = next((name for name, rx in _HEADINGS if re.fullmatch(rx, low)), None)
        if hit:
            current = hit
        elif current == "experience" and low.startswith(starts):
            current = "projects"   # v5 has no "Projects" heading
        sections.setdefault(current, []).append(line)
    out = {k: " ".join(v) for k, v in sections.items()}
    out["all"] = text
    _SOURCE_CACHE[key] = out
    return out


def _flat(text: str) -> str:
    """Lowercase words (keeping / - % + #) separated by single spaces."""
    return " " + " ".join(re.findall(r"[a-z0-9%+#/-]+", text.lower())) + " "


def unusable_claims(bank: FactBank) -> list[str]:
    """Claims in your PDFs that a tailored resume never uses: the side of the
    resolved A/B-testing conflict you ruled out (DISPUTE_VERSION in tailor.py)."""
    from resume.tailor import DISPUTE_VERSION

    out = [s["text"] for s in bank.summaries if s.get("disputed") and s.get("source") != DISPUTE_VERSION]
    for e in bank.experience:
        out += [b.text for b in e["bullets"] if b.disputed and b.source != DISPUTE_VERSION]
    return out


def load_sources(bank: FactBank, resume_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """Each resume's sections as flat text, minus claims a tailored resume
    cannot use, so a resume is never scored on evidence that will not appear."""
    resume_dir = Path(resume_dir or DEFAULT_RESUME_DIR)
    names = [p.get("name", "") for p in bank.projects]
    drop = [_flat(c).strip() for c in unusable_claims(bank)]
    out = {}
    for key, meta in bank.variants.items():
        path = resume_dir / meta.get("file", "")
        if meta.get("file") and path.exists():
            sections = {}
            for name, text in read_sections(path, names).items():
                flat = _flat(text)
                for d in drop:
                    flat = flat.replace(d, " ")
                sections[name] = flat
            out[key] = sections
    return out


def bank_text(bank: FactBank) -> str:
    """Everything your resumes support, as one text, for gap checks."""
    parts = [s["text"] for s in bank.summaries]
    for e in bank.experience:
        parts += [b.text for b in e["bullets"]]
    for p in bank.projects:
        parts += [p.get("name", ""), p.get("stack", "")] + [b.text for b in p["bullets"]]
    parts += bank.skill_line_texts()
    parts += [b.text for b in bank.certifications + bank.achievements]
    return "\n".join(parts)


# --- scoring ---------------------------------------------------------------


# What a resume aimed at each role family shows. Role alignment is half the
# resume's stated positioning (facts.json best_for) and half this evidence.
FAMILY_EVIDENCE: dict[str, list[str]] = {
    "ba": ["stakeholder", "business", "requirement", "process", "kpi", "reporting", "decision", "insight",
           "business analysis", "prioriti"],
    "da": ["sql", "python", "pandas", "numpy", "data cleaning", "exploratory data analysis", "etl", "queries",
           "dataset", "data integration"],
    "bi": ["power bi", "tableau", "dashboard", "dax", "visuali", "reporting", "looker studio", "kpi", "drill-down",
           "slicer"],
    "consulting": ["consulting", "accenture", "deloitte", "powerpoint", "leadership", "strategy", "cross-functional",
                   "communication", "data-driven decision", "led "],
    "product": ["a/b", "experiment", "funnel", "north star", "saas", "cac", "ltv", "churn", "aarrr", "product"],
    "growth": ["seo", "growth", "conversion", "cro", "campaign", "utm", "google analytics", "gtm", "ranking",
               "search console"],
}


def score_variant(key: str, meta: dict, sec: dict[str, str], req, union_words: set[str] | None = None) -> VariantScore:
    from resume.requirements import RESPONSIBILITIES, SKILLS, find, shown

    fam_total = sum(req.families.values())
    best_for = set(meta.get("best_for") or [])
    alltext = sec.get("all", "")
    if fam_total:
        positioning = sum(v for f, v in req.families.items() if f in best_for) / fam_total
        evidence_fam = sum(
            v * sum(1 for kw in FAMILY_EVIDENCE[f] if kw in alltext) / len(FAMILY_EVIDENCE[f])
            for f, v in req.families.items()
        ) / fam_total
        role = 0.5 * positioning + 0.5 * min(1.0, evidence_fam * 1.4)
    else:
        role = 0.5
    if meta.get("has_summary"):
        role = min(1.0, role + 0.05)   # recruiters skimming entry-level resumes read the summary

    exp_text = sec.get("experience", "") + " " + sec.get("summary", "")
    duties = req.responsibilities
    experience = (sum(1 for d in duties if find(RESPONSIBILITIES[d], exp_text)) / len(duties)) if duties else 0.5

    asked = req.skills_asked
    evidence = [s for s in asked if shown(s, sec.get("all", ""))]
    req_hits = sum(1 for s in req.skills_required if s in evidence)
    pref_hits = sum(1 for s in req.skills_preferred if s in evidence)
    denom = len(req.skills_required) + 0.5 * len(req.skills_preferred)
    skills = ((req_hits + 0.5 * pref_hits) / denom) if denom else 0.5

    proj_text = sec.get("projects", "")
    wanted = [("s", s) for s in asked] + [("d", d) for d in duties]
    if wanted:
        hits = sum(1 for kind, x in wanted if find((SKILLS if kind == "s" else RESPONSIBILITIES)[x], proj_text))
        projects = hits / len(wanted)
    else:
        projects = 0.5

    # Zero only when a postgraduate degree is asked for and a bachelor's is not accepted.
    edu = set(req.education)
    education = 0.0 if ({"MBA", "Master's degree"} & edu and "Bachelor's degree" not in edu) else 1.0

    # Of the posting's words that appear in any of your resumes, the share this one has.
    words = set(re.findall(r"[a-z][a-z+/#-]{2,}", alltext))
    terms = req.terms & union_words if union_words is not None else req.terms
    coverage = (len(terms & words) / len(terms)) if terms else 0.5

    parts = {
        "role": role, "experience": experience, "skills": skills,
        "projects": projects, "education": education, "coverage": coverage,
    }
    weighted = {k: round(v * WEIGHTS[k], 1) for k, v in parts.items()}
    return VariantScore(key, meta.get("file", ""), round(sum(weighted.values()), 1), weighted, evidence)


def pick(job: Job, bank: FactBank, resume_dir: Path | None = None) -> Recommendation:
    from resume.requirements import extract

    req = extract(job, bank_text(bank))
    families_scored = req.families
    ranked_fam = sorted(families_scored.items(), key=lambda kv: -kv[1])
    families = [f for f, _ in ranked_fam[:3]]

    sources = load_sources(bank, resume_dir)
    union_words: set[str] = set()
    for sec in sources.values():
        union_words |= set(re.findall(r"[a-z][a-z+/#-]{2,}", sec.get("all", "")))
    scores: list[VariantScore] = []
    for key, meta in bank.variants.items():
        if key in sources:
            scores.append(score_variant(key, meta, sources[key], req, union_words))
    if not scores:   # PDFs missing: fall back to positioning only
        for key, meta in bank.variants.items():
            overlap = sum(families_scored.get(f, 0) for f in meta.get("best_for") or [])
            scores.append(VariantScore(key, meta.get("file", ""), float(overlap), {"role": float(overlap)}))

    order = {k: i for i, k in enumerate(TEMPLATE_CLOSENESS)}
    scores.sort(key=lambda s: (-s.total, order.get(s.variant, 99)))
    best = scores[0]
    meta = bank.variants.get(best.variant, {})

    if best.total >= 65:
        confidence = "strong"
    elif best.total >= 45:
        confidence = "reasonable"
    else:
        confidence = "weak"

    runner = scores[1] if len(scores) > 1 else None
    margin = f", ahead of {runner.variant} ({runner.total})" if runner else ""
    shown = ", ".join(best.evidence[:6]) or "none of the listed tools"
    why = (
        f"Posting reads as {', '.join(families) or 'general analyst'}. "
        f"{best.variant} scores {best.total}/100{margin}: shows {shown}."
    )
    if req.skills_missing:
        why += f" Not in any of your resumes: {', '.join(req.skills_missing[:5])}."

    warnings = []
    if TOO_SENIOR.search(job.role or ""):
        warnings.append("Title reads senior. Check the experience bar before applying.")
    body = (job.description or "").lower()
    if "mba" in body and "preferred" not in body:
        warnings.append("Posting mentions MBA. May be a hard requirement.")
    for cutoff in ("7.5", "8.0", "75%", "80%"):
        if "cgpa" in body and cutoff in body:
            warnings.append(f"Posting mentions a CGPA bar near {cutoff}; yours is 7.23.")
            break

    top_family = ranked_fam[0][1] if ranked_fam else 0
    should_tailor = confidence != "strong" and top_family >= 3

    return Recommendation(
        variant=best.variant,
        file=meta.get("file", best.file),
        confidence=confidence,
        families=families,
        why=why,
        warnings=warnings,
        should_tailor=should_tailor,
        score=best.total,
        scores=scores,
        requirements=req,
        gaps=list(req.skills_missing),
    )
