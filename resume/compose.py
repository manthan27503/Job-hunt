"""Pick the best library content for one job, as a whole resume.

Every approved candidate is scored against the posting (0-100):

  responsibilities  30  the posting's duties and role family that the candidate shows
  skills            25  required / preferred skills you have that the candidate names
  evidence          20  how specific the candidate's evidence is (numbers, tools, facts)
  methods           15  analytical methods and deliverables the posting asks for
  clarity           10  readability and completeness

Then the combination is optimized, not just the single best lines:
  * experience: 5 bullets, at most one per piece of work, no result (25%,
    10 pages, 30+ pages) stated twice, chosen to cover as many of the posting's
    duties as possible
  * summary: the best one that does not just repeat the chosen bullets
  * projects: the two whose best non-overlapping pair of bullets fits best
  * skills: the configuration that shows the most of what is asked
  * every experience and project bullet prints on one line (one_line_pool)

Spare content for a page that ends short (used by tailor.write, 2026-10-30):
the best three bullets of each shown project with no fact stated twice, the
best pair of the project left off, and every skills configuration ranked for
the posting (for one extra line of skills not yet on the page).

If an important requirement is backed by your evidence but no chosen line
shows it, a new candidate can be written by the local model (generate.py),
validated like every other one, and used only if it passes.
Missing skills are reported as gaps and never written in.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from core.models import Job
from resume.evidence import tokens
from resume.library import DELIVERABLES, METHOD_TOOLS, Candidate, Library

WEIGHTS = {"responsibilities": 30, "skills": 25, "evidence": 20, "methods": 15, "clarity": 10}
# One per piece of work at Predis.ai (six since the dashboards were added on
# 2026-11-03). With one-line bullets all six fit; the one-page loop in
# tailor.py drops the weakest if a page still overflows.
EXPERIENCE_BULLETS = 6
PROJECTS = 2
BULLETS_PER_PROJECT = 2
# Results that should appear at most once among the experience bullets.
ONCE_ATOMS = {"impact_25", "ab_scope", "scale_30"}
# Pieces of work a bullet may name again when it credits a result to them
# ("improved ranking by 25% through SEO strategy, A/B testing and LLM-driven
# automation"). Every other fact is stated at most once across the bullets.
CREDIT_ATOMS = {"seo_strategy", "ab_design", "llm_enhance"}


@dataclass
class Scored:
    cand: Candidate
    total: float
    parts: dict[str, float]
    reasons: list[str] = field(default_factory=list)

    def as_record(self) -> dict:
        return {"id": self.cand.id, "score": self.total, "parts": self.parts, "why": self.reasons,
                "text": self.cand.as_text(), "evidence": self.cand.evidence, "sources": self.cand.source_resumes,
                "method": self.cand.generation_method}


@dataclass
class Profile:
    """What the posting asks for, in the library's terms."""
    duties: list[str]
    families: dict[str, int]
    required: list[str]
    preferred: list[str]
    supported: list[str]
    missing: list[str]
    methods: set[str]
    deliverables: set[str]
    terms: set[str]


def profile(job: Job, req) -> Profile:
    text = f"{job.role}\n{job.description}"
    supported = list(getattr(req, "skills_supported", []) or [])
    asked = set(getattr(req, "skills_asked", []) or [])
    return Profile(
        duties=list(req.responsibilities),
        families=dict(req.families),
        required=list(req.skills_required),
        preferred=list(req.skills_preferred),
        supported=supported,
        missing=list(getattr(req, "skills_missing", []) or []),
        methods={s for s in asked if s in METHOD_TOOLS},
        deliverables={k for k, rx in DELIVERABLES.items() if re.search(rx, text, re.I)},
        terms=set(getattr(req, "terms", set()) or set()),
    )


