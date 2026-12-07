"""Candidate brain: grounded context and preference memory for LLM prompts.

The model never gets to invent the candidate. This module builds a compact,
fact-only briefing from three places:

  config profile       what the user says they want
  resume/facts.json    every claim that is allowed to appear in a resume
  jobs.csv + marks     what the user actually applied to, was referred for,
                       or marked NOT_RELEVANT

It is cached once per run, so scoring 500 jobs does not re-read the CSV 500
times. No network calls, no model calls, no invented facts.
"""

from __future__ import annotations

import csv
import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from config import Settings
from core.models import Job

_log = logging.getLogger("jobhunt")

APPLIED = "APPLIED"
REFERRAL = "REFERRAL"
NOT_RELEVANT = "NOT_RELEVANT"
_PREFERENCE_STATUSES = {APPLIED, REFERRAL, NOT_RELEVANT}


def _clean(value: Any) -> str:
    return " ".join(str(value or "").split())


def _key(value: str) -> str:
    return _clean(value).lower().strip(" .,-")


def _top(counter: Counter, n: int = 8) -> list[str]:
    return [name for name, _count in counter.most_common(n) if name]


def _dedupe(values: list[str], limit: int = 10) -> list[str]:
    return list(dict.fromkeys(v for v in values if v))[:limit]


@dataclass
class CandidateMemory:
    """Compact, cacheable candidate context for LLM prompts."""

    name: str = ""
    headline: str = ""
    experience_range: str = ""
    core_skills: list[str] = field(default_factory=list)
    bonus_skills: list[str] = field(default_factory=list)
    target_roles: list[str] = field(default_factory=list)
    target_locations: list[str] = field(default_factory=list)
    pitch: str = ""

    applied_titles: list[str] = field(default_factory=list)
    applied_companies: list[str] = field(default_factory=list)
    referral_titles: list[str] = field(default_factory=list)
    referral_companies: list[str] = field(default_factory=list)
    not_relevant_titles: list[str] = field(default_factory=list)
    not_relevant_companies: list[str] = field(default_factory=list)
    not_relevant_reasons: list[str] = field(default_factory=list)

    facts_block: str = ""

    def to_scoring_context(self, max_items: int = 5) -> str:
        lines = [
            f"Candidate: {self.name}",
            f"Focus: {self.headline}",
            f"Experience: {self.experience_range}",
            f"Core skills: {', '.join(self.core_skills)}",
            f"Bonus skills: {', '.join(self.bonus_skills)}",
            f"Target roles: {', '.join(self.target_roles)}",
            f"Locations: {', '.join(self.target_locations)}",
        ]
        if self.pitch:
            lines.append(f"In own words: {self.pitch}")
        if self.applied_titles:
            lines.append(f"Recently applied to: {', '.join(self.applied_titles[:max_items])}")
        if self.referral_titles:
            lines.append(f"Sought referrals for: {', '.join(self.referral_titles[:max_items])}")
        if self.not_relevant_titles:
            lines.append(f"Marked not relevant: {', '.join(self.not_relevant_titles[:max_items])}")
        return "\n".join(line for line in lines if line.split(": ", 1)[-1].strip())

    def to_deep_context(self, max_items: int = 8) -> str:
        lines = [
            "CANDIDATE PROFILE (verified facts only):",
            f"  Name: {self.name}",
            f"  Headline: {self.headline}",
            f"  Experience target: {self.experience_range}",
            f"  Core skills: {', '.join(self.core_skills)}",
            f"  Bonus skills: {', '.join(self.bonus_skills)}",
            f"  Target role families: {', '.join(self.target_roles)}",
            f"  Target locations: {', '.join(self.target_locations)}",
        ]
        if self.pitch:
            lines.append(f"  Candidate's own summary: {self.pitch}")
        lines += ["", "HISTORICAL PREFERENCES (from your marks in the report):"]
        if self.applied_titles:
            lines.append(f"  APPLIED: {', '.join(self.applied_titles[:max_items])}")
        if self.applied_companies:
            lines.append(f"  APPLIED at: {', '.join(self.applied_companies[:max_items])}")
        if self.referral_titles:
            lines.append(f"  REFERRAL: {', '.join(self.referral_titles[:max_items])}")
        if self.not_relevant_titles:
            lines.append(f"  NOT_RELEVANT: {', '.join(self.not_relevant_titles[:max_items])}")
            if self.not_relevant_reasons:
                lines.append(f"  Because: {'; '.join(self.not_relevant_reasons[:5])}")
        if self.facts_block:
            lines += ["", "VERIFIED RESUME FACTS (never go beyond these):", self.facts_block]
        lines.append("")
        lines.append("Do not invent experience, employers, tools or metrics.")
        return "\n".join(lines)


