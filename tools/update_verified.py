"""Update verification statuses in CSV/SQLite and regenerate report."""
import json
import sys
sys.path.insert(0, 'C:/Users/asus/jobhunt')
from applying.forms import ApplicationLog, report_data
from config import load_settings
from core.clock import ist_stamp
from core.employers import EmployerList
from core.marks import token
from core.models import Decision, RunResult
from core.report import is_main, write_report
from storage.csv_store import CsvStore
from storage.sqlite_store import SqliteStore

s = load_settings()
csv_store = CsvStore(s.csv_path)
db_store = SqliteStore(s.db_path)
jobs = csv_store.load()
STAMP = ist_stamp()

# Results from manual verification
# open -> verified open (India-eligible)
# closed -> stays closed
# uncertain -> stays uncertain (blocked 429)

# Map job_id prefix (or full job_id) -> new_verification
updates = {
    # Open jobs (verified open, India-eligible)
    '1d237f4a': 'open',  # BlackRock Global Revenue Associate - India (Gurugram)
    '7393d1e5': 'open',  # Huron - but USA location, already REFERRAL
    '5e646c80': 'open',  # My Sharp Trade Data Analyst Associate Fresher - India
    '1042dad0': 'open',  # Fund D Junior Data Analyst - India
    # Closed jobs (already closed in DB, keep as-is)
    # Uncertain (blocked 429, stay uncertain)
}

changed = 0
for job in jobs.values():
    jid = job.job_id
    new = updates.get(jid) or updates.get(jid[:8])
    if new:
        old = job.verification
        if old != new:
            job.verification = new
            job.verified_at = STAMP
            job.touch()
            changed += 1
            print(f'Updated {jid[:8]}: {old} -> {new}')

if changed == 0:
    print('No changes needed')
else:
    csv_store.save(jobs)
    print(f'Saved {changed} updated jobs to CSV')

    db_store.rebuild(jobs)
    print('Rebuilt SQLite store')

    source_rows = []
    for src in sorted({j.source for j in jobs.values() if j.source}):
        mine = [j for j in jobs.values() if j.source == src and not j.dup_of]
        relevant = sum(
            1 for j in mine
            if j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
            and j.verification not in ('closed', 'expired')
        )
        source_rows.append({
            'source': src,
            'collected': len(mine),
            'relevant': relevant,
            'open': sum(1 for j in mine if is_main(j)),
            'status': 'ok',
        })

    result = RunResult(
        collected=len(jobs),
        verified_open=sum(1 for j in jobs.values() if j.verification == 'open' and not j.dup_of),
        uncertain=sum(1 for j in jobs.values() if j.verification == 'uncertain' and not j.dup_of),
        closed=sum(1 for j in jobs.values() if j.verification == 'closed' and not j.dup_of),
    )
    employers = EmployerList.load_all(s.priority_employers_file, s.reference_companies_file)
    applied = report_data(jobs, ApplicationLog(s.data_dir / 'applications.jsonl'))
    md_path, html_path = write_report(
        jobs,
        result,
        source_rows,
        s.draft_dir,
        employers=employers,
        applied=applied,
        ticks_key=token(s.data_dir),
    )
    print(f'Report written: {md_path} + {html_path}')

print(f'Done. Total jobs: {len(jobs)}')
print(f'Changed: {changed}')
print(f'Open: {sum(1 for j in jobs.values() if j.verification == "open" and not j.dup_of)}')
print(f'Uncertain: {sum(1 for j in jobs.values() if j.verification == "uncertain" and not j.dup_of)}')
print(f'Closed: {sum(1 for j in jobs.values() if j.verification == "closed" and not j.dup_of)}')