def _skill_hits(c: Candidate, p: Profile) -> tuple[float, list[str]]:
    from resume.requirements import shown

    text = c.as_text()
    req_hits = [s for s in p.required if s in p.supported and shown(s, text)]
    pref_hits = [s for s in p.preferred if s in p.supported and shown(s, text)]
    possible = [s for s in p.required if s in p.supported] + [s for s in p.preferred if s in p.supported]
    if not possible:
        return 0.5, []
    want = len([s for s in p.required if s in p.supported]) + 0.5 * len([s for s in p.preferred if s in p.supported])
    # A single line cannot show everything; a summary or skills section can show more.
    cap = {"skills": want, "summary": min(want, 4.0)}.get(c.section, min(want, 2.0))
    got = len(req_hits) + 0.5 * len(pref_hits)
    value = min(1.0, got / max(cap, 1.0))
    if c.section == "skills" and c.lines:
        # Emphasis: what is asked should sit in the first two lines, where a recruiter looks.
        top = " ".join(", ".join(ln["items"]) for ln in c.lines[:2])
        early = [s for s in req_hits + pref_hits if shown(s, top)]
        value = 0.75 * value + 0.25 * (len(early) / max(1, len(req_hits + pref_hits)))
    return value, req_hits + pref_hits


def score(c: Candidate, p: Profile) -> Scored:
    reasons: list[str] = []
    # responsibilities (duties, family, the posting's own words)
    if p.duties:
        covered = [d for d in p.duties if d in c.competencies]
        duty = min(1.0, len(covered) / min(3, len(p.duties)))
        if covered:
            reasons.append("shows " + ", ".join(covered[:3]))
    else:
        duty, covered = 0.5, []
    fam_total = sum(p.families.values())
    fam = (sum(v for f, v in p.families.items() if f in c.job_families) / fam_total) if fam_total else 0.5
    # A line written for every role family is written for none in particular.
    fam *= {0: 0.0, 1: 1.0, 2: 1.0, 3: 0.85}.get(len(c.job_families), 0.7)
    words = {t for t in tokens(c.as_text()) if len(t) > 2}
    term_hits = sorted(words & p.terms)
    term = min(1.0, len(term_hits) / 6)
    responsibilities = 0.5 * duty + 0.3 * fam + 0.2 * term
    if term_hits:
        reasons.append("uses the posting's words: " + ", ".join(term_hits[:4]))

    skills, hits = _skill_hits(c, p)
    if hits:
        reasons.append("names " + ", ".join(hits[:4]))

    evidence = float(c.scores.get("specificity", 0))

    wanted = p.methods | p.deliverables
    if wanted:
        have = (set(c.tools) & p.methods) | (set(c.deliverables) & p.deliverables)
        methods = min(1.0, len(have) / min(3, len(wanted)))
        if have:
            reasons.append("delivers " + ", ".join(sorted(have)[:3]))
    else:
        methods = 0.5

    clarity = 0.6 * float(c.scores.get("readability", 0)) + 0.4 * float(c.scores.get("completeness", 0))

    parts = {"responsibilities": responsibilities, "skills": skills, "evidence": evidence,
             "methods": methods, "clarity": clarity}
    weighted = {k: round(v * WEIGHTS[k], 1) for k, v in parts.items()}
    return Scored(c, round(sum(weighted.values()), 1), weighted, reasons)


def _substance(c: Candidate) -> set[str]:
    """The facts a line states (atoms that only name the job or project left out)."""
    return {a for a in c.evidence if not a.endswith("_ctx") and a not in ("predis_role", "education",
                                                                          "intro_decisions", "skills")}


# --- combination -----------------------------------------------------------------


def _experience(scored: list[Scored], p: Profile, k: int = EXPERIENCE_BULLETS, beam: int = 40) -> list[Scored]:
    """Best set of k bullets: high scores, one per piece of work, results stated once,
    most of the posting's duties covered, little overlap."""
    pool = sorted(scored, key=lambda s: -s.total)[:30]
    states: list[tuple[float, list[Scored]]] = [(0.0, [])]
    for _ in range(k):
        nxt: list[tuple[float, list[Scored]]] = []
        for _, chosen in states:
            fams = {s.cand.family for s in chosen}
            used = set().union(*(_substance(s.cand) for s in chosen)) if chosen else set()
            once = used - CREDIT_ATOMS
            for s in pool:
                if s in chosen or s.cand.family in fams:
                    continue
                sub = _substance(s.cand)
                if sub & once:
                    continue
                combo = chosen + [s]
                nxt.append((_combo_value(combo, p), combo))
        if not nxt:
            break
        nxt.sort(key=lambda t: -t[0])
        seen, states = set(), []
        for v, combo in nxt:
            key = frozenset(id(s) for s in combo)
            if key not in seen:
                seen.add(key)
                states.append((v, combo))
            if len(states) >= beam:
                break
    best = max(states, key=lambda t: t[0])[1] if states else []
    return sorted(best, key=lambda s: -s.total)


