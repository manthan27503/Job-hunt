"""Persist the manual (browser) review of the jobs that failed verification in
today's run, then regenerate the daily report from the corrected records."""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, 'C:/Users/asus/jobhunt')
from config import load_settings
from core.clock import ist_date, ist_stamp, utc_iso
from core.engine import Engine
from core.marks import stamp as mark_stamp
from core.models import Decision
from core.report import is_main

s = load_settings()
engine = Engine(s)
jobs = engine.all_jobs()
STAMP = ist_stamp()
TODAY = ist_date()
LOADED_AT = mark_stamp()

# job_id prefix -> (verification, evidence, eligibility override or None, eligibility note)
REVIEW = {
    # --- employer's own Workday page confirmed live in the browser ---
    '1d237f4a': ('open', 'manual browser review: BlackRock Workday R267127 live with Apply button, '
                         'Gurugram India, posted 3 days ago, applications close 2026-12-30',
                 'ineligible', 'posting asks for 4-7 years of billing/revenue accounting experience'),
    '7393d1e5': ('open', 'manual browser review: Huron Workday JR-0017325 live with Apply button, '
                         'entry-level, Chicago USA (remote), $60,000-80,000, applications close 2026-12-31', None, ''),
    'a1c3a09b': ('open', 'manual browser review: Thales Workday R0344784 live with Apply button; '
                         '6-month internship in Velizy-Villacoublay, France (Bac+4/5)', None, ''),
    '25ce4e13': ('open', 'manual browser review: Fidelity Workday J64354 live with Apply button; '
                         'London Cannon Street, senior credit analyst (CFA / substantial experience)', None, ''),
    '64310c21': ('open', 'manual review via Workday CXS API: R-296252 live, Arlington Virginia USA, '
                         'posted 2026-12-02', None, ''),
    '0232775f': ('open', 'manual review via Workday CXS API: R-296258 live, Arlington Virginia USA, '
                         'posted 2026-12-02', None, ''),
    # --- aggregator listings confirmed live in the browser ---
    '5e646c80': ('open', 'manual browser review: foundit.in listing 70061560 live with Apply Now, '
                         '0-1 years, full-time remote India; employer site not separately confirmed', None, ''),
    '1042dad0': ('open', 'manual browser review: foundit.in listing 70048770 live with Apply Now, '
                         '0-1 years, India; employer site not separately confirmed', None, ''),
    '40aac511': ('open', 'manual browser review: foundit.in listing 70065522 live, '
                         'Medtronic Co-op/Apprentice (Non-Tech), 0-2 years, Mumbai', None, ''),
    # --- confirmed closed / taken down ---
    'b5416d85': ('closed', 'manual browser review: Workday R-293097 no longer exists '
                           '("The page you are looking for doesn\'t exist")', None, ''),
    '159f28e0': ('closed', 'manual browser review: Workday R-293097 no longer exists '
                           '("The page you are looking for doesn\'t exist")', None, ''),
    'dfae35b0': ('closed', 'manual browser review: State Street Workday R-800636 no longer exists', None, ''),
    '081dceea': ('closed', 'manual browser review: Citi Workday 261001787 no longer exists', None, ''),
    '5d23ee94': ('closed', 'manual browser review: Sanofi Workday R2871874 no longer exists', None, ''),
    '9e9d2947': ('closed', 'manual browser review: LSEG Workday R0123974 no longer exists', None, ''),
    '8c2e3e53': ('closed', 'manual browser review: CVS Health Workday R1095887 no longer exists', None, ''),
    'b8c9eb93': ('closed', 'manual browser review: foundit.in listing 70065600 marked "Position Closed"', None, ''),
    '6f99e7d9': ('closed', 'manual browser review: foundit.in listing 70050603 marked "Position Closed"', None, ''),
    '8bb1ffe2': ('closed', 'manual browser review: foundit.in listing 70053544 marked "Position Closed"', None, ''),
    'c94bbde6': ('closed', 'manual browser review: adzuna.in ad 5987032198 redirects to a generic job '
                           'search page (ad no longer available); same ABB vacancy is verified open '
                           'through the employer channel', None, ''),
}

by_prefix = {}
for j in jobs.values():
    by_prefix.setdefault(j.job_id[:8], []).append(j)

