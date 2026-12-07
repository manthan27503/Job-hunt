"""Combine rule score and optional LLM opinion into one decision.

The LLM is a tie breaker, not the judge. It can move a score by at most
LLM_MAX_SHIFT points, which stops a hallucinating model from promoting
something absurd to APPLY or burying something good.
"""

from __future__ import annotations

from config import Settings
from core.models import Decision, Job, JobStatus
from intelligence.brain import CandidateBrain, get_brain
from intelligence.llm import LLMClient
from intelligence.pay import extract_pay
from intelligence.rules import ScoreCard, score_job

LLM_MAX_SHIFT = 20

SYSTEM = (
    "You evaluate job postings for one specific candidate. "
    "You are blunt and realistic, not encouraging. "
    "Most jobs are a poor fit and you should say so. "
    "Use only the verified candidate facts given; never invent experience. "
    "Respect the candidate's past decisions. "
    "Reply with JSON only."
)

PROMPT = """Candidate profile:
{profile}

{memory}

Job posting:
Company: {company}
Title: {role}
Location: {location}
Description (truncated): {description}

A rule-based scorer gave this {rule_score}/100 and noted: {rule_notes}

{past_decision}

Judge the genuine fit. Consider whether the seniority, the domain and the
day-to-day work actually line up with what this person can do and wants.
Ignore how enthusiastic the posting sounds.

Reply as JSON with exactly these keys:
  "score": integer 0-100, your own independent judgement
  "reason": one sentence, under 30 words, written to the candidate
  "concern": the single biggest reason this might not work out, or ""
"""


def decide(
    job: Job,
    settings: Settings,
    llm: LLMClient | None = None,
    brain: CandidateBrain | None = None,
) -> tuple[ScoreCard, bool]:
    """Score a job and set its decision fields in place.

    Returns (card, used_llm) so the caller can report how many inference
    calls a run actually made.
    """
    p = settings.profile
    card = score_job(job, p)

    job.rule_score = card.score
    job.matched_skills = ", ".join(card.matched)
    job.missing_skills = ", ".join(card.missing)
    job.role_relevance = card.relevance
    job.skills_alignment = card.skills_alignment
    elig = card.eligibility
    job.eligibility = elig.status
    job.experience = elig.experience.label()
    job.eligibility_notes = "; ".join(elig.notes)[:300]
    job.risks = "; ".join(elig.risks)[:300]
    _record_pay(job)

    if card.killed:
        job.score = 0
        job.decision = Decision.SKIP.value
        job.reason = card.kill_reason
        job.eligibility = "ineligible"
        job.risks = card.kill_reason
        if not job.user_set:
            job.status = JobStatus.SCORED.value
        job.touch()
        return card, False

    final = card.score
    used_llm = False

    in_band = settings.llm_band_low <= card.score <= settings.llm_band_high
    # A WATCH just below the band is exactly the case a second opinion helps.
    borderline_watch = settings.watch_threshold <= card.score < settings.llm_band_low
    if llm is not None and (in_band or borderline_watch) and llm.available():
        # Get or create brain for this run
        if brain is None:
            brain = get_brain(settings)
        memory = brain.scoring_context()
        # Prefer the cached brain hint; fall back to the CSV scan for older callers.
        past_hint = brain.hint_for(job) or _past_decision_hint(job, settings)
        verdict = llm.generate_json(
            PROMPT.format(
                profile=p.summary(),
                memory=memory,
                company=job.company,
                role=job.role,
                location=job.location or "not stated",
                description=(job.description or "")[:2500],
                rule_score=card.score,
                rule_notes="; ".join(card.reasons[:4]),
                past_decision=("Past decision on this candidate: " + past_hint) if past_hint else "",
            ),
            system=SYSTEM,
            task="fast",
            cache_key=f"score:{job.job_id}",
            prompt_version="score.v3",
        )
        if verdict:
            used_llm = True
            try:
                llm_score = int(verdict.get("score", card.score))
            except (TypeError, ValueError):
                llm_score = card.score
            llm_score = max(0, min(100, llm_score))
            job.llm_score = llm_score

            # Blend, then clamp the movement.
            blended = round(card.score * 0.6 + llm_score * 0.4)
            shift = max(-LLM_MAX_SHIFT, min(LLM_MAX_SHIFT, blended - card.score))
            final = max(0, min(100, card.score + shift))

            note = (verdict.get("reason") or "").strip()
            concern = (verdict.get("concern") or "").strip()
            if note:
                card.reasons.insert(0, note)
            if concern:
                card.reasons.append(f"Watch out: {concern}")

    job.score = final
    decision = _bucket(final, settings)
    decision, gate_note = gate(decision, job)
    job.decision = decision.value
    job.reason = _compose_reason(card, used_llm)
    if gate_note:
        job.reason = f"{gate_note}. {job.reason}"[:500]
    # Never overwrite a status you set yourself, e.g. APPLIED, REFERRAL or NOT_RELEVANT.
    if not job.user_set and job.status != JobStatus.DRAFTED.value:
        job.status = JobStatus.SCORED.value
    job.touch()
    return card, used_llm