def _combo_value(combo: list[Scored], p: Profile) -> float:
    base = sum(s.total for s in combo)
    duties = set().union(*(set(s.cand.competencies) for s in combo)) & set(p.duties)
    atoms: list[str] = []
    for s in combo:
        atoms += list(_substance(s.cand))
    overlap = len(atoms) - len(set(atoms))
    return base + 4.0 * len(duties) - 3.0 * overlap


def _projects(scored: list[Scored], p: Profile | None = None, lib: Library | None = None,
              k: int = PROJECTS) -> list[tuple[str, list[Scored]]]:
    """The k projects that together show most of what the posting asks for,
    each with its best pair of bullets that do not repeat a fact."""
    by_project: dict[str, list[Scored]] = {}
    for s in scored:
        by_project.setdefault(s.cand.project, []).append(s)
    options = []
    for name, items in by_project.items():
        items = sorted(items, key=lambda s: -s.total)
        best_pair, best_val = [], -1.0
        for i, a in enumerate(items[:12]):
            for b in items[i + 1:12]:
                if _substance(a.cand) & _substance(b.cand):
                    continue
                val = a.total + b.total
                if val > best_val:
                    best_pair, best_val = [a, b], val
        if not best_pair and items:
            best_pair, best_val = [items[0]], items[0].total
        options.append((best_val, name, best_pair))
    options.sort(key=lambda t: -t[0])
    if p is None or lib is None or len(options) <= k:
        return [(name, pair) for _, name, pair in options[:k]]

    # Skills each project's evidence shows, so the pair can complement each other
    # (a SQL/Power BI project next to a Python one when the posting wants both).
    from resume.library import PROJECT_OWNER as owner_of

    shows: dict[str, set[str]] = {}
    for _, name, _ in options:
        tools: set[str] = set()
        for a in lib.atoms.values():
            if a.owner == owner_of.get(name):
                tools |= a.tools
        shows[name] = tools & set(p.supported)
    required = set(p.required)
    best, best_val = None, -1.0
    from itertools import combinations

    for combo in combinations(options, k):
        covered = set().union(*(shows[name] for _, name, _ in combo))
        val = sum(v for v, _, _ in combo) + 8.0 * len(covered & required) + 4.0 * len(covered - required)
        if val > best_val:
            best, best_val = combo, val
    chosen = sorted(best, key=lambda t: -t[0])
    return [(name, pair) for _, name, pair in chosen]


def _summary(scored: list[Scored], experience: list[Scored]) -> tuple[Scored | None, list[Scored]]:
    """Best summary; one that mostly restates the chosen bullets loses a little."""
    exp_atoms = set().union(*(_substance(s.cand) for s in experience)) if experience else set()
    ranked = []
    for s in scored:
        sub = _substance(s.cand)
        repeat = len(sub & exp_atoms) / len(sub) if sub else 0
        ranked.append((s.total - 12.0 * max(0.0, repeat - 0.5), s))
    ranked.sort(key=lambda t: -t[0])
    return (ranked[0][1] if ranked else None), [s for _, s in ranked[1:6]]