def _load_facts_skills(facts_path: Path) -> tuple[list[str], list[str]]:
    """Flatten facts.json skills; values may be lists or comma strings."""
    try:
        data = json.loads(facts_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return [], []
    skills = data.get("skills") or {}
    core: list[str] = []
    bonus: list[str] = []
    core_cats = {"languages_databases", "analytics_methods", "product_business",
                 "bi_analytics_tools", "visualization_reporting"}
    if isinstance(skills, dict):
        for cat, values in skills.items():
            items = values if isinstance(values, list) else str(values or "").split(",")
            target = core if cat in core_cats else bonus
            target.extend(_clean(v) for v in items if _clean(v))
    return _dedupe(core, 15), _dedupe(bonus, 15)


def _facts_block(facts_path: Path, limit: int = 2800) -> str:
    """A compact, verbatim-only view of facts.json."""
    try:
        data = json.loads(facts_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    lines: list[str] = []

    identity = data.get("identity") or {}
    if isinstance(identity, dict):
        bits = [identity.get(k) for k in ("name", "location", "github", "linkedin") if identity.get(k)]
        if bits:
            lines.append("Identity: " + " | ".join(_clean(b) for b in bits))

    education = data.get("education") or {}
    if isinstance(education, dict):
        bits = [education.get(k) for k in ("institute", "degree", "gpa", "dates") if education.get(k)]
        if bits:
            lines.append("Education: " + " | ".join(_clean(b) for b in bits))

    for job in (data.get("experience") or [])[:3]:
        if not isinstance(job, dict):
            continue
        head = " at ".join(x for x in (_clean(job.get("title")), _clean(job.get("company"))) if x)
        dates = _clean(job.get("dates"))
        lines.append(f"Experience: {head}" + (f" ({dates})" if dates else ""))
        for bullet in (job.get("bullets") or [])[:5]:
            text = _clean(bullet.get("text") if isinstance(bullet, dict) else bullet)
            if text:
                lines.append(f"  - {text}")

    for project in (data.get("projects") or [])[:4]:
        if not isinstance(project, dict):
            continue
        name, stack = _clean(project.get("name")), _clean(project.get("stack"))
        if name:
            lines.append(f"Project: {name}" + (f" ({stack})" if stack else ""))
        for bullet in (project.get("bullets") or [])[:3]:
            text = _clean(bullet.get("text") if isinstance(bullet, dict) else bullet)
            if text:
                lines.append(f"  - {text}")

    skills = data.get("skills") or {}
    if isinstance(skills, dict):
        flat: list[str] = []
        for values in skills.values():
            items = values if isinstance(values, list) else str(values or "").split(",")
            flat.extend(_clean(v) for v in items if _clean(v))
        if flat:
            lines.append("Skills: " + ", ".join(dict.fromkeys(flat)))
    return "\n".join(lines)[:limit]


def _latest_marks(path: Path) -> dict[str, str]:
    """job_id -> most recent status from report_marks.jsonl."""
    latest: dict[str, str] = {}
    if not path.exists():
        return latest
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            job_id = _clean(row.get("job_id"))
            status = _clean(row.get("status") or row.get("choice")).upper()
            if job_id and status:
                latest[job_id] = status
    except OSError:
        pass
    return latest


def _extract_history(settings: Settings, days_back: int = 365) -> dict[str, list[str]]:
    """Read jobs.csv plus the mark log and count what the user chose."""
    rows: dict[str, dict] = {}
    csv_path = Path(settings.csv_path)
    if csv_path.exists():
        try:
            with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
                for row in csv.DictReader(fh):
                    job_id = _clean(row.get("job_id"))
                    if not job_id:
                        continue
                    rows[job_id] = {
                        "title": _clean(row.get("role")),
                        "company": _clean(row.get("company")),
                        "status": _clean(row.get("status")).upper(),
                        "notes": _clean(row.get("notes")),
                        "updated": _clean(row.get("updated_at")),
                    }
        except (OSError, csv.Error):
            pass

    # The marks log is newer than the CSV, so it wins for the same job id.
    for job_id, status in _latest_marks(Path(settings.data_dir) / "report_marks.jsonl").items():
        row = rows.setdefault(job_id, {})
        row["status"] = status

    cutoff = datetime.now() - timedelta(days=days_back)
    out = {key: [] for key in (
        "applied_titles", "applied_companies", "referral_titles", "referral_companies",
        "not_relevant_titles", "not_relevant_companies", "not_relevant_reasons",
    )}
    for row in rows.values():
        status = row.get("status", "")
        if status not in _PREFERENCE_STATUSES:
            continue
        try:
            stamp = row.get("updated", "").replace(" IST", "").replace("Z", "+00:00")
            if stamp and datetime.fromisoformat(stamp).replace(tzinfo=None) < cutoff:
                continue
        except (ValueError, TypeError):
            pass
        title, company = row.get("title", ""), row.get("company", "")
        if status == APPLIED:
            out["applied_titles"].append(title)
            out["applied_companies"].append(company)
        elif status == REFERRAL:
            out["referral_titles"].append(title)
            out["referral_companies"].append(company)
        elif status == NOT_RELEVANT:
            out["not_relevant_titles"].append(title)
            out["not_relevant_companies"].append(company)
            match = re.search(r"not[ _]?relevant[:\-]\s*([^|]+)", row.get("notes", ""), re.I)
            if match:
                out["not_relevant_reasons"].append(match.group(1).strip()[:100])
    return {key: _dedupe(values) for key, values in out.items()}


class CandidateBrain:
    """Builds and caches the grounded candidate briefing once per run."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._memory: CandidateMemory | None = None

    def get_memory(self) -> CandidateMemory:
        if self._memory is not None:
            return self._memory
        profile = self.settings.profile
        facts_core, facts_bonus = _load_facts_skills(Path(self.settings.resume_facts))
        history = _extract_history(self.settings)
        self._memory = CandidateMemory(
            name=profile.name or "the candidate",
            headline=profile.headline or "Business and Data Analyst",
            experience_range=f"{profile.min_experience}-{profile.max_experience} years",
            core_skills=_dedupe(list(profile.core_skills) + facts_core, 15),
            bonus_skills=_dedupe(list(profile.bonus_skills) + facts_bonus, 15),
            target_roles=profile.target_roles[:10],
            target_locations=profile.target_locations[:8],
            pitch=profile.pitch or "",
            applied_titles=history["applied_titles"],
            applied_companies=history["applied_companies"],
            referral_titles=history["referral_titles"],
            referral_companies=history["referral_companies"],
            not_relevant_titles=history["not_relevant_titles"],
            not_relevant_companies=history["not_relevant_companies"],
            not_relevant_reasons=history["not_relevant_reasons"],
            facts_block=_facts_block(Path(self.settings.resume_facts)),
        )
        _log.debug(
            "candidate brain: %d core skills, %d applied, %d not_relevant",
            len(self._memory.core_skills), len(self._memory.applied_titles),
            len(self._memory.not_relevant_titles),
        )
        return self._memory

    def context(self) -> str:
        """Rich grounded context, cached with the memory."""
        return self.get_memory().to_deep_context()

    def scoring_context(self) -> str:
        return self.get_memory().to_scoring_context()

    def deep_context(self) -> str:
        return self.get_memory().to_deep_context()

    def hint_for(self, job: Job) -> str:
        """One-line warning when this employer or title repeats a past choice."""
        mem = self.get_memory()
        company = _key(job.company)
        role = _key(job.role)
        hints: list[str] = []

        if company and company in {_key(x) for x in mem.applied_companies}:
            hints.append(
                f"You already applied to {job.company}; do not promote a duplicate "
                "unless the role is materially different."
            )
        if company and company in {_key(x) for x in mem.referral_companies}:
            hints.append(f"You have a referral contact at {job.company}; this is worth pursuing.")
        if company and company in {_key(x) for x in mem.not_relevant_companies}:
            hints.append(
                f"You marked a role at {job.company} NOT_RELEVANT before; check the reason "
                "before promoting this one."
            )

        role_tokens = {t for t in _tokens(role) if len(t) > 2}
        for label, titles in (
            ("NOT_RELEVANT", mem.not_relevant_titles),
            ("applied to", mem.applied_titles),
        ):
            for past in titles:
                overlap = role_tokens & {t for t in _tokens(_key(past)) if len(t) > 2}
                if len(overlap) >= 2:
                    hints.append(f"You previously marked a similar title {label}: {past}.")
                    break
        return " ".join(dict.fromkeys(hints))[:500]


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9+#.]+", (text or "").lower())


# Backward-compatible aliases used by the engine and older callers.
Brain = CandidateBrain

_brain_instance: CandidateBrain | None = None


def get_brain(settings: Settings) -> CandidateBrain:
    """Get or create the candidate brain for a run."""
    global _brain_instance
    if _brain_instance is None or _brain_instance.settings is not settings:
        _brain_instance = CandidateBrain(settings)
    return _brain_instance


def clear_brain() -> None:
    """Clear the cached brain (tests)."""
    global _brain_instance
    _brain_instance = None