def _record_pay(job: Job) -> None:
    """Copy a yearly or monthly figure the posting states into the salary
    columns (as a yearly amount), so jobs.csv and the salary floor see it.
    Pay fields a job system filled in are never overwritten."""
    if job.salary_min or job.salary_max:
        return
    pay = extract_pay(job.description or "")
    yearly = pay.annual() if pay is not None else None
    if yearly:
        job.salary_min, job.salary_max = yearly
        job.salary_currency = pay.currency


_ORDER = [Decision.SKIP, Decision.WATCH, Decision.APPLY_LATER, Decision.APPLY]


def _cap(decision: Decision, ceiling: Decision) -> Decision:
    if decision not in _ORDER:
        return decision
    return _ORDER[min(_ORDER.index(decision), _ORDER.index(ceiling))]


def gate(decision: Decision, job: Job) -> tuple[Decision, str]:
    """Hard limits that a high keyword score cannot override.

    - a requirement you do not meet (experience, seniority, location,
      mandatory qualification) caps the job at WATCH
    - a stretch requirement caps it at APPLY_LATER
    - an off-target title caps it at WATCH
    """
    if job.eligibility == "ineligible":
        capped = _cap(decision, Decision.WATCH)
        if capped != decision:
            return capped, f"Not eligible: {job.risks or 'a mandatory requirement is not met'}"
    if job.role_relevance == 0:
        capped = _cap(decision, Decision.WATCH)
        if capped != decision:
            return capped, "Title is outside your target roles"
    if job.eligibility == "stretch":
        capped = _cap(decision, Decision.APPLY_LATER)
        if capped != decision:
            return capped, f"Stretch: {job.risks}"
    return decision, ""


def _bucket(score: int, s: Settings) -> Decision:
    if score >= s.apply_threshold:
        return Decision.APPLY
    if score >= s.later_threshold:
        return Decision.APPLY_LATER
    if score >= s.watch_threshold:
        return Decision.WATCH
    return Decision.SKIP


def _compose_reason(card: ScoreCard, used_llm: bool) -> str:
    # Keep only the reasons that say something, cap the length so the CSV
    # stays readable in a spreadsheet.
    parts = [r for r in card.reasons if r][:4]
    text = ". ".join(p.rstrip(".") for p in parts)
    if used_llm:
        text += " [llm]"
    return text[:500]


def _past_decision_hint(job: Job, settings: Settings) -> str:
    """Check jobs.csv for past decisions on same company/role to guide LLM."""
    try:
        import csv
        from core.models import JobStatus

        csv_path = settings.csv_path
        if not csv_path.exists():
            return ""
        company_lower = job.company.lower()
        role_lower = job.role.lower()
        with csv_path.open(encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row.get("company", "").lower() == company_lower:
                    status = row.get("status", "").upper()
                    if status in (JobStatus.APPLIED.value, JobStatus.REFERRAL.value, "NOT_RELEVANT"):
                        role = row.get("role", "")
                        note = row.get("notes", "")[:200]
                        return f"you {status.lower()} '{role}' at {job.company} ({note})"
    except Exception:
        pass
    return ""