@dataclass
class Composition:
    summary: Scored | None
    summary_alternates: list[Scored]
    experience: list[Scored]
    experience_alternates: dict[str, list[Scored]]     # family -> shorter / other options
    projects: list[tuple[str, list[Scored]]]
    skills: Scored | None
    skills_alternates: list[Scored]
    profile: Profile
    covered: list[str] = field(default_factory=list)          # posting duties shown on the page
    skills_shown: list[str] = field(default_factory=list)     # supported skills named on the page
    uncovered: list[str] = field(default_factory=list)        # backed by evidence, not on the page
    keywords: list[str] = field(default_factory=list)         # posting words used on the page
    new_candidates: list[dict] = field(default_factory=list)
    # Spare content for a short page (see the module docstring).
    fill_projects: dict[str, list[Scored]] = field(default_factory=dict)       # project -> best three
    spare_projects: list[tuple[str, list[Scored]]] = field(default_factory=list)
    skills_ranked: list[Scored] = field(default_factory=list)

    def texts(self) -> list[str]:
        out = [self.summary.cand.text] if self.summary else []
        out += [s.cand.text for s in self.experience]
        for _, items in self.projects:
            out += [s.cand.text for s in items]
        if self.skills:
            out.append(self.skills.cand.as_text())
        return out

    def record(self) -> dict:
        return {
            "summary": self.summary.as_record() if self.summary else None,
            "summary_runners_up": [s.as_record() for s in self.summary_alternates[:3]],
            "experience": [s.as_record() for s in self.experience],
            "projects": [{"project": name, "bullets": [s.as_record() for s in items]} for name, items in self.projects],
            "skills": self.skills.as_record() if self.skills else None,
            "requirements_addressed": {"duties": self.covered, "skills": self.skills_shown},
            "requirements_not_shown": self.uncovered,
            "keywords_incorporated": self.keywords,
            "new_candidates": self.new_candidates,
        }


def one_line_pool(approved: list[Candidate]) -> list[Candidate]:
    """Every bullet on the page prints on one line and says what changed
    (validate.page_ready). A piece of work (or a project) with too few such
    wordings keeps its other ones, so no fact is lost because of the rule."""
    from collections import Counter

    from resume.validate import page_ready

    keep = [c for c in approved if page_ready(c)]
    have = Counter(c.category for c in keep if c.section in ("experience", "project"))
    need = {"experience": 1, "project": BULLETS_PER_PROJECT}
    for c in approved:
        if not page_ready(c) and have[c.category] < need[c.section]:
            keep.append(c)
    return keep


def gated_projects(bank, p: Profile) -> set[str]:
    """Projects this posting should not show: facts.json `only_if_asked` lists
    the skills that earn the project a place (Netflix: Python, 2026-11-03)."""
    out = set()
    for proj in (bank.projects if bank is not None else []):
        need = proj.get("only_if_asked") or []
        if need and not any(s in p.supported for s in need):
            out.add(proj.get("name", ""))
    return out


def _drop_gated(approved: list[Candidate], gated: set[str], lib: Library) -> list[Candidate]:
    """Leave out the lines of gated projects, and summaries that talk about them."""
    if not gated:
        return approved
    from resume.library import PROJECT_OWNER

    owners = {PROJECT_OWNER.get(n, "") for n in gated} - {""}

    def talks_about(c: Candidate) -> bool:
        return any(a in lib.atoms and lib.atoms[a].owner in owners for a in c.evidence)

    return [c for c in approved if not (c.section == "project" and c.project in gated)
            and not (c.section == "summary" and talks_about(c))]


