"""Manually verify the jobs flagged in the run output, then persist results."""
import json
import re
import sys
import time
import urllib.request
import urllib.error

sys.path.insert(0, 'C:/Users/asus/jobhunt')
from collectors.base import is_no_fetch
from collectors.workday import detail_api
from config import load_settings
from storage.csv_store import CsvStore

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'

def get(url, timeout=30, json_mode=False):
    req = urllib.request.Request(url, headers={
        'User-Agent': UA,
        'Accept': 'application/json' if json_mode else 'text/html,application/xhtml+xml',
        'Accept-Language': 'en-US,en;q=0.9',
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            return r.status, data.decode('utf-8', 'ignore'), r.geturl()
    except urllib.error.HTTPError as e:
        body = ''
        try:
            body = e.read().decode('utf-8', 'ignore')[:300]
        except Exception:
            pass
        return e.code, body, url
    except Exception as e:
        return -1, f'{type(e).__name__}: {e}', url


def workday_api(url):
    """Convert a workday posting URL into its CXS JSON endpoint."""
    return detail_api(url)


def verify(url):
    """Return (status, evidence) where status is open/closed/uncertain."""
    if not url or is_no_fetch(url):
        return 'uncertain', 'skipped: blocked/no-fetch host (LinkedIn/Naukri)'
    wd = workday_api(url)
    if wd:
        code, body, _ = get(wd, json_mode=True)
        if code == 200:
            try:
                data = json.loads(body)
                info = data.get('jobPostingInfo') or {}
                if info:
                    if info.get('canApply') is False:
                        return 'closed', 'Workday CXS 200 with canApply=false'
                    title = info.get('title', '')
                    loc = info.get('location', '')
                    posted = info.get('startDate') or info.get('postedOn', '')
                    return 'open', f'Workday CXS live: title="{title}", location="{loc}", posted="{posted}"'
                return 'uncertain', 'Workday CXS 200 but no jobPostingInfo'
            except json.JSONDecodeError:
                return 'uncertain', f'Workday CXS non-JSON ({body[:100]})'
        if code in (404, 410):
            return 'closed', f'Workday CXS {code} (posting removed)'
        if code in (403, 429):
            return 'uncertain', f'Workday CXS blocked (HTTP {code})'
        return 'uncertain', f'Workday CXS HTTP {code}'
    code, body, final = get(url)
    if code == 200:
        low = body.lower()
        if re.search(r'(job is no longer|no longer available|posting has expired|position has been filled|position closed|job not found|page not found|this job has expired)', low):
            return 'closed', 'page 200 but says closed/expired'
        if '404.css' in body:
            return 'closed', 'page renders a 404 template'
        title = re.search(r'<title>([^<]+)</title>', body)
        t = title.group(1).strip() if title else ''
        return 'open', f'page 200 OK, title="{t[:90]}"'
    if code in (404, 410):
        return 'closed', f'HTTP {code}'
    return 'uncertain', f'HTTP {code}: {body[:120]}'


TARGETS = [
    ('My Sharp Trade', 'Data Analyst Associate Fresher'),
    ('Fund D', 'Junior Data Analyst'),
    ('BlackRock', 'Global Revenue'),
    ('Fidelity Internation', 'Credit Research Analyst'),
    ('Mastercard', 'Consultant, Client Advisory'),
    ('Mastercard', 'Advisors & Consulting Services, Business Experimentation'),
    ('ABB', 'Accounting & Reporting Analyst-Intercompany'),
    ('Medtoureasy Punjab', 'Data Analyst Trainee'),
    ('Medtoureasy Hyderaba', 'AI Data Analysis Trainee'),
    ('Husky Technologies', 'Facility Apprentice'),
    ('Non Tech Medtronic', 'Co Op Apprentice'),
    ('Mastercard', 'Associate Analyst, Insights & Enablement'),
    ('State Street', 'Data Analytics & Management - Team Leader.'),
    ('Mastercard', 'Associate Analyst, Customer Operational Excel'),
    ('Citi', 'Data Analyst with SQL'),
    ('Sanofi', 'Analytics Platforms Analyst'),
    ('Huron', 'Public Sector Consulting Analyst'),
    ('Thales', 'STAGE Data Analyst'),
    ('CVS Health', 'Financial Operations Analyst, POS Rebate'),
    ('LSEG', 'Business Graduate Associate'),
]

s = load_settings()
jobs = CsvStore(s.csv_path).load()
results = []
for company, role in TARGETS:
    for j in jobs.values():
        if company.lower() in j.company.lower() and role.lower() in j.role.lower():
            if j.verification not in ('uncertain', ''):
                continue
            if j.dup_of:
                continue
            status, evidence = verify(j.job_url)
            print(f'{j.job_id[:8]} | {j.company[:22]} | {j.role[:42]}')
            print(f'   {j.verification} -> {status}: {evidence}')
            print(f'   score={j.score} dec={j.decision} elig={j.eligibility} status={j.status}')
            results.append({'job_id': j.job_id, 'company': j.company, 'role': j.role,
                            'url': j.job_url, 'old': j.verification, 'new': status,
                            'evidence': evidence, 'score': j.score, 'decision': j.decision,
                            'eligibility': j.eligibility})
            time.sleep(0.5)

with open('C:/Users/asus/jobhunt/data/manual_verify_results.json', 'w', encoding='utf-8') as f:
    json.dump(results, f, indent=2, ensure_ascii=False)
print(f'\n{len(results)} checked -> data/manual_verify_results.json')
print('OPEN:', sum(1 for r in results if r['new'] == 'open'),
      'CLOSED:', sum(1 for r in results if r['new'] == 'closed'),
      'UNCERTAIN:', sum(1 for r in results if r['new'] == 'uncertain'))