changed = []
for prefix, (verif, evidence, elig, note) in REVIEW.items():
    matches = by_prefix.get(prefix) or []
    if len(matches) != 1:
        print(f'!! {prefix}: {len(matches)} matches, skipped')
        continue
    j = matches[0]
    old = (j.verification, j.eligibility)
    j.verification = verif
    j.verify_evidence = evidence
    j.verified_at = STAMP
    j.manual_verification = verif
    j.manual_verified_at = STAMP
    if verif == 'closed' and not j.closed_at:
        j.closed_at = utc_iso()
    if elig:
        j.eligibility = elig
        j.eligibility_notes = note
    j.touch()
    changed.append((j, old))
    print(f'{prefix} {j.company[:20]:20} {j.role[:42]:42} {old[0] or "-":9}->{verif:9} elig={j.eligibility}')

print(f'\n{len(changed)} records updated')

# Keep the original run's errors/warnings so the report does not lose them.
report_html_path = s.draft_dir / 'REPORT-latest.html'
errors = []
if report_html_path.exists():
    old_html = report_html_path.read_text(encoding='utf-8')
    m = re.search(r'<h2>Errors and warnings</h2><ul>(.*?)</ul>', old_html, re.S)
    if m:
        import html as _html
        errors = [_html.unescape(x) for x in re.findall(r'<li>(.*?)</li>', m.group(1), re.S)]
print(f'carried over {len(errors)} run errors/warnings')

# Attention rows come from source_health.json (same data the run used).
health_path = s.data_dir / 'source_health.json'
health = json.loads(health_path.read_text(encoding='utf-8')) if health_path.exists() else {}
attention = []
for key, t in (health.get('targets') or {}).items():
    if not isinstance(t, dict):
        continue
    why = t.get('last_problem') or ''
    if not why:
        continue
    days = t.get('fail_days') or 0
    attention.append({
        'collector': t.get('collector') or key.split('|', 1)[0],
        'target': t.get('target') or key.split('|', 1)[-1],
        'why': f'failing {days} days in a row ({why})' if days else why,
        'last_ok': t.get('last_ok') or 'never',
        '_days': days,
    })
attention.sort(key=lambda r: -r['_days'])
for r in attention:
    r.pop('_days', None)
print(f'{len(attention)} attention rows')

# Source rows, built the same way as `jobhunt verify`.
source_rows = []
for src in sorted({j.source for j in jobs.values() if j.source}):
    mine = [j for j in jobs.values() if j.source == src and not j.dup_of]
    relevant = sum(1 for j in mine
                   if j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
                   and j.verification not in ('closed', 'expired'))
    source_rows.append({'source': src, 'collected': len(mine), 'relevant': relevant,
                        'open': sum(1 for j in mine if is_main(j)), 'status': 'verified'})

result = RunResult(
    collected=33952, new=132, duplicates=1454, cross_duplicates=1228, filtered_out=32366,
    verified_open=sum(1 for j in jobs.values() if j.verification == 'open' and not j.dup_of),
    uncertain=sum(1 for j in jobs.values() if j.verification == 'uncertain' and not j.dup_of),
    closed=sum(1 for j in jobs.values() if j.verification == 'closed' and not j.dup_of),
    expired=3, pdfs_generated=23, drafted=11, fallback_links=4334,
    errors=errors, seconds=1459.7,
)
notes = {'attention': attention, 'resumed': 901,
         'cache_hits': {'pages': 11, 'details': 10}, 'fallbacks': 4334,
         'net_waits': 0, 'skipped': [], 'list_age_days': 41}
notes['manual_review'] = (f'{len(changed)} jobs that failed automatic verification were reviewed by hand '
                          f'in the browser on {TODAY}: '
                          f'{sum(1 for j, _ in changed if j.verification == "open")} confirmed open, '
                          f'{sum(1 for j, _ in changed if j.verification == "closed")} confirmed closed.')

from core.employers import EmployerList
engine.employers = EmployerList.load_all(s.priority_employers_file, s.reference_companies_file)
engine._save_and_write_report(jobs, result, source_rows, loaded_at=LOADED_AT, notes=notes)

# Report the outcome
new_open = [j for j, old in changed if j.verification == 'open' and is_main(j)]
print('\nNow in the main recommendations:')
for j in new_open:
    print(f'  {j.job_id[:8]} {j.company} / {j.role} score={j.score} loc={j.location}')
print(f'\nreport: {result.report_html}')