def compose(job: Job, req, lib: Library, llm=None, bank=None) -> Composition:
    p = profile(job, req)
    gated = gated_projects(bank, p)
    approved = _drop_gated(one_line_pool(lib.approved()), gated, lib)
    scored = {c.id: score(c, p) for c in approved}

    exp_pool = [scored[c.id] for c in approved if c.section == "experience"]
    experience = _experience(exp_pool, p)
    projects = _projects([scored[c.id] for c in approved if c.section == "project"], p, lib)
    # A summary may only talk about projects the page shows (2026-11-03).
    from resume.library import PROJECT_OWNER

    hidden = set(PROJECT_OWNER.values()) - {PROJECT_OWNER.get(n, "") for n, _ in projects}
    fitting = [c for c in approved if not (c.section == "summary" and any(
        a in lib.atoms and lib.atoms[a].owner in hidden for a in c.evidence))]
    if any(c.section == "summary" for c in fitting):
        approved = fitting
    summary, summary_alts = _summary([scored[c.id] for c in approved if c.section == "summary"], experience)
    skills_ranked = sorted((scored[c.id] for c in approved if c.section == "skills"), key=lambda s: -s.total)

    comp = Composition(summary, summary_alts, experience, {}, projects,
                       skills_ranked[0] if skills_ranked else None, skills_ranked[1:4], p)
    _keyword_pass(comp, scored, approved, p)
    _extend_summary(comp, p, lib, bank, gated)

    for s in comp.experience:
        # Shorter wordings of the same piece of work, for when the page is full.
        taken: set[str] = set()
        for e in comp.experience:
            if e is not s:
                taken |= _substance(e.cand) - CREDIT_ATOMS
        alts = [x for x in exp_pool if x.cand.family == s.cand.family and x is not s
                and len(x.cand.text) < len(s.cand.text) and not ((_substance(x.cand) - CREDIT_ATOMS) & taken)]
        comp.experience_alternates[s.cand.id] = sorted(alts, key=lambda x: -x.total)[:4]
    comp.summary_alternates = [s for s in sorted((scored[c.id] for c in approved if c.section == "summary"),
                                                 key=lambda s: -s.total) if comp.summary and s is not comp.summary][:5]
    _spare_content(comp, scored, approved)
    comp.skills_ranked = skills_ranked
    _coverage(comp, lib)

    if llm is not None and bank is not None and comp.uncovered:
        from resume.generate import fill_gaps

        new = fill_gaps(job, comp, lib, llm, bank)
        if any(n.get("status") == "approved" for n in new):
            comp = compose(job, req, lib, llm=None, bank=bank)   # choose again, new lines included
        comp.new_candidates = new
    return comp


# --- a fuller summary -------------------------------------------------------------

# Your own summaries run to four sentences (about 75 words): who you are, the
# work, the projects or skills, the leadership. A shorter chosen summary gets
# one more sentence from the sentence bank (2026-11-03).
SUMMARY_SENTENCES = 4
# Sentence bank prefixes: K = skills, J = projects, L = leadership and certifications.
EXTENSION_KINDS = ("K", "J", "L")


def _sentence_bank() -> dict[str, dict]:
    import json

    from resume.library import AUTHORED_DIR

    path = AUTHORED_DIR / "summaries.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("sentences", {})


def _kind(sid: str) -> str:
    return re.match(r"[A-Z]+", sid).group(0) if re.match(r"[A-Z]+", sid) else ""


def _extend_summary(comp: Composition, p: Profile, lib: Library, bank, gated: set[str]) -> None:
    """Add the best-fitting skills, projects or leadership sentence to a summary
    shorter than four sentences. The longer summary must pass the same evidence
    check as every library line, else the summary stays as it was."""
    from resume.bank import _key
    from resume.library import PROJECT_OWNER, validate
    from resume.validate import sentences

    if comp.summary is None or bank is None:
        return
    base = comp.summary.cand
    parts = sentences(base.text)
    if len(parts) >= SUMMARY_SENTENCES:
        return
    sbank = _sentence_bank()
    by_text = {_key(v["text"]): k for k, v in sbank.items()}
    have = {_kind(by_text[_key(s)]) for s in parts if _key(s) in by_text}
    gated_owners = {PROJECT_OWNER.get(n, "") for n in gated} - {""}
    # A projects sentence may only name projects the page shows.
    shown_owners = {PROJECT_OWNER.get(n, "") for n, _ in comp.projects}
    other_projects = set(PROJECT_OWNER.values()) - shown_owners
    base_facts = _substance(base)
    best: Scored | None = None
    for sid, s in sbank.items():
        kind = _kind(sid)
        if kind not in EXTENSION_KINDS or kind in have:
            continue
        ev = list(s.get("evidence", []))
        if any(a in lib.atoms and lib.atoms[a].owner in gated_owners | other_projects for a in ev):
            continue
        extra = Candidate(id="_", section="summary", category="summary", family="summary", evidence=ev)
        if _substance(extra) & base_facts:
            continue   # one fact once
        cand = Candidate(
            id=f"{base.id}+{sid}", section="summary", category="summary", family=base.family,
            text=f"{base.text} {s['text']}", evidence=base.evidence + [a for a in ev if a not in base.evidence],
            job_families=list(base.job_families), angle=f"{base.angle} + {kind} sentence".strip(" +"),
            generation_method=base.generation_method, model=base.model,
        )
        validate(cand, lib.atoms, bank)
        if not cand.approved:
            continue
        sc = score(cand, p)
        if best is None or sc.total > best.total:
            best = sc
    if best is not None:
        best.reasons.append(f"fuller summary: {base.id} plus one sentence")
        comp.summary = best


