"""Check a resume content candidate against your evidence and for quality.

New wording is allowed. New facts are not. A candidate passes only when:

  * every atom it cites is actually expressed in it (no decorative citations)
  * every number in it belongs to a cited atom, next to the words that give
    it its meaning ("25%" must sit with "average" and "ranking")
  * every tool or method it names is one the cited atoms show
  * every other word is either a neutral style word or a word of the cited
    atoms (their facts.json text plus a few plain synonyms), checked sentence
    by sentence, so a Predis.ai sentence cannot borrow "Power BI" from a project
  * one sentence never joins different pieces of work (Predis.ai and a project)
  * nothing inflates ownership, seniority or results, and nothing is vague
  * it reads as a complete, concise resume line for its section

Every failure is returned as a plain reason; an empty list means it passed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from resume.bank import FactBank, _key
from resume.evidence import (COMPATIBLE, NEUTRAL_OWNERS, PROJECT_OWNERS, Atom,
                             skill_item_ok, split_items, tokens)

VALIDATOR_VERSION = "v3"   # v2 (2026-10-28): bullets scored for one printed line; v3 (2026-11-03): 4-sentence summaries

STYLE = set("""
a an the and or of to for with without by on in into onto across through throughout using via from at as
while before after during then so that which who whose where when each both its their this these those it was
were be been being is are can could more most less than per within between over under up out also only plus
all including such other toward towards alongside along based versus not how what able well about them
making letting once had has have down served laid set gave giving provided providing became overall include
includes
""".split())

GENERIC = set("""
data analysis analyses analytics analytical analyze analyzed analyzing insight insights finding findings result
results outcome outcomes approach method methods methodology process processes work decision decisions evidence
evidence-based data-driven structured practical measurable clear clearer actionable business question questions
problem problems pattern patterns performance metric metrics project projects portfolio skill skills tool tools
technique techniques experience hands-on examined examining evaluated evaluating investigated explored exploring
compared comparing measured measuring quantified quantifying identified identifying identify interpreted
interpreting summarized summarizing prepared preparing combined combining applied applying apply used use
turned turning translated translating converted converting produced producing mapped mapping understand
understanding key core level change changes impact dataset datasets detail details view focus focused
time break breaking broke surfaced surfacing map
""".split())

# Positioning words a summary may use (never claims about a piece of work).
SUMMARY_EXTRA = set("""
early-career entry-level analytics-focused background combines blending brings bring pairs pairing grounded
backed spanning strengths
""".split())

ACTION_VERBS = set("""
analyzed designed executed ran developed defined shaped built wrote queried calculated computed segmented
ranked identified cleaned performed conducted applied explored tracked monitored improved enhanced integrated
upgraded extended simplified streamlined scaled validated tested refined translated turned converted measured
quantified prepared structured optimized visualized uncovered surfaced investigated evaluated examined compared
broke combined created mapped aggregated filtered grouped standardized summarized reported informed guided used
expanded produced added raised lifted formulated cut iterated
""".split())

LABELS = {
    # yours
    "Languages & Databases", "BI & Analytics Tools", "Analytics Methods", "Product & Business",
    "Visualization & Reporting", "Business Analysis & Consulting", "Soft Skills", "Programming & Databases",
    "Data Analytics", "Professional Skills",
    # neutral headers for regrouping the same items
    "SQL & Databases", "Python & Libraries", "BI & Visualization", "Analysis Methods", "Experimentation & Growth",
    "Growth & Marketing Analytics", "Product Analytics", "Business & Strategy", "Reporting & KPIs",
    "Data Preparation", "SQL Techniques", "Spreadsheets & BI", "Core Tools", "Decision Support",
    "SEO & Experimentation", "Consulting Toolkit", "Business Metrics", "Data Tools", "Analytics Tools",
    "Languages & Libraries", "Dashboards & Reporting", "Experimentation", "Growth Metrics",
}

# Skills-line items that are not in your skill lines but are shown by your
# work (name -> the atom that shows it).
SKILL_EXTRA = {
    "Window Functions": "spotify_sql", "CTEs": "spotify_sql", "Subqueries": "spotify_sql",
    "Schema Design": "spotify_prep", "Query Optimization": "spotify_prep",
    "Interactive Dashboards": "pizza_dashboard", "Dashboard Design": "pizza_dashboard",
    "Slicers & Drill-downs": "pizza_dashboard", "Data Visualization": "pizza_dashboard",
    "Trend Analysis": "pizza_trends", "Sales Segmentation": "pizza_segments", "Segmentation": "pizza_segments",
    "Data Aggregation": "netflix_aggregation", "Filtering & Aggregation": "netflix_aggregation",
    "LLM-driven Analysis": "llm_enhance", "SEO Strategy": "seo_strategy",
    "Experiment Tracking": "tracking", "Ranking Trend Tracking": "tracking",
    "Controlled Experiments": "ab_design", "Experiment Design": "ab_design",
}

_NUMBER = re.compile(r"(?<![\w.])\d[\d,]*(?:\.\d+)?\+?%?")
_NAMED_NUMBERS = re.compile(r"Google Analytics 4|\bGA4\b|Srijan'25|Srijan’25|MRR/ARR", re.I)
_WORD_NUMBERS = {"five": "5", "ten": "10", "thirty": "30"}
_BAD_WORD_NUMBERS = re.compile(
    r"\b(one|two|three|four|six|seven|eight|nine|eleven|twelve|twenty|forty|fifty|hundreds?|thousands?|"
    r"dozens?|millions?|lakhs?|crores?)\b", re.I)

_PREDIS_KEYS = re.compile(r"predis|growth marketing|\bseo\b|\bA/B\b|\bLLM|ranking|recommendation (?:system|logic)|"
                          r"\bexperiments?\b", re.I)
_PROJECT_KEYS = re.compile(r"\bprojects?\b|pizza|spotify|netflix|\btracks\b|\btitles\b|\blayoffs?\b|"
                           r"customer purchase", re.I)
_PR_KEYS = re.compile(r"public relations|\bPR\b|srijan|30-member|dignitar", re.I)
_CERT_KEYS = re.compile(r"udemy|deloitte|accenture|bootcamp|job simulation", re.I)
_SKILLS_SENTENCE = re.compile(r"^(?:proficient|skilled|tools|toolkit|working knowledge)\b", re.I)

_OWNERSHIP = re.compile(r"\b(led|lead|leading|managed|managing|manage|owned|owning|spearheaded|headed|supervised|"
                        r"mentored|directed|oversaw|oversee|championed|drove|drive|driving|pioneered|founded|"
                        r"launched|orchestrated)\b", re.I)
_SYSTEM_BUILD = re.compile(r"\b(built|build|building|created|create|creating|developed|develop|developing|architected|"
                           r"engineered|designed|design)\b(?:\W+\w+){0,5}?\W+(system|engine|platform|pipeline)s?\b", re.I)
_INFLATION = re.compile(r"\b(expert|expertise|seasoned|extensive|extensively|veteran|mastery|world-class|"
                        r"track record|years of|significant|significantly|dramatically|drastically|massive|massively|"
                        r"substantial|substantially|greatly|hugely|major|cutting-edge|state-of-the-art|best-in-class|"
                        r"deep|robust|end-to-end ownership|sole|single-handedly|independently)\b", re.I)
_STATS = re.compile(r"statistic|significan|p-value|confidence interval|regression|hypothesis testing", re.I)
_VAGUE = re.compile(r"\b(worked on|responsible for|helped|assisted|various|several|numerous|multiple|etc|synergy|"
                    r"team player|hard-working|hardworking|detail-oriented|results-driven|passionate|dynamic|"
                    r"go-getter|motivated|utilized|leveraged|leveraging)\b", re.I)
_PRONOUN = re.compile(r"\b(I|me|my|we|our|us)\b")
_DASHES = re.compile("[–—]| - ")
_VERSION_A = re.compile(r"google sheets|17\+|\b17\b", re.I)
_ANALYST = re.compile(r"\banalysts?\b(?!\s+(?:bootcamp|job simulation|and accenture))", re.I)
_DURATION = re.compile(r"\b\d+\+?\s*(?:years?|yrs?|months?)\b", re.I)


def stem(w: str) -> str:
    for suf, rep in (("ations", ""), ("ation", ""), ("ings", ""), ("ing", ""), ("ies", "y"), ("ied", "y"),
                     ("ed", ""), ("es", ""), ("s", ""), ("ly", "")):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            w = w[: len(w) - len(suf)] + rep
            break
    if w.endswith("e") and len(w) > 4:
        w = w[:-1]
    return w


def _word_ok(tok: str, allowed: set[str], stems: set[str]) -> bool:
    if tok in allowed or stem(tok) in stems:
        return True
    if "-" in tok or "/" in tok:
        parts = [p for p in re.split(r"[-/]", tok) if p]
        return bool(parts) and all(p in allowed or stem(p) in stems for p in parts)
    return False


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text.strip()) if s.strip()]


def _cue_hit(atom: Atom, text: str, tools_in_text: set[str]) -> bool:
    for cue in atom.cues:
        if cue == "@any_tool":
            if tools_in_text & atom.tools:
                return True
        elif re.search(cue, text, re.I):
            return True
    return False


def detect_tools(text: str) -> set[str]:
    from resume.requirements import SKILLS, find

    return {s for s, pats in SKILLS.items() if find(pats, text)}


@dataclass
class Result:
    errors: list[str] = field(default_factory=list)
    tools: set[str] = field(default_factory=set)
    numbers: list[str] = field(default_factory=list)
    expressed: list[str] = field(default_factory=list)
    owners: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def check_text(text: str, cited: list[str], atoms: dict[str, Atom], section: str) -> Result:
    """Factual checks for prose (summaries and bullets)."""
    r = Result()
    unknown = [c for c in cited if c not in atoms]
    if unknown:
        r.errors.append(f"cites unknown evidence: {', '.join(unknown)}")
        return r
    cited_atoms = [atoms[c] for c in cited]
    if not cited_atoms:
        r.errors.append("cites no evidence")
        return r

    # Global wording rules
    for rx, why in ((_DASHES, "uses a long dash or a spaced hyphen"), (_VERSION_A, "uses version A of the resolved A/B conflict (17+ pages / Google Sheets)"),
                    (_PRONOUN, "uses a personal pronoun"), (_STATS, "claims statistical work your resumes do not show"),
                    (_SYSTEM_BUILD, "claims to have built a system (the SEO system already existed)"),
                    (_DURATION, "states a duration of experience")):
        m = rx.search(text)
        if m:
            r.errors.append(f"{why}: '{m.group(0).strip()}'")
    for rx, why in ((_INFLATION, "inflated or unsupported intensity"), (_VAGUE, "vague wording")):
        m = rx.search(text)
        if m:
            r.errors.append(f"{why}: '{m.group(0)}'")
    allow_own = set().union(*(a.allow_ownership for a in cited_atoms))
    for m in _OWNERSHIP.finditer(text):
        if m.group(0).lower() not in allow_own:
            r.errors.append(f"claims ownership the evidence does not show: '{m.group(0)}'")
    if _ANALYST.search(text):
        r.errors.append("calls you an analyst (a title you have not held)")
    if not text.isascii():
        r.errors.append("contains non-ASCII characters")

    tools_all = detect_tools(text)
    r.tools = tools_all
    # Every cited atom must be expressed somewhere
    for a in cited_atoms:
        if _cue_hit(a, text, tools_all):
            r.expressed.append(a.id)
        else:
            r.errors.append(f"cites '{a.id}' but does not say it")
    cited_ids = {a.id for a in cited_atoms}

    # Sentence by sentence: binding, tools, numbers, words
    style = STYLE | GENERIC | (SUMMARY_EXTRA if section == "summary" else set())
    for sent in sentences(text):
        sent_tools = detect_tools(sent)
        skills_sentence = bool(_SKILLS_SENTENCE.search(sent))
        expressed = [a for a in cited_atoms if _cue_hit(a, sent, sent_tools) and (a.neutral or not skills_sentence)]
        owners = {a.owner for a in expressed if not a.neutral}
        if not skills_sentence:
            if _PREDIS_KEYS.search(sent):
                owners.add("predis")
            if _PROJECT_KEYS.search(sent):
                owners |= ({a.owner for a in cited_atoms if a.owner in PROJECT_OWNERS} or {"projects"})
            if _PR_KEYS.search(sent):
                owners.add("pr")
            if _CERT_KEYS.search(sent):
                owners.add("certs")
        groups = {"projects" if o in PROJECT_OWNERS or o == "projects" else o for o in owners}
        if len(groups) > 1 and not any(owners <= c for c in COMPATIBLE):
            r.errors.append(f"one sentence joins different pieces of work ({', '.join(sorted(owners))}): '{sent[:60]}'")
        r.owners += [o for o in sorted(owners) if o not in r.owners]

        # A claim made without citing the evidence for it breaks the evidence chain.
        for a in atoms.values():
            if (a.id not in cited_ids and a.owner in owners and a.family != "context" and not a.neutral
                    and _cue_hit(a, sent, sent_tools)):
                r.errors.append(f"says '{a.statement[:50]}' without citing '{a.id}'")

        usable = [a for a in cited_atoms if a.owner in owners or (a.owner == "education")]
        if not owners or skills_sentence:
            usable += [a for a in cited_atoms if a.owner == "skills"]
        allowed_tools = set().union(*(a.tools for a in usable)) if usable else set()
        for t in sent_tools - allowed_tools:
            r.errors.append(f"names '{t}', which the cited evidence does not show here")

        # numbers
        plain = _NAMED_NUMBERS.sub(" ", sent)
        allowed_nums = {}
        for a in usable:
            allowed_nums.update(a.numbers)
        toks = tokens(plain)
        for m in _NUMBER.finditer(plain):
            num = m.group(0).rstrip(",")
            r.numbers.append(num)
            if num not in allowed_nums:
                r.errors.append(f"number '{num}' is not in the cited evidence")
                continue
            window = tokens(plain[:m.start()])[-8:] + tokens(plain[m.end():])[:8]
            wstems = {stem(w) for w in window} | set(window)
            for group in allowed_nums[num]:
                if not any(g in window or stem(g) in wstems for g in group):
                    r.errors.append(f"number '{num}' is used without its meaning ({'/'.join(group)})")
        for m in _BAD_WORD_NUMBERS.finditer(plain):
            r.errors.append(f"number word '{m.group(0)}' is not in the evidence")
        for w, digit in _WORD_NUMBERS.items():
            if re.search(rf"\b{w}\b", plain, re.I) and digit not in allowed_nums:
                r.errors.append(f"number word '{w}' is not in the cited evidence")

        # words
        allowed = set(style)
        for a in usable:
            allowed |= a.vocab
        stems = {stem(w) for w in allowed}
        for tok in toks:
            if any(ch.isdigit() for ch in tok):
                continue
            if not _word_ok(tok, allowed, stems):
                r.errors.append(f"word '{tok}' is not supported by the cited evidence")

    # Atom-specific requirements, checked in the sentence that expresses the atom
    for a in cited_atoms:
        home = next((s for s in sentences(text) if _cue_hit(a, s, detect_tools(s))), "")
        if a.requires_any and not any(re.search(p, home, re.I) for p in a.requires_any):
            r.errors.append(f"'{a.id}' needs one of: {', '.join(a.requires_any)}")
        if a.requires_groups:
            need = int(a.requires_groups.get("min", 1))
            got = sum(1 for g in a.requires_groups.get("groups", []) if any(re.search(p, home, re.I) for p in g))
            if got < need:
                r.errors.append(f"'{a.id}' result must be credited to at least {need} of the things your resumes credit it to")
    # de-duplicate messages, keep order
    seen = set()
    r.errors = [e for e in r.errors if not (e in seen or seen.add(e))]
    return r


# --- section quality ------------------------------------------------------------

BULLET_CHARS = (70, 220)
BULLET_WORDS = (10, 36)
# Longest bullet that prints on one line in the template. Measured 2026-10-28
# in the real PDF (bold included): up to 115 characters fit, 119 and up wrap.
ONE_LINE_CHARS = 112


# "by" is not on the list: "tracks by artist and album" says how, not what changed.
_OUTCOME = re.compile(r"\b(to|so|improving|reducing|enabling|which|that|before|while|giving|making|then|"
                      r"for efficient)\b", re.I)
_RESULT_FIRST = re.compile(r"^(improved|raised|lifted|reduced|increased|cut|scaled|identified|uncovered)\b", re.I)


def states_outcome(text: str) -> bool:
    """True when the line goes past what was done to what it led to or was
    for ('... to identify revenue drivers', '... improving output accuracy'),
    or opens with the result ('Improved average ranking position by 25% ...')."""
    if _RESULT_FIRST.search(text.strip()):
        return True
    tail = text.split(",", 1)[-1] if "," in text else text[len(text) // 3:]
    return bool(_OUTCOME.search(tail))


def one_line(c) -> bool:
    """True for a bullet that prints on one line (summaries and skills always pass)."""
    return c.section not in ("experience", "project") or len(c.text) <= ONE_LINE_CHARS


def page_ready(c) -> bool:
    """A bullet fit for the page: one printed line, and it says what changed
    (what was done + how + what it led to). Summaries and skills always pass."""
    return one_line(c) and (c.section not in ("experience", "project") or states_outcome(c.text))
# 2026-11-03: up to 4 sentences, as in your own summaries (about 75 words);
# compose.py adds a skills, projects or leadership sentence to a short one.
SUMMARY_CHARS = (160, 680)
SUMMARY_WORDS = (25, 100)
SUMMARY_SENTENCES = (2, 4)
SKILL_LINE_CHARS = 118


def quality(text: str, section: str, res: Result, atoms: dict[str, Atom], cited: list[str],
            project_owner: str = "") -> list[str]:
    out = []
    words = text.split()
    if section in ("experience", "project"):
        lo, hi = BULLET_CHARS
        if not lo <= len(text) <= hi:
            out.append(f"length {len(text)} chars (bullets must be {lo}-{hi}, two lines at most)")
        if not BULLET_WORDS[0] <= len(words) <= BULLET_WORDS[1]:
            out.append(f"{len(words)} words (bullets must be {BULLET_WORDS[0]}-{BULLET_WORDS[1]})")
        first = words[0].lower().strip(",") if words else ""
        if first not in ACTION_VERBS:
            out.append(f"does not open with a past-tense action verb ('{words[0] if words else ''}')")
        if len(sentences(text)) != 1 or text.count(";") > 1:
            out.append("a bullet must be one sentence")
        if text.count(",") > 6:
            out.append("too many list items for one bullet")
        owners = {atoms[c].owner for c in cited if c in atoms and not atoms[c].neutral}
        if section == "experience" and owners - {"predis"}:
            out.append("experience bullet cites evidence from outside the job")
        if section == "project" and owners - {project_owner}:
            out.append(f"project bullet cites evidence from outside {project_owner}")
        if not any(atoms[c].family != "context" for c in cited if c in atoms):
            out.append("says nothing beyond the job or project name")
    elif section == "summary":
        n = len(sentences(text))
        if not SUMMARY_SENTENCES[0] <= n <= SUMMARY_SENTENCES[1]:
            out.append(f"{n} sentences (a summary has {SUMMARY_SENTENCES[0]}-{SUMMARY_SENTENCES[1]})")
        lo, hi = SUMMARY_CHARS
        if not lo <= len(text) <= hi:
            out.append(f"length {len(text)} chars (summaries must be {lo}-{hi})")
        if not SUMMARY_WORDS[0] <= len(words) <= SUMMARY_WORDS[1]:
            out.append(f"{len(words)} words (summaries must be {SUMMARY_WORDS[0]}-{SUMMARY_WORDS[1]})")
        if "predis" not in res.owners:
            out.append("summary does not mention your work experience")
    if text and not text.rstrip().endswith("."):
        out.append("does not end with a full stop")
    if text and not text[0].isupper():
        out.append("does not start with a capital letter")
    low = [w.lower().strip(".,;()") for w in words]
    for w in set(low):
        if len(w) > 4 and w not in ("analysis", "data") and low.count(w) > 2:
            out.append(f"repeats '{w}' {low.count(w)} times")
    return out


def check_skills(lines: list[dict], bank: FactBank) -> list[str]:
    """A skills configuration: 4-5 lines of 'Label: items', every item yours."""
    out = []
    if not 4 <= len(lines) <= 5:
        out.append(f"{len(lines)} lines (a skills section has 4-5)")
    seen: set[str] = set()
    for ln in lines:
        label, items = ln.get("label", ""), ln.get("items", [])
        if label not in LABELS:
            out.append(f"label '{label}' is not an approved heading")
        if len(items) < 2:
            out.append(f"'{label}' has fewer than 2 items")
        text = f"{label}: {', '.join(items)}."
        if len(text) > SKILL_LINE_CHARS:
            out.append(f"'{label}' line is {len(text)} chars (max {SKILL_LINE_CHARS}, one line on the page)")
        for it in items:
            if not skill_item_ok(it, bank, SKILL_EXTRA):
                out.append(f"'{it}' is not a skill your resumes show")
            k = _key(it.partition("(")[0])
            if k in seen:
                out.append(f"'{it}' appears twice")
            seen.add(k)
        if _DASHES.search(text) or not text.isascii():
            out.append(f"'{label}' has a long dash or non-ASCII text")
    return out
