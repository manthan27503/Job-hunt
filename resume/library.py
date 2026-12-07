"""The resume content library: many complete, evidence-backed candidates per section.

Stages (each one recorded):
  1. evidence    resume/content/evidence.json, atoms of facts.json (resume/evidence.py)
  2. generate    candidates written from the atoms. The authored set lives in
                 resume/content/authored/*.json; resume/generate.py can add more
                 with the local model when it is running
  3. validate    resume/validate.py: factual support and writing quality
  4. deduplicate exact, same-evidence-same-angle, and wording similarity
  5. score       specificity, completeness, readability (job-independent)
  6. store       data/resume_library/library.json, every candidate with its status
  7. select      resume/compose.py, per job
  8. assemble    resume/tailor.py + resume/latex.py, one verified page

The library is built once and re-validated (not regenerated) when facts.json,
the evidence file or the validator changes. Rejected and duplicate candidates
stay in the file with the reason, so the library can be audited.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core.clock import ist_stamp
from resume.bank import FactBank, _key
from resume.evidence import EVIDENCE_FILE, Atom, audit, fingerprint, load_atoms, tokens
from resume.validate import (ONE_LINE_CHARS, VALIDATOR_VERSION, check_skills, check_text, detect_tools,
                             page_ready, quality, sentences, states_outcome, stem)

ROOT = Path(__file__).resolve().parent.parent
AUTHORED_DIR = Path(__file__).resolve().parent / "content" / "authored"
LIBRARY_DIR = ROOT / "data" / "resume_library"
LIBRARY_FILE = LIBRARY_DIR / "library.json"
SCHEMA_VERSION = 1
TARGET_PER_CATEGORY = 50

AUTHOR_METHOD = "authored"
AUTHOR_MODEL = "claude-opus-5-5 (Claude Code session, 2026-10-24)"

# What each atom shows a recruiter, in the words of requirements.RESPONSIBILITIES.
ATOM_COMPETENCIES = {
    "perf_analysis": ["insights and recommendations", "trend analysis"],
    "seo_strategy": ["growth and marketing", "insights and recommendations"],
    "strategy_foundation": ["process improvement"],
    "ab_design": ["experimentation"],
    "ab_hypotheses": ["experimentation"],
    "ab_scope": ["experimentation"],
    "refine_logic": ["process improvement", "experimentation"],
    "scale_30": ["growth and marketing"],
    "llm_enhance": ["process improvement"],
    "llm_accuracy": ["process improvement"],
    "llm_setup": ["process improvement"],
    "llm_team": ["process improvement"],
    "impact_25": ["growth and marketing"],
    "tracking": ["reporting", "KPI tracking", "trend analysis"],
    "roadmap": ["insights and recommendations", "product analytics"],
    "dash_kpis": ["dashboards", "reporting", "KPI tracking"],
    "dash_insights": ["dashboards", "insights and recommendations"],
    "pizza_kpis": ["KPI tracking", "querying data", "reporting"],
    "pizza_trends": ["trend analysis"],
    "pizza_rank": ["insights and recommendations"],
    "pizza_segments": ["segmentation", "insights and recommendations"],
    "pizza_dashboard": ["dashboards", "reporting", "KPI tracking"],
    "spotify_scale": ["querying data"],
    "spotify_prep": ["data cleaning", "querying data"],
    "spotify_sql": ["querying data"],
    "spotify_subjects": ["trend analysis"],
    "netflix_eda": ["trend analysis", "insights and recommendations"],
    "netflix_clean": ["data cleaning"],
    "netflix_distribution": ["trend analysis", "segmentation", "insights and recommendations"],
    "netflix_aggregation": ["insights and recommendations"],
    "cleaning_dedupe": ["data cleaning"],
    "cleaning_sql": ["querying data", "data cleaning"],
    "cleaning_etl": ["data cleaning"],
    "purchase_prep": ["data cleaning"],
    "purchase_pivots": ["trend analysis", "segmentation", "insights and recommendations"],
    "purchase_dashboard": ["dashboards", "reporting"],
    "pr_lead": ["stakeholder communication"],
    "cert_accenture": ["client work"],
}

METHOD_TOOLS = {"A/B Testing", "KPI Tracking", "Funnel Analysis", "Exploratory Data Analysis", "Data Cleaning",
                "ETL", "Dashboards", "Data Visualization", "SEO", "Conversion Rate Optimization"}
DELIVERABLES = {
    "dashboards": r"\bdashboards?\b",
    "reports": r"\breport(?:s|ing)?\b|\btrack(?:ed|ing)\b",
    "queries": r"\bquer(?:y|ies)\b",
    "strategy": r"\bstrateg",
    "recommendations": r"\brecommendation|\bguid(?:e|ed|ing)\b|\binform",
    "insights": r"\binsights?\b|\bdrivers?\b|\btrends?\b",
    "experiments": r"\bA/B\b|\bexperiment",
    "kpis": r"\bKPIs?\b|\bmetrics\b",
    "automation": r"\bautomat|\bmanual effort\b|\bworkflows?\b",
    "clean data": r"\bclean",
}


@dataclass
class Candidate:
    id: str
    section: str                      # summary, experience, project, skills
    category: str                     # e.g. experience:ab_test, project:Pizza Sales Analysis
    family: str                       # responsibility or project family
    text: str = ""
    lines: list[dict] = field(default_factory=list)       # skills only: [{label, items}]
    evidence: list[str] = field(default_factory=list)     # atom ids
    fact_refs: list[str] = field(default_factory=list)    # facts.json pointers
    source_resumes: list[str] = field(default_factory=list)
    job_families: list[str] = field(default_factory=list)
    competencies: list[str] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    tools: list[str] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)
    angle: str = ""
    project: str = ""
    generation_method: str = AUTHOR_METHOD
    model: str = AUTHOR_MODEL
    origin_job: str = ""
    status: str = "pending"           # approved, rejected, duplicate
    errors: list[str] = field(default_factory=list)
    duplicate_of: str = ""
    validated_at: str = ""
    validator_version: str = ""
    scores: dict = field(default_factory=dict)            # specificity, completeness, readability, quality

    @property
    def approved(self) -> bool:
        return self.status == "approved"

    @property
    def quality(self) -> float:
        return float(self.scores.get("quality", 0))

    def as_text(self) -> str:
        if self.section == "skills":
            return " | ".join(f"{ln['label']}: {', '.join(ln['items'])}" for ln in self.lines)
        return self.text


# --- loading authored candidates ------------------------------------------------


def load_authored(directory: Path = AUTHORED_DIR) -> list[Candidate]:
    out: list[Candidate] = []
    for name, section in (("summaries.json", "summary"), ("experience.json", "experience"),
                          ("projects.json", "project"), ("skills.json", "skills")):
        path = Path(directory) / name
        if not path.exists():
            continue
        raw = json.loads(path.read_text(encoding="utf-8"))
        bank_sentences = raw.get("sentences", {})
        composed = []
        for comp in raw.get("compose", []):
            parts = [bank_sentences[s] for s in comp["use"]]
            evidence: list[str] = []
            for p in parts:
                evidence += [e for e in p.get("evidence", []) if e not in evidence]
            composed.append({
                "id": comp["id"], "text": " ".join(p["text"] for p in parts), "evidence": evidence,
                "families": comp.get("families", []), "angle": comp.get("angle", ""),
                "method": "verbatim" if all(p.get("verbatim") for p in parts) else raw.get("method", AUTHOR_METHOD),
                "sentences": comp["use"],
            })
        for c in list(raw.get("candidates", [])) + composed:
            fam = c.get("family") or c.get("focus") or section
            project = c.get("project", "")
            category = {"summary": "summary", "skills": "skills",
                        "experience": f"experience:{fam}", "project": f"project:{project}"}[section]
            out.append(Candidate(
                id=c["id"], section=section, category=category, family=fam,
                text=c.get("text", ""), lines=c.get("lines", []),
                evidence=list(c.get("evidence", [])), job_families=list(c.get("families", [])),
                angle=c.get("angle", ""), project=project,
                generation_method=c.get("method", raw.get("method", AUTHOR_METHOD)),
                model=c.get("model", raw.get("model", AUTHOR_MODEL)),
            ))
    return out


# --- validation and scoring ----------------------------------------------------

PROJECT_OWNER = {"Pizza Sales Analysis": "pizza", "Spotify Data Analytics": "spotify",
                 "Netflix Content Analytics": "netflix", "Data Cleaning Project": "cleaning",
                 "Customer Purchase Behavior Analysis": "purchase"}


def validate(c: Candidate, atoms: dict[str, Atom], bank: FactBank) -> Candidate:
    from resume.requirements import RESPONSIBILITIES, find

    c.validated_at = ist_stamp()
    c.validator_version = VALIDATOR_VERSION
    c.errors = []
    if c.section == "skills":
        c.errors = check_skills(c.lines, bank)
        items = [it for ln in c.lines for it in ln.get("items", [])]
        joined = ", ".join(items)
        c.tools = sorted(detect_tools(joined))
        c.evidence = sorted(set(c.evidence) | {"skills"})
        c.keywords = sorted({_key(i) for i in items})
    else:
        res = check_text(c.text, c.evidence, atoms, c.section)
        c.errors = res.errors + quality(c.text, c.section, res, atoms, c.evidence, PROJECT_OWNER.get(c.project, ""))
        c.tools = sorted(res.tools)
        c.metrics = res.numbers
        comp = {name for name, pats in RESPONSIBILITIES.items() if find(pats, c.text)}
        for a in c.evidence:
            comp |= set(ATOM_COMPETENCIES.get(a, []))
        c.competencies = sorted(comp)
        c.deliverables = sorted(k for k, rx in DELIVERABLES.items() if re.search(rx, c.text, re.I))
        c.keywords = sorted({t for t in tokens(c.text) if len(t) > 2 and not t.isdigit()} - _COMMON)
    c.fact_refs, c.source_resumes = [], []
    for a in c.evidence:
        if a in atoms:
            c.fact_refs += [f for f in atoms[a].facts if f not in c.fact_refs]
            c.source_resumes += [v for v in atoms[a].sources if v not in c.source_resumes]
    c.status = "rejected" if c.errors else "approved"
    c.scores = score(c, atoms) if not c.errors else {}
    return c


_COMMON = set("the and for with from into using across through that this its their was were are".split())


def score(c: Candidate, atoms: dict[str, Atom]) -> dict:
    """Job-independent quality: specificity, completeness, readability (0-1)."""
    if c.section == "skills":
        items = [it for ln in c.lines for it in ln.get("items", [])]
        spec = min(1.0, len(items) / 24)
        comp = 1.0 if len(c.lines) >= 4 else 0.6
        longest = max((len(f"{ln['label']}: {', '.join(ln['items'])}.") for ln in c.lines), default=0)
        read = 1.0 if longest <= 105 else 0.8
        return _mix(spec, comp, read)
    detail_atoms = [a for a in c.evidence if a in atoms and atoms[a].family != "context"]
    details = 2 * len(c.metrics) + len(c.tools) + len(detail_atoms)
    spec = min(1.0, details / 7)
    comp = 1.0 if states_outcome(c.text) else 0.7
    n = len(c.text)
    if c.section == "summary":
        ideal = (330, 560)     # about 4 lines on the page, like your own summaries (2026-11-03)
    else:
        ideal = (85, ONE_LINE_CHARS)   # one printed line, still a full statement
    if ideal[0] <= n <= ideal[1]:
        read = 1.0
    else:
        gap = ideal[0] - n if n < ideal[0] else n - ideal[1]
        read = max(0.5, 1 - gap / 150)
    words = c.text.split()
    if words and sum(len(w) for w in words) / len(words) > 7.2:
        read -= 0.1
    longest_sentence = max((len(s.split()) for s in sentences(c.text)), default=0)
    if longest_sentence > 32:
        read -= 0.1
    return _mix(spec, comp, max(0.3, read))


def _mix(spec: float, comp: float, read: float) -> dict:
    return {"specificity": round(spec, 3), "completeness": round(comp, 3), "readability": round(read, 3),
            "quality": round(0.45 * spec + 0.25 * comp + 0.30 * read, 3)}


# --- deduplication ---------------------------------------------------------------

_SYN = {
    "built": "make", "created": "make", "developed": "make", "designed": "make", "wrote": "make", "produced": "make",
    "formulated": "make", "defined": "make", "shaped": "make",
    "analyzed": "analyze", "examined": "analyze", "evaluated": "analyze", "assessed": "analyze",
    "investigated": "analyze", "explored": "analyze", "studied": "analyze", "analysis": "analyze",
    "monitored": "track", "monitoring": "track", "tracked": "track", "tracking": "track",
    "reporting": "report", "reports": "report", "reported": "report",
    "tests": "experiment", "testing": "experiment", "test": "experiment", "experiments": "experiment",
    "experimentation": "experiment",
    "improved": "improve", "improving": "improve", "lifted": "improve", "raised": "improve", "enhanced": "improve",
    "upgraded": "improve", "simplified": "simplify", "streamlined": "simplify", "simplifying": "simplify",
    "over": "+", "more": "+", "ran": "execute", "executed": "execute", "run": "execute", "running": "execute",
    "computed": "calculate", "calculated": "calculate", "rankings": "ranking", "rank": "ranking",
    "teammates": "team", "colleagues": "team", "pages": "page", "layer": "", "than": "",
}
_DEDUP_STOP = set("a an the and or of to for with by on in into across through using via from at as while so that "
                  "which then each its their this these it was were be is are can could".split())


def norm_tokens(text: str) -> set[str]:
    out = set()
    text = re.sub(r"\b(?:more than|over|above)\s+(\d[\d,]*)\b(?!\+)", r"\1+", text, flags=re.I)
    for t in tokens(text):
        t = _SYN.get(t, t)
        if not t or t in _DEDUP_STOP:
            continue
        out.add(stem(t))
    return out


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _trigrams(text: str) -> dict[str, int]:
    s = re.sub(r"[^a-z0-9 ]+", "", text.lower())
    grams: dict[str, int] = {}
    for i in range(len(s) - 2):
        g = s[i:i + 3]
        grams[g] = grams.get(g, 0) + 1
    return grams


def cosine(a: dict[str, int], b: dict[str, int]) -> float:
    dot = sum(v * b.get(k, 0) for k, v in a.items())
    na = sum(v * v for v in a.values()) ** 0.5
    nb = sum(v * v for v in b.values()) ** 0.5
    return dot / (na * nb) if na and nb else 0.0


NEAR_DUP_JACCARD = {"summary": 0.62, "default": 0.66}
# Citations that only name where the work happened; they add no fact.
CONTEXT_ATOMS = {"predis_role", "pizza_ctx", "spotify_ctx", "netflix_ctx", "cleaning_ctx", "purchase_ctx",
                 "education", "intro_decisions", "skills"}
NEAR_DUP_COSINE = 0.88


def similarity(a: Candidate, b: Candidate) -> tuple[float, float]:
    if a.section == "skills":
        la = [frozenset(_key(i.partition("(")[0]) for i in ln["items"]) for ln in a.lines]
        lb = [frozenset(_key(i.partition("(")[0]) for i in ln["items"]) for ln in b.lines]
        if not la or not lb:
            return 0.0, 0.0
        best = [max(jaccard(x, y) for y in lb) for x in la] + [max(jaccard(y, x) for x in la) for y in lb]
        return sum(best) / len(best), 0.0
    return jaccard(norm_tokens(a.text), norm_tokens(b.text)), cosine(_trigrams(a.text), _trigrams(b.text))


def near_duplicate(a: Candidate, b: Candidate) -> str:
    """Reason the two say the same thing, or ''."""
    if a.section != b.section or a.category != b.category:
        return ""
    if a.section == "skills":
        sig = lambda c: frozenset(frozenset(_key(i) for i in ln["items"]) for ln in c.lines)  # noqa: E731
        if sig(a) == sig(b):
            return "same skill lines, only reordered"
        j, _ = similarity(a, b)
        return f"skill lines {j:.0%} the same" if j >= 0.85 else ""
    if _key(a.text) == _key(b.text):
        return "same text"
    ea, eb = set(a.evidence) - CONTEXT_ATOMS, set(b.evidence) - CONTEXT_ATOMS
    if ea == eb and a.angle and a.angle == b.angle:
        return "same evidence, same emphasis"
    j, cos = similarity(a, b)
    limit = NEAR_DUP_JACCARD.get(a.section, NEAR_DUP_JACCARD["default"])
    if a.section == "summary":
        # Summaries always share your name-level facts; judge them on wording alone.
        if j >= limit:
            return f"wording {j:.0%} the same"
        return f"character overlap {cos:.0%}" if cos >= NEAR_DUP_COSINE else ""
    if ea == eb:
        # Same facts in other words: only one of them is worth keeping.
        if j >= limit:
            return f"same evidence, wording {j:.0%} the same"
        if cos >= NEAR_DUP_COSINE:
            return f"same evidence, character overlap {cos:.0%}"
        return ""
    if (ea < eb or eb < ea) and j >= 0.8:
        return f"a shortened copy ({j:.0%} the same wording)"
    return ""


def deduplicate(cands: list[Candidate]) -> None:
    """Mark near-duplicates among approved candidates; the better one stays,
    and a bullet fit for the page (one line, says what changed) beats
    another wording of it that is not."""
    approved = sorted([c for c in cands if c.approved], key=lambda c: (not page_ready(c), -c.quality, c.id))
    kept: list[Candidate] = []
    for c in approved:
        for k in kept:
            why = near_duplicate(c, k)
            if why:
                c.status = "duplicate"
                c.duplicate_of = k.id
                c.errors = [f"near-duplicate of {k.id}: {why}"]
                break
        else:
            kept.append(c)


# --- the library -----------------------------------------------------------------


@dataclass
class Library:
    candidates: list[Candidate]
    fingerprint: str = ""
    validator_version: str = VALIDATOR_VERSION
    built_at: str = ""
    path: Path | None = None
    atoms: dict[str, Atom] = field(default_factory=dict)

    def approved(self, section: str | None = None, category: str | None = None) -> list[Candidate]:
        return [c for c in self.candidates if c.approved
                and (section is None or c.section == section)
                and (category is None or c.category == category)]

    def by_id(self, cid: str) -> Candidate | None:
        return next((c for c in self.candidates if c.id == cid), None)

    def approved_keys(self) -> set[str]:
        return {_key(c.text) for c in self.approved() if c.text}

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for c in self.candidates:
            row = out.setdefault(c.category, {"approved": 0, "duplicate": 0, "rejected": 0})
            row[c.status] = row.get(c.status, 0) + 1
        return dict(sorted(out.items()))

    def to_json(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "validator_version": self.validator_version,
            "facts_fingerprint": self.fingerprint,
            "built_at": self.built_at,
            "target_per_category": TARGET_PER_CATEGORY,
            "counts": self.counts(),
            "evidence_gaps": evidence_gaps(self),
            "candidates": [asdict(c) for c in self.candidates],
        }

    def save(self, path: Path | None = None) -> Path:
        path = Path(path or self.path or LIBRARY_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_json(), indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
        self.path = path
        return path

    def add(self, c: Candidate, bank: FactBank) -> Candidate:
        """Validate a new candidate (e.g. from the local model) and keep it only if it passes."""
        validate(c, self.atoms, bank)
        if c.approved:
            for k in self.approved(c.section, c.category):
                why = near_duplicate(c, k)
                if why:
                    c.status, c.duplicate_of, c.errors = "duplicate", k.id, [f"near-duplicate of {k.id}: {why}"]
                    break
        self.candidates.append(c)
        return c


def evidence_gaps(lib: Library) -> dict[str, str]:
    """Categories below the 50 target, with the reason."""
    why = {
        "summary": "",
        "skills": "",
        "experience:seo_strategy": "one documented sentence: performance analysis led to an SEO strategy that later work built on",
        "experience:ab_test": "one experiment programme: A/B tests on 10 pages, recommendation logic refined, scaled to 30+",
        "experience:llm": "one enhancement with three effects: accuracy, simpler setup, faster teammates",
        "experience:impact": "one result (25% better average ranking) and what it is credited to",
        "experience:tracking": "one sentence: experiment outcomes and ranking trends tracked to guide the roadmap",
        "experience:dashboards": "two facts you added 2026-11-03: Looker Studio dashboards for team performance and KPIs, and dashboards that surface insights from complex data",
        "project:Pizza Sales Analysis": "five documented parts: KPI queries, trends, top/bottom 5, segments, dashboard",
        "project:Spotify Data Analytics": "two documented bullets: 20,000+ tracks with schema/cleaning/optimisation, and the SQL techniques",
        "project:Netflix Content Analytics": "four documented bullets: EDA on 7,000+ titles, cleaning, distributions, aggregation",
        "project:Data Cleaning Project": "three documented bullets: duplicates and nulls, SQL techniques, ETL structure",
        "project:Customer Purchase Behavior Analysis": "three documented bullets: Excel data prep, pivot tables, slicer dashboard",
    }
    out = {}
    for cat, row in lib.counts().items():
        n = row.get("approved", 0)
        if n < TARGET_PER_CATEGORY:
            out[cat] = f"{n} approved of {TARGET_PER_CATEGORY}. " + (why.get(cat) or "more would only be paraphrases") + \
                ("; more variants would repeat the same facts in other words" if why.get(cat) else "")
    return out


def build(bank: FactBank, bank_path: Path, authored_dir: Path = AUTHORED_DIR,
          extra: list[Candidate] | None = None, out: Path | None = None, log: bool = True) -> Library:
    """Validate, deduplicate, score and store every authored candidate (plus
    any previously generated ones passed in `extra`)."""
    atoms = load_atoms(bank)
    problems = audit(bank, atoms)
    if problems:
        raise ValueError("evidence file does not match facts.json: " + "; ".join(problems[:5]))
    cands = load_authored(authored_dir) + list(extra or [])
    ids = [c.id for c in cands]
    dup_ids = {i for i in ids if ids.count(i) > 1}
    for c in cands:
        validate(c, atoms, bank)
        if c.id in dup_ids:
            c.status, c.errors = "rejected", c.errors + ["candidate id used twice"]
    deduplicate(cands)
    lib = Library(cands, fingerprint=fingerprint(bank_path), built_at=ist_stamp(), atoms=atoms)
    lib.save(out)
    if log:
        log_event(lib, {"event": "build", "authored": len(load_authored(authored_dir)), "extra": len(extra or []),
                        "counts": lib.counts()})
    return lib


def load(bank: FactBank, bank_path: Path, path: Path | None = None, authored_dir: Path = AUTHORED_DIR) -> Library | None:
    """The stored library, re-validated (never regenerated) if facts, evidence
    or rules changed since it was built. None if there is no library and no
    authored candidates to build one from."""
    path = Path(path or LIBRARY_FILE)
    if not path.exists():
        if not Path(authored_dir).exists():
            return None
        return build(bank, bank_path, authored_dir, out=path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    cands = [Candidate(**{k: v for k, v in c.items() if k in Candidate.__dataclass_fields__})
             for c in raw.get("candidates", [])]
    fp = fingerprint(bank_path)
    authored_newer = any(p.stat().st_mtime > path.stat().st_mtime for p in Path(authored_dir).glob("*.json")) \
        if Path(authored_dir).exists() else False
    if (raw.get("facts_fingerprint") != fp or raw.get("validator_version") != VALIDATOR_VERSION
            or raw.get("schema_version") != SCHEMA_VERSION or authored_newer):
        authored_ids = {c.id for c in load_authored(authored_dir)}
        generated = [c for c in cands if c.id not in authored_ids]   # e.g. lines the local model wrote
        for c in generated:
            c.status, c.duplicate_of = "pending", ""
        return build(bank, bank_path, authored_dir, extra=generated, out=path)
    lib = Library(cands, fingerprint=fp, built_at=raw.get("built_at", ""), path=path, atoms=load_atoms(bank))
    return lib


def log_event(lib: Library, event: dict) -> None:
    path = Path(lib.path or LIBRARY_FILE).with_name("generation_log.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    event = {"at": ist_stamp(), "validator": VALIDATOR_VERSION, "facts": lib.fingerprint, **event}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")


__all__ = ["Candidate", "Library", "build", "load", "validate", "near_duplicate", "EVIDENCE_FILE"]