def _best_set(items: list[Scored], n: int, keep: list[Scored] | tuple = ()) -> list[Scored]:
    """The n bullets of one project with the highest total score that state no
    fact twice. A set that keeps the bullets already chosen gets a small lead,
    so the page changes as little as possible. Kept bullets stay first."""
    from itertools import combinations

    pool = sorted(items, key=lambda s: -s.total)[:12]
    pool += [k for k in keep if all(k is not s for s in pool)]
    kept_ids = {id(k) for k in keep}
    best, best_val = [], -1.0
    for combo in combinations(pool, n):
        subs = [_substance(s.cand) for s in combo]
        if any(subs[i] & subs[j] for i in range(n) for j in range(i + 1, n)):
            continue
        val = sum(s.total for s in combo) + MAX_SCORE_LOSS * sum(id(s) in kept_ids for s in combo)
        if val > best_val:
            best, best_val = list(combo), val
    kept = [k for k in keep if any(k is s for s in best)]
    return kept + sorted((s for s in best if all(s is not k for k in kept)), key=lambda s: -s.total)


def _spare_content(comp: Composition, scored: dict[str, Scored], approved: list[Candidate]) -> None:
    """Content held back for a page that ends short: a third bullet per shown
    project (one-line wordings only) and the project that was left off."""
    from resume.validate import page_ready

    shown = {name for name, _ in comp.projects}
    for name, items in comp.projects:
        mine = [scored[c.id] for c in approved if c.section == "project" and c.project == name and page_ready(c)]
        trio = _best_set(mine, BULLETS_PER_PROJECT + 1, keep=items)
        if len(trio) == BULLETS_PER_PROJECT + 1:
            comp.fill_projects[name] = trio
    others: dict[str, list[Scored]] = {}
    for c in approved:
        if c.section == "project" and c.project not in shown:
            others.setdefault(c.project, []).append(scored[c.id])
    spare = []
    for name, items in others.items():
        pair = _best_set(items, BULLETS_PER_PROJECT) or sorted(items, key=lambda s: -s.total)[:1]
        spare.append((sum(s.total for s in pair), name, pair))
        ready = [s for s in items if page_ready(s.cand)]
        trio = _best_set(ready, BULLETS_PER_PROJECT + 1, keep=[s for s in pair if page_ready(s.cand)])
        if len(trio) == BULLETS_PER_PROJECT + 1:
            comp.fill_projects[name] = trio
    comp.spare_projects = [(name, pair) for _, name, pair in sorted(spare, key=lambda t: -t[0])]


KEYWORD_WEIGHT = 2.5      # points per posting word the page uses (only words your facts contain)
MAX_SCORE_LOSS = 5.0      # a swap may cost a line at most this much of its own score


def _page_terms(comp: Composition, wanted: set[str]) -> int:
    from resume.validate import stem

    words = {stem(t) for t in tokens(" ".join(comp.texts()))}
    return len(words & wanted)


