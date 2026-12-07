"""Offline tests for the grounded candidate brain."""

import csv
import json
from datetime import datetime

from core.models import Job
from intelligence.brain import Brain, CandidateBrain, clear_brain, get_brain

HEADER = ["job_id", "company", "role", "status", "notes", "updated_at"]


def _jobs_csv(settings, rows):
    with settings.csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADER)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key, "") for key in HEADER})


def test_memory_reads_applied_referral_and_not_relevant(settings):
    now = datetime.now().isoformat(timespec="seconds")
    _jobs_csv(settings, [
        {"job_id": "a1", "company": "Acme Corp", "role": "Data Analyst",
         "status": "APPLIED", "updated_at": now},
        {"job_id": "r1", "company": "Beta Ltd", "role": "Business Analyst",
         "status": "REFERRAL", "updated_at": now},
        {"job_id": "n1", "company": "Gamma Inc", "role": "Reporting Analyst",
         "status": "NOT_RELEVANT", "notes": "not relevant: night shift", "updated_at": now},
        {"job_id": "s1", "company": "Delta", "role": "Sales Analyst",
         "status": "SKIP", "updated_at": now},
    ])
    # The marks log is newer than the CSV and wins for the same id.
    (settings.data_dir / "report_marks.jsonl").write_text(
        json.dumps({"at": now, "job_id": "a1", "status": "REFERRAL", "how": "cli"}) + "\n",
        encoding="utf-8",
    )

    brain = CandidateBrain(settings)
    memory = brain.get_memory()

    assert memory.applied_titles == []
    assert "Data Analyst" in memory.referral_titles
    assert "Acme Corp" in memory.referral_companies
    assert "Reporting Analyst" in memory.not_relevant_titles
    assert "night shift" in " ".join(memory.not_relevant_reasons)
    assert "Sales Analyst" not in " ".join(memory.applied_titles + memory.not_relevant_titles)

    context = brain.context()
    assert "APPLIED" not in context or "REFERRAL" in context
    assert "REFERRAL" in context
    assert "Do not invent experience" in context
    assert "Predis" in memory.facts_block  # verified facts, never invented


def test_memory_is_read_once_per_run(settings):
    _jobs_csv(settings, [
        {"job_id": "a1", "company": "Acme", "role": "Data Analyst", "status": "APPLIED"},
    ])
    brain = CandidateBrain(settings)
    first = brain.get_memory()
    _jobs_csv(settings, [])
    second = brain.get_memory()
    assert first is second
    assert "Data Analyst" in second.applied_titles


def test_hint_for_past_company_and_similar_title(settings):
    _jobs_csv(settings, [
        {"job_id": "a1", "company": "Acme Corp", "role": "Data Analyst", "status": "APPLIED"},
        {"job_id": "n1", "company": "Gamma Inc", "role": "Business Intelligence Analyst",
         "status": "NOT_RELEVANT", "notes": "not relevant: too much sales"},
    ])
    brain = CandidateBrain(settings)
    same_company = brain.hint_for(Job(company="Acme Corp", role="Operations Analyst"))
    assert "already applied" in same_company

    similar = brain.hint_for(Job(company="New Co", role="Business Intelligence Analyst"))
    assert "NOT_RELEVANT" in similar

    unrelated = brain.hint_for(Job(company="Fresh Co", role="Financial Analyst II"))
    assert unrelated == ""


def test_brain_aliases_and_instance_cache(settings):
    assert Brain is CandidateBrain
    clear_brain()
    a = get_brain(settings)
    b = get_brain(settings)
    assert a is b
    clear_brain()
    assert get_brain(settings) is not a
