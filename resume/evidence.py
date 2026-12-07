"""Atomic evidence behind the resume content library.

resume/content/evidence.json splits facts.json into small claims ("atoms"),
for example "ran A/B tests on 10 pages" or "ranked the top and bottom 5
pizzas". Library candidates cite atoms. The validator (resume/validate.py)
then only lets a candidate use the numbers, tools and words of the atoms it
cites, so new wording is allowed but new facts are not.

audit() proves the atoms themselves add nothing: every number and tool an
atom allows must appear in the facts.json entries it points to.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from resume.bank import FactBank, split_skill_line

EVIDENCE_FILE = Path(__file__).resolve().parent / "content" / "evidence.json"

# Owners whose atoms describe who you are rather than one piece of work. They
# may sit in any sentence; the others bind a sentence to one piece of work.
NEUTRAL_OWNERS = {"education", "skills"}
PROJECT_OWNERS = {"pizza", "spotify", "netflix", "cleaning", "purchase"}
# Owners that may share a sentence (your own v4 summary joins the PR role and
# the job simulations in one sentence).
COMPATIBLE = [{"pr", "certs"}, PROJECT_OWNERS]


@dataclass
class Atom:
    id: str
    owner: str
    family: str
    statement: str
    facts: list[str]
    fact_text: str = ""                     # the facts.json text the atom points to
    sources: list[str] = field(default_factory=list)   # resume versions that contain it
    tools: set[str] = field(default_factory=set)
    numbers: dict[str, list[list[str]]] = field(default_factory=dict)
    cues: list[str] = field(default_factory=list)
    vocab: set[str] = field(default_factory=set)
    requires_any: list[str] = field(default_factory=list)
    requires_groups: dict = field(default_factory=dict)
    allow_ownership: set[str] = field(default_factory=set)

    @property
    def neutral(self) -> bool:
        return self.owner in NEUTRAL_OWNERS


def _resolve(ref: str, bank: FactBank, raw: dict) -> tuple[str, list[str]]:
    """facts.json text and source versions for one pointer."""
    all_versions = list(bank.variants)
    if ref.startswith("summaries:"):
        sid = ref.split(":", 1)[1]
        for s in bank.summaries:
            if s.get("id") == sid:
                return s["text"], [v.strip() for v in s.get("source", "").split(",") if v.strip()]
        raise KeyError(ref)
    parts = ref.split(".")
    head = parts[0]
    if head == "education":
        e = bank.education
        return " ".join(str(v) for v in e.values()), all_versions
    if head == "skills":
        return " ".join(bank.skills.values()), all_versions
    if head == "skill_lines":
        texts = [f"{ln['label']} {ln['text']}" for ln in bank.skill_lines]
        return " ".join(texts), all_versions
    if head in ("certifications", "achievements"):
        items = getattr(bank, head)
        return items[int(parts[1])].text, all_versions
    if head in ("experience", "projects"):
        entry = (bank.experience if head == "experience" else bank.projects)[int(parts[1])]
        if len(parts) == 2:
            keys = ("company", "title", "title_alt", "dates", "place", "name", "stack", "display_stack")
            text = " ".join(str(entry.get(k, "")) for k in keys if entry.get(k))
            if head == "projects":
                versions = [k for k, v in bank.variants.items() if entry.get("name") in (v.get("projects") or [])]
            else:
                versions = all_versions
            return text, versions
        b = entry["bullets"][int(parts[3])]
        return b.text, [v.strip() for v in b.source.split(",") if v.strip()]
    raise KeyError(ref)


def skill_tools(bank: FactBank) -> set[str]:
    """Canonical skills (resume.requirements.SKILLS keys) shown by your skill lines."""
    from resume.requirements import SKILLS, find

    text = " ".join(bank.skill_line_texts())
    return {s for s, pats in SKILLS.items() if find(pats, text)}


def skill_words(bank: FactBank) -> set[str]:
    words: set[str] = set()
    for line in bank.skill_line_texts() + [ln["label"] for ln in bank.skill_lines]:
        words |= set(tokens(line))
    return words


_TOKEN = re.compile(r"[a-z0-9][a-z0-9'+/.&-]*")


def tokens(text: str) -> list[str]:
    """Lowercase word tokens, keeping A/B, B.Tech, drill-downs and 30+ intact."""
    out = []
    for t in _TOKEN.findall(text.lower().replace("’", "'")):
        t = t.rstrip(".'-/&")
        if t.endswith("'s"):
            t = t[:-2]
        if t:
            out.append(t)
    return out


def load_atoms(bank: FactBank, path: Path = EVIDENCE_FILE) -> dict[str, Atom]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    facts_raw = {}
    atoms: dict[str, Atom] = {}
    for a in raw.get("atoms", []):
        texts, versions = [], []
        for ref in a.get("facts", []):
            t, v = _resolve(ref, bank, facts_raw)
            texts.append(t)
            versions += [x for x in v if x not in versions]
        tools = a.get("tools", [])
        vocab = a.get("vocab", "")
        atom = Atom(
            id=a["id"], owner=a.get("owner", ""), family=a.get("family", ""),
            statement=a.get("statement", ""), facts=list(a.get("facts", [])),
            fact_text=" ".join(texts), sources=versions,
            tools=skill_tools(bank) if tools == "@skills" else set(tools),
            numbers={k: [list(g) for g in v] for k, v in (a.get("numbers") or {}).items()},
            cues=list(a.get("cues", [])),
            vocab=(skill_words(bank) if "@skills" in vocab else set())
            | set(tokens(vocab.replace("@skills", ""))),
            requires_any=list(a.get("requires_any", [])),
            requires_groups=dict(a.get("requires_groups") or {}),
            allow_ownership=set(a.get("allow_ownership", [])),
        )
        # The atom's own fact text is always fair wording, and the tools it names
        # are fair to name (the validator still requires the matching atom to be
        # cited before a sentence can say what was done with them).
        atom.vocab |= set(tokens(atom.fact_text))
        if a.get("owner") not in NEUTRAL_OWNERS and a.get("owner") != "certs":
            atom.tools |= _shown_tools(atom.fact_text)
        atoms[atom.id] = atom
    return atoms


def _shown_tools(text: str) -> set[str]:
    from resume.requirements import SKILLS, find

    return {s for s, pats in SKILLS.items() if find(pats, text)}


def audit(bank: FactBank, atoms: dict[str, Atom]) -> list[str]:
    """Problems with the atoms themselves (empty list = every atom is backed by facts.json)."""
    from resume.requirements import SKILLS, shown

    problems = []
    for a in atoms.values():
        text = a.fact_text.lower()
        if not a.fact_text.strip():
            problems.append(f"{a.id}: points to no facts")
        for num in a.numbers:
            if num.lower() not in text and num.rstrip("+%") not in text:
                problems.append(f"{a.id}: number {num} is not in its facts")
        for tool in a.tools:
            if tool not in SKILLS:
                problems.append(f"{a.id}: unknown tool {tool}")
            elif not shown(tool, a.fact_text):
                problems.append(f"{a.id}: tool {tool} is not in its facts")
        if a.owner == "predis" and re.search(r"17\+|google sheets", a.fact_text + " ".join(a.vocab), re.I):
            problems.append(f"{a.id}: uses version A of the resolved A/B conflict")
    return problems


def fingerprint(bank_path: Path, evidence_path: Path = EVIDENCE_FILE) -> str:
    """Changes when facts.json or the evidence file changes."""
    h = hashlib.sha256()
    for p in (bank_path, evidence_path):
        h.update(Path(p).read_bytes())
    return h.hexdigest()[:16]


def skill_item_ok(item: str, bank: FactBank, extra: dict[str, str]) -> bool:
    """True when a skills-line item is one of yours: an item from your skill
    lines (sub-items may be a subset), or an evidence-backed extra item."""
    from resume.bank import _key

    if _key(item) in {_key(k) for k in extra}:
        return True
    allowed = bank.allowed_skill_keys()
    head, _, inner = item.partition("(")
    if _key(item) in allowed:
        return True
    if _key(head) not in allowed:
        return False
    subs = [s for s in inner.rstrip(")").split(",") if s.strip()]
    return all(_key(s) in allowed for s in subs)


def split_items(text: str) -> list[str]:
    return split_skill_line(text)