def _keyword_pass(comp: Composition, scored: dict[str, Scored], approved: list[Candidate], p: Profile) -> None:
    """Whole-page optimisation: swap a line for another verified wording of
    nearly the same strength when the page then uses more of the posting's own
    words. No new facts, no repeated facts, no keyword stuffing (each swap is
    a complete, approved line)."""
    from resume.validate import stem

    wanted = {stem(t) for t in p.terms if len(t) > 3}
    if not wanted:
        return

    def value() -> float:
        chosen = ([comp.summary] if comp.summary else []) + comp.experience + \
                 [x for _, items in comp.projects for x in items] + ([comp.skills] if comp.skills else [])
        v = sum(s.total for s in chosen) + KEYWORD_WEIGHT * _page_terms(comp, wanted)
        if comp.summary:   # a summary that only restates the bullets loses, as in _summary()
            exp_atoms = set().union(*(_substance(s.cand) for s in comp.experience)) if comp.experience else set()
            sub = _substance(comp.summary.cand)
            v -= 12.0 * max(0.0, (len(sub & exp_atoms) / len(sub) if sub else 0) - 0.5)
        return v

    for _ in range(3):
        improved = False
        # summary
        if comp.summary:
            best, best_v = None, value()
            current = comp.summary
            for c in approved:
                if c.section != "summary" or c.id == current.cand.id:
                    continue
                alt = scored[c.id]
                if alt.total < current.total - MAX_SCORE_LOSS:
                    continue
                comp.summary = alt
                v = value()
                if v > best_v + 0.01:
                    best, best_v = alt, v
                comp.summary = current
            if best is not None:
                comp.summary, improved = best, True
        # project bullets: another wording from the same project, no shared fact with its partner
        for idx, (name, items) in enumerate(comp.projects):
            for pos, cur in enumerate(list(items)):
                partner = [x for i, x in enumerate(items) if i != pos]
                best, best_v = None, value()
                for c in approved:
                    if c.section != "project" or c.project != name or c.id in {x.cand.id for x in items}:
                        continue
                    if any(_substance(c) & _substance(x.cand) for x in partner):
                        continue
                    alt = scored[c.id]
                    if alt.total < cur.total - MAX_SCORE_LOSS:
                        continue
                    items[pos] = alt
                    v = value()
                    if v > best_v + 0.01:
                        best, best_v = alt, v
                    items[pos] = cur
                if best is not None:
                    items[pos], improved = best, True
        # skills section: another approved configuration of nearly the same strength
        if comp.skills:
            cur = comp.skills
            best, best_v = None, value()
            for c in approved:
                if c.section != "skills" or c.id == cur.cand.id or scored[c.id].total < cur.total - MAX_SCORE_LOSS:
                    continue
                comp.skills = scored[c.id]
                v = value()
                if v > best_v + 0.01:
                    best, best_v = scored[c.id], v
                comp.skills = cur
            if best is not None:
                comp.skills, improved = best, True
        # experience: same piece of work, no fact that another bullet already states
        for pos, cur in enumerate(list(comp.experience)):
            others = [x for i, x in enumerate(comp.experience) if i != pos]
            taken = set().union(*(_substance(x.cand) for x in others)) - CREDIT_ATOMS if others else set()
            best, best_v = None, value()
            for c in approved:
                if c.section != "experience" or c.family != cur.cand.family or c.id == cur.cand.id:
                    continue
                if (_substance(c) - CREDIT_ATOMS) & taken:
                    continue
                alt = scored[c.id]
                if alt.total < cur.total - MAX_SCORE_LOSS:
                    continue
                comp.experience[pos] = alt
                v = value()
                if v > best_v + 0.01:
                    best, best_v = alt, v
                comp.experience[pos] = cur
            if best is not None:
                comp.experience[pos], improved = best, True
        if not improved:
            break


def _coverage(comp: Composition, lib: Library) -> None:
    from resume.requirements import RESPONSIBILITIES, find, shown

    text = " ".join(comp.texts())
    p = comp.profile
    page_comp = set()
    for s in ([comp.summary] if comp.summary else []) + comp.experience + [x for _, i in comp.projects for x in i]:
        page_comp |= set(s.cand.competencies)
    comp.covered = [d for d in p.duties if d in page_comp or find(RESPONSIBILITIES[d], text)]
    comp.skills_shown = [s for s in p.supported if shown(s, text)]
    # Duties your evidence could show (some approved candidate shows them) but the page does not.
    possible = set()
    for c in lib.approved():
        if c.section in ("experience", "project", "summary"):
            possible |= set(c.competencies)
    comp.uncovered = [d for d in p.duties if d not in comp.covered and d in possible] + \
                     [s for s in p.supported if s not in comp.skills_shown]
    page_words = set(tokens(text))
    comp.keywords = sorted(w for w in p.terms & page_words if len(w) > 3)[:40]
