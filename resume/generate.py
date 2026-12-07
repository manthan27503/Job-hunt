"""Write new library candidates with the LLM (NVIDIA NIM primary, Ollama fallback), safely.

Used two ways:
  * generate_batch(): add more candidates for one category (CLI: `jobhunt library --generate`)
  * fill_gaps(): during tailoring, when a requirement of the posting is backed by
    your evidence but no chosen line shows it

The model only ever sees the evidence atoms (your facts) and returns JSON. Every
line it writes goes through the same validator as the authored library; a line
is stored only if it passes, and used only after that. If the model is not
running, nothing happens and the record says so. A model can never add a fact:
the validator rejects any number, tool or word the cited evidence does not have.
"""

from __future__ import annotations

import json
import time
from typing import Any

from resume.library import ATOM_COMPETENCIES, Candidate, Library, log_event

WRITABLE_OWNERS = {"predis", "pizza", "spotify", "netflix"}

SYSTEM = (
    "You write resume lines for an entry-level analyst. You may ONLY use the facts given. "
    "Never add numbers, tools, results, stakeholders, team sizes, durations or ownership that the facts do not state. "
    "The SEO recommendation system already existed; it was enhanced, not built. "
    "No long dashes, no first person, no vague words (helped, worked on, various, multiple). "
    "Each bullet is one sentence, 12-30 words, starts with a past-tense action verb, ends with a full stop. "
    "Return JSON only: {\"candidates\": [{\"text\": \"...\", \"evidence\": [\"atom_id\", ...]}]}"
)


def _atoms_for(requirement: str, lib: Library) -> list[str]:
    out = [a for a, comps in ATOM_COMPETENCIES.items() if requirement in comps]
    out += [a.id for a in lib.atoms.values() if requirement in a.tools and a.id not in out and not a.neutral]
    return out


def _prompt(atom_ids: list[str], lib: Library, section: str, requirement: str, n: int) -> str:
    facts = [{"id": a, "fact": lib.atoms[a].statement, "source_text": lib.atoms[a].fact_text[:300]}
             for a in atom_ids if a in lib.atoms]
    where = "Predis.ai job (Growth Marketing Associate)" if section == "experience" else "a personal project"
    return (
        f"Facts (cite their ids in 'evidence'):\n{json.dumps(facts, indent=1)}\n\n"
        f"Write {n} different resume bullets for {where} that show '{requirement}', each using only these facts. "
        "Vary the emphasis (method, result, purpose), not just synonyms."
    )


def _ask(llm, prompt: str, job_id: str = "", prompt_version: str = "v1") -> list[dict]:
    raw = llm.generate_json(
        prompt, system=SYSTEM, task="deep", job_id=job_id, prompt_version=prompt_version
    )
    if not isinstance(raw, dict):
        return []
    items = raw.get("candidates") or []
    return [i for i in items if isinstance(i, dict) and isinstance(i.get("text"), str)]


def _candidate(item: dict, section: str, family: str, project: str, model: str, job_id: str, n: int) -> Candidate:
    cat = f"experience:{family}" if section == "experience" else f"project:{project}"
    stamp = time.strftime("%Y%m%d%H%M%S")
    return Candidate(
        id=f"GEN-{stamp}-{n:03d}", section=section, category=cat, family=family,
        text=" ".join(item["text"].split()), evidence=[str(e) for e in item.get("evidence", [])],
        generation_method="ollama", model=model, origin_job=job_id, angle="generated",
    )


def fill_gaps(job, comp, lib: Library, llm, bank, per_requirement: int = 3) -> list[dict[str, Any]]:
    """Try to write a validated line for each uncovered requirement. Returns what happened."""
    results: list[dict[str, Any]] = []
    model = getattr(llm, "model", "local")
    if not getattr(llm, "available", lambda: False)():
        return [{"requirement": r, "status": "skipped", "reason": "model not available"} for r in comp.uncovered]
    for req in comp.uncovered[:3]:
        atoms = _atoms_for(req, lib)
        if not atoms:
            results.append({"requirement": req, "status": "skipped", "reason": "no evidence for it"})
            continue
        atoms = [a for a in atoms if lib.atoms[a].owner in WRITABLE_OWNERS]
        if not atoms:
            results.append({"requirement": req, "status": "skipped",
                            "reason": "your evidence for it is not from a job or project"})
            continue
        owner = lib.atoms[atoms[0]].owner
        section = "experience" if owner == "predis" else "project"
        project = {"pizza": "Pizza Sales Analysis", "spotify": "Spotify Data Analytics",
                   "netflix": "Netflix Content Analytics"}.get(owner, "")
        family = lib.atoms[atoms[0]].family
        same_owner = [a for a in atoms if lib.atoms[a].owner == owner]
        try:
            items = _ask(
                llm,
                _prompt(same_owner, lib, section, req, per_requirement),
                job_id=job.job_id,
                prompt_version="gapfill.v2",
            )
        except Exception as exc:  # noqa: BLE001
            results.append({"requirement": req, "status": "failed", "reason": f"model error: {type(exc).__name__}"})
            continue
        if not items:
            results.append({"requirement": req, "status": "failed", "reason": "model returned nothing usable"})
            continue
        for item in items:
            c = lib.add(_candidate(item, section, family, project, model, job.job_id, len(lib.candidates)), bank)
            results.append({"requirement": req, "id": c.id, "text": c.text, "status": c.status,
                            "errors": c.errors[:4]})
    if any(r.get("id") for r in results):
        lib.save()
    log_event(lib, {"event": "fill_gaps", "job": job.job_id, "model": model, "results": results})
    return results


def generate_batch(lib: Library, bank, llm, category: str, n: int = 5) -> list[Candidate]:
    """Ask the model for n more candidates in one experience/project category."""
    if not getattr(llm, "available", lambda: False)():
        raise RuntimeError("no LLM available (configure NVIDIA_API_KEY or start Ollama with LLM_ENABLED=true)")
    section, _, rest = category.partition(":")
    if section == "experience":
        atoms = [a.id for a in lib.atoms.values() if a.owner == "predis" and a.family in (rest, "context")]
        project, family = "", rest
    elif section == "project":
        owner = {"Pizza Sales Analysis": "pizza", "Spotify Data Analytics": "spotify",
                 "Netflix Content Analytics": "netflix"}.get(rest, "")
        atoms = [a.id for a in lib.atoms.values() if a.owner == owner]
        project, family = rest, "generated"
    else:
        raise ValueError("category must be experience:<family> or project:<name>")
    items = _ask(llm, _prompt(atoms, lib, section, category, n), prompt_version="batch.v2")
    model = getattr(llm, "model", "local")
    added = [lib.add(_candidate(it, section, family, project, model, "", len(lib.candidates)), bank) for it in items]
    lib.save()
    log_event(lib, {"event": "generate_batch", "category": category, "model": model,
                    "asked": n, "returned": len(items),
                    "approved": sum(1 for c in added if c.approved),
                    "rejected": [{"text": c.text, "errors": c.errors[:3]} for c in added if not c.approved]})
    return added
