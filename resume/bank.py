"""Verified fact bank.

This is the single answer to "tailor my resume without inventing experience".

Every factual claim that may appear in a generated resume lives in facts.json.
Those facts came from the PDFs and nowhere else. The classic engine in
tailor.py can only SELECT and REORDER entries from this bank. The content
library (library.py) may word the same facts differently, but every library
line cites atoms of these facts (content/evidence.json) and passes
validate.py. verify() re-checks the finished document against the bank plus
the approved library lines and refuses to emit anything else.

So the no-invention guarantee is structural, not a prompt instruction a model
can drift away from.

If you add a real achievement, add it here. That is the only way it can ever
appear in a tailored resume.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Bullet:
    """One verified claim, plus what kind of role it is evidence for."""

    text: str
    tags: list[str] = field(default_factory=list)
    source: str = ""           # which resume file this was taken from
    disputed: bool = False     # set when resumes disagree, see conflicts
    group: str = ""            # bullets telling the same work; a resume shows one per group
    bold: list[str] = field(default_factory=list)   # phrases set in bold, as in the template
    code: list[str] = field(default_factory=list)   # phrases set in typewriter, e.g. GROUP BY
    optional: bool = False     # may be dropped to keep the resume on one page (the JEE line)
    cid: str = ""              # content library candidate id, when the wording came from the library
    drop_order: int = 0        # optional lines: which goes first when space is needed (1 = first)

    def matches(self, wanted: set[str]) -> int:
        return len(set(self.tags) & wanted)


@dataclass
class Section:
    name: str
    bullets: list[Bullet] = field(default_factory=list)


@dataclass
class FactBank:
    identity: dict = field(default_factory=dict)
    education: dict = field(default_factory=dict)
    experience: list[dict] = field(default_factory=list)
    projects: list[dict] = field(default_factory=list)
    skills: dict = field(default_factory=dict)
    certifications: list[Bullet] = field(default_factory=list)
    achievements: list[Bullet] = field(default_factory=list)
    conflicts: list[dict] = field(default_factory=list)
    variants: dict = field(default_factory=dict)
    summaries: list[dict] = field(default_factory=list)
    skill_lines: list[dict] = field(default_factory=list)   # template-ready "Label: items" lines
    reference_files: dict = field(default_factory=dict)     # older resumes of yours, used only for the audit

    # -- loading -----------------------------------------------------------

    @classmethod
    def load(cls, path: Path) -> "FactBank":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))

        def bullets(items) -> list[Bullet]:
            out = []
            for b in items or []:
                if isinstance(b, str):
                    out.append(Bullet(text=b))
                else:
                    out.append(
                        Bullet(
                            text=b.get("text", ""),
                            tags=b.get("tags", []),
                            source=b.get("source", ""),
                            disputed=bool(b.get("disputed")),
                            group=b.get("group", ""),
                            bold=list(b.get("bold", [])),
                            code=list(b.get("code", [])),
                            optional=bool(b.get("optional")),
                            drop_order=int(b.get("drop_order") or 0),
                        )
                    )
            return out

        exp = []
        for e in raw.get("experience", []):
            e = dict(e)
            e["bullets"] = bullets(e.get("bullets"))
            exp.append(e)

        proj = []
        for p in raw.get("projects", []):
            p = dict(p)
            p["bullets"] = bullets(p.get("bullets"))
            proj.append(p)

        return cls(
            identity=raw.get("identity", {}),
            education=raw.get("education", {}),
            experience=exp,
            projects=proj,
            skills=raw.get("skills", {}),
            certifications=bullets(raw.get("certifications")),
            achievements=bullets(raw.get("achievements")),
            conflicts=raw.get("conflicts", []),
            variants=raw.get("variants", {}),
            summaries=[
                s for s in (raw.get("summaries") or {}).get("sentences", [])
                if isinstance(s, dict) and s.get("text")
            ],
            skill_lines=[
                ln for ln in (raw.get("skill_lines") or {}).get("lines", [])
                if isinstance(ln, dict) and ln.get("text") and ln.get("label")
            ],
            reference_files=raw.get("reference_files") or {},
        )

    def reference_paths(self) -> list[str]:
        """Reference PDFs relative to the resume folder, e.g. 'reference/OFF_CAMPUS_RESUME.pdf'."""
        ref = self.reference_files or {}
        folder = ref.get("folder", "")
        return [f"{folder}/{name}" if folder else name for name in (ref.get("files") or {}).values()]

    def skill_line_texts(self) -> list[str]:
        return list(self.skills.values()) + [ln["text"] for ln in self.skill_lines]

    # -- skills as individual items ---------------------------------------

    def skill_items(self) -> list[str]:
        """Every individual skill named in your resumes, e.g. 'Power BI (DAX)'.
        A tailored resume may reorder these but never add to them."""
        items: list[str] = []
        for line in self.skill_line_texts():
            for item in split_skill_line(line):
                if item not in items:
                    items.append(item)
        return items

    def allowed_skill_keys(self) -> set[str]:
        keys = set()
        for item in self.skill_items():
            keys.add(_key(item))
            # "Python (Pandas, NumPy)" also allows "Python", "Pandas", "NumPy".
            head, _, inner = item.partition("(")
            keys.add(_key(head))
            for part in inner.rstrip(")").split(","):
                if part.strip():
                    keys.add(_key(part))
        keys.discard("")
        return keys

    # -- verification ------------------------------------------------------

    def all_claims(self) -> set[str]:
        """Every sentence that is allowed to appear in a generated resume."""
        claims: set[str] = set()
        for e in self.experience:
            for b in e["bullets"]:
                claims.add(_key(b.text))
        for p in self.projects:
            for b in p["bullets"]:
                claims.add(_key(b.text))
        for b in self.certifications + self.achievements:
            claims.add(_key(b.text))
        for line in self.skill_line_texts():
            claims.add(_key(line))
        for s in self.summaries:
            claims.add(_key(s["text"]))
        return claims

    def verify(self, document: str, extra_claims: set[str] | None = None,
               extra_skills: set[str] | None = None) -> list[str]:
        """Return any bullet line in `document` that is not a known claim.

        An empty list means every claim in the document traces back to a real
        resume. A non-empty list means something was invented and the caller
        must refuse to write the file. `extra_claims` are normalised texts of
        content-library candidates that passed the evidence validator;
        `extra_skills` are evidence-backed skill items from the library.
        """
        import re as _re

        known = self.all_claims() | set(extra_claims or ())
        self._extra_skills = {_key(s) for s in (extra_skills or ())}
        unknown = []
        for line in document.splitlines():
            line = line.strip()
            if not line.startswith(("- ", "* ", "• ")):
                continue
            body = line[2:].strip()
            if len(body) < 25:
                continue

            # A skills line is rendered as "**Label:** value". The label is
            # formatting, the value is the claim, so check both forms. An
            # invented line wearing a bold label still fails, because its
            # value will not be in the bank either.
            candidates = [body]
            m = _re.match(r"\*\*(.+?):\*\*\s*(.+)", body)
            if m:
                candidates.append(m.group(2))

            if any(_key(c) in known for c in candidates):
                continue
            # A reordered skills line passes when every item in it is a
            # skill from your resumes.
            if m and self._skills_only(m.group(2)):
                continue
            unknown.append(body)
        return unknown

    def _skills_only(self, value: str) -> bool:
        allowed = self.allowed_skill_keys() | getattr(self, "_extra_skills", set())
        items = split_skill_line(value)
        return bool(items) and all(_key(i) in allowed or _key(i.partition("(")[0]) in allowed for i in items)

    def verify_summary(self, summary: str, extra_claims: set[str] | None = None) -> list[str]:
        """Every sentence of a tailored summary must be a verified summary
        sentence from your resumes, or a 'Proficient in ...' sentence that
        names only skills from your resumes. A whole summary that is an
        approved content-library candidate (in `extra_claims`) also passes.
        Returns the sentences that fail."""
        if extra_claims and _key(summary) in extra_claims:
            return []
        known = {_key(s["text"]) for s in self.summaries}
        allowed = self.allowed_skill_keys()
        bad = []
        for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", summary.strip()):
            if not sentence.strip():
                continue
            if _key(sentence) in known:
                continue
            m = re.fullmatch(r"(?:Proficient in|Relevant skills:) (.+)\.", sentence.strip())
            if m:
                # Bracket-aware split, so "Excel (Pivot Tables, Power Query)" stays one item.
                items = split_skill_line(m.group(1).replace(" and ", ", "))
                if items and all(_key(i) in allowed or _key(i.partition("(")[0]) in allowed for i in items):
                    continue
            bad.append(sentence)
        return bad

    def disputed_claims(self) -> list[Bullet]:
        out = []
        for e in self.experience:
            out += [b for b in e["bullets"] if b.disputed]
        for p in self.projects:
            out += [b for b in p["bullets"] if b.disputed]
        return out


def _key(text: str) -> str:
    """Normalise for comparison so whitespace and punctuation differences do
    not look like invented content."""
    return " ".join("".join(c for c in text.lower() if c.isalnum() or c.isspace()).split())


def split_skill_line(line: str) -> list[str]:
    """'SQL (PostgreSQL, MySQL), Python (Pandas).' -> ['SQL (PostgreSQL, MySQL)', 'Python (Pandas)'].
    Commas inside brackets do not split."""
    items, depth, cur = [], 0, ""
    for ch in (line or "").strip().rstrip("."):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            if cur.strip():
                items.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        items.append(cur.strip())
    return items


# -- checking the fact bank against the original PDFs ------------------------


def _pdf_norm(text: str) -> str:
    text = (
        text.replace("ﬁ", "fi").replace("ﬂ", "fl").replace("’", "'")
        .replace("–", "-").replace("—", "-")
    )
    return " ".join(re.sub(r"[^a-z0-9%+#]+", " ", text.lower()).split())


def read_resume_texts(resume_dir: Path, files: list[str]) -> tuple[dict[str, str], list[str]]:
    """Extract normalised text from each resume PDF. Returns (texts, missing)."""
    texts: dict[str, str] = {}
    missing: list[str] = []
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover
        return {}, ["pypdf is not installed, cannot read the PDFs"]
    for name in files:
        path = Path(resume_dir) / name
        if not path.exists():
            missing.append(name)
            continue
        try:
            reader = PdfReader(str(path))
            texts[name] = _pdf_norm("\n".join(p.extract_text() or "" for p in reader.pages))
        except Exception as exc:  # noqa: BLE001
            missing.append(f"{name} (unreadable: {type(exc).__name__})")
    return texts, missing


def audit_against_pdfs(bank: "FactBank", resume_dir: Path, threshold: float = 0.9) -> dict:
    """Check that every claim and skill in facts.json appears in at least one
    of the six PDFs. Word coverage rather than exact match, because PDF text
    extraction splits words ("T echnology") and drops spaces ("on10pages").

    Returns {"missing_files": [...], "unsupported": [(kind, text, coverage)], "checked": n}.
    """
    files = [v.get("file") for v in bank.variants.values() if v.get("file")]
    texts, missing = read_resume_texts(resume_dir, files)
    # Older resumes of yours that are the source of later additions
    # (facts.json reference_files); they back claims but are not versions.
    refs, ref_missing = read_resume_texts(resume_dir, bank.reference_paths())
    missing += ref_missing
    read = len(texts)
    texts.update({f"ref:{k}": v for k, v in refs.items()})
    joined = " ".join(texts.values())
    glued = joined.replace(" ", "")

    def coverage(text: str) -> float:
        words = [w for w in _pdf_norm(text).split() if len(w) > 2]
        if not words:
            return 1.0
        return sum(1 for w in words if f" {w} " in f" {joined} " or w in glued) / len(words)

    claims: list[tuple[str, str]] = []
    # Lines you told the agent directly (source "user:<date>") are in no PDF;
    # they are listed, not checked.
    user_stated = [b.text for e in bank.experience for b in e["bullets"] if b.source.startswith("user:")]
    for e in bank.experience:
        claims += [("experience", b.text) for b in e["bullets"] if not b.source.startswith("user:")]
    for p in bank.projects:
        claims += [("project", b.text) for b in p["bullets"]]
    claims += [("certification", b.text) for b in bank.certifications]
    claims += [("achievement", b.text) for b in bank.achievements]
    claims += [("summary", s["text"]) for s in bank.summaries]
    claims += [("skill", item) for item in bank.skill_items()]

    unsupported = []
    if texts:
        for kind, text in claims:
            cov = coverage(text)
            if cov < threshold:
                unsupported.append((kind, text, round(cov, 2)))
    return {"missing_files": missing, "unsupported": unsupported, "checked": len(claims), "read": read,
            "references_read": len(refs), "user_stated": user_stated}
