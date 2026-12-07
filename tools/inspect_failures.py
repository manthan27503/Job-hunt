import sys
sys.path.insert(0, 'C:/Users/asus/jobhunt')
from config import load_settings
from storage.csv_store import CsvStore

s = load_settings()
jobs = CsvStore(s.csv_path).load()
print('total jobs', len(jobs))

# Verification failed jobs from the output
targets = [
    ('My Sharp Trade', 'Data Analyst Associate Fresher'),
    ('Fund D', 'Junior Data Analyst'),
    ('BlackRock', 'Global Revenue'),
    ('Fidelity International', 'Credit Research Analyst'),
    ('Mastercard', 'Consultant, Client Advisory'),
    ('Mastercard', 'Business Experimentation'),
    ('ABB', 'Accounting & Reporting Analyst-Intercompany'),
    ('Medtoureasy Punjab', 'Data Analyst Trainee'),
    ('Medtoureasy Hyderabad', 'AI Data Analysis Trainee'),
    ('Husky Technologies', 'Facility Apprentice'),
    ('Non Tech Medtronic', 'Co Op Apprentice'),
    ('Mastercard', 'Associate Analyst, Insights & Enablement'),
    ('State Street', 'Data Analytics & Management'),
    ('Mastercard', 'Associate Analyst, Customer Operational Excellence'),
    ('Citi', 'Data Analyst with SQL'),
    ('Sanofi', 'Analytics Platforms Analyst'),
    ('Huron', 'Public Sector Consulting Analyst'),
    ('Thales', 'STAGE Data Analyst'),
    ('CVS Health', 'Financial Operations Analyst'),
    ('LSEG', 'Business Graduate Associate'),
]

print()
print('=== VERIFICATION-FAILED JOBS ===')
for company, role in targets:
    matches = [j for j in jobs.values() if company.lower() in j.company.lower() and role.lower() in j.role.lower()]
    for j in matches:
        print(f'{j.job_id[:8]} | {j.company[:20]} | {j.role[:45]} | verif={j.verification} | score={j.score} | dec={j.decision} | elig={j.eligibility} | acted={j.acted} | status={j.status}')
        print(f'  URL: {j.job_url}')
        print(f'  evidence: {j.verify_evidence[:120]}')
        print(f'  dup_of: {j.dup_of} | manual: {j.manual_verification}')

print()
print('=== BESTEGG JOBS IN DB ===')
for j in jobs.values():
    if 'bestegg' in j.company.lower() or 'best egg' in j.company.lower() or 'bestegg' in j.job_url.lower():
        print(f'{j.job_id[:8]} | {j.company} | {j.role[:45]} | verif={j.verification} | score={j.score} | dec={j.decision} | elig={j.eligibility} | acted={j.acted}')
        print(f'  URL: {j.job_url}')

print()
print('=== FIELDASSIST JOBS IN DB ===')
for j in jobs.values():
    if 'fieldassist' in j.company.lower() or 'flick2know' in j.job_url.lower():
        print(f'{j.job_id[:8]} | {j.company} | {j.role[:45]} | verif={j.verification} | score={j.score} | dec={j.decision} | elig={j.eligibility} | acted={j.acted}')
        print(f'  URL: {j.job_url}')
