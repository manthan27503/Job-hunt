# jobhunt

A personal job agent for entry-level Business Analyst, Data Analyst, BI,
Strategy and Consulting roles in India.

Each time you run it (once a day, whenever you are online) it searches,
verifies each vacancy with the employer's own system, checks you are actually eligible, writes a tailored
resume PDF and a cover note for the good ones, and puts it all in one report.
Your only job is to open the links and apply.

It never sends or submits anything. There is no SMTP code in this repo.
`apply` fills application forms for you, but you click Submit yourself.

## Daily use

```powershell
.\jobhunt.bat run                 # fresh search now: run it once a day while online
.\jobhunt.bat track               # open today's report and save your status ticks
.\jobhunt.bat apply               # fill forms in Edge for the queue; you click Submit
.\jobhunt.bat mark 7bf6c06e --status APPLIED
```

A run checks the internet first and will not start without it. While it
runs it keeps the PC awake (the screen can still turn off). If the Wi-Fi drops,
it waits up to 10 minutes (`NET_WAIT_MINUTES`) for it to come back. If the
run is cut off anyway (sleep, closed window), just run it again within 12
hours: every company already fetched is reused and only the rest is fetched.
`run --fresh` ignores that and starts over. Repeat runs are also faster
because unchanged careers pages, job descriptions and robots.txt files are
not downloaded again.

JavaScript careers pages use at most two Chromium processes concurrently
(`CAREERS_PLAYWRIGHT_WORKERS`, set to `1` on machines with limited memory).
Images, fonts and media are skipped. Navigation waits for the document and
job cards instead of waiting for all network traffic to stop; browser fetch
failures still fall back to the static page reader.

Once a month: `.\jobhunt.bat refresh-companies` (one to two hours).

### Your status for each job

Every job in the HTML report (new, earlier and uncertain) has four choices:
**Not checked yet** (where every job starts), **Applied**, **Referral**
(waiting for a referral) and **Not interested**. A bar at the top counts each
and has buttons to show only one kind, for example only the jobs you have not
checked yet.

- Open the report with `.\jobhunt.bat track` and keep that window open while
  you tick. Each tick is saved to `data\jobs.csv` at once. The helper it runs
  answers only this computer (127.0.0.1, port 8731) and only the report page,
  which carries the key from `data\report_token.txt`.
- Opened another way (double-click), the page still remembers your ticks in
  that browser and sends them the next time you open it with `track`.
- Applied and Not interested leave the report from the next run (Applied
  goes to the Applied tab). Not checked yet comes back every run until the
  employer closes the job.
- Referral jobs move to their own section, **Waiting for referral** (right
  after New today), with the same full card and the Referral label still
  ticked. They stay there every run until you tick something else. A job the
  employer closed stays too, flagged, so you know to stop waiting.
- A run that is going on while you tick keeps your ticks: every tick is also
  written to `data\report_marks.jsonl` and re-applied before the run saves.

Statuses for `mark`: `APPLIED`, `REFERRAL`, `NOT_RELEVANT`, `REJECTED`,
`SENT` (you emailed someone), `ARCHIVED`, or `SCORED` to undo. Except for
`REFERRAL`, a marked job leaves the report.

The report is `drafts\REPORT-latest.html` (and `.md`). Sections:

1. **New today: verified open.** Employer confirmed it is open, you meet the
   requirements (or it is a realistic stretch), it is in India. Each entry has
   the apply link, score, eligibility, experience asked, pay as posted, what
   is missing, the recommended resume, the tailored PDF, any published HR
   contact and a cover note.
2. **Still open from earlier.** Shown before, not actioned yet. Same full
   entry as a new job, plus the day it was first shown.
3. **Uncertain.** Good matches the agent could not confirm (jobs read from
   plain careers pages, and GitHub-sheet rows that do not link to an employer
   system). Confirm on the employer site first.
4. Run statistics, sources, how the run went (resumed, cache, connection),
   company boards and pages needing attention, errors.

The HTML report has two tabs: **Jobs** (the sections above) and **Applied**
(see Assisted apply).

## Assisted apply (Greenhouse, Lever, Ashby)

`apply` works through the verified-open matches whose form is on one of
these three sites (`apply --list` shows the queue). For each job it:

1. builds the tailored one-page PDF if the job has none yet;
2. opens the form in its own Microsoft Edge window, separate from your normal
   browser, with none of your sign-ins, cookies or saved passwords;
3. uploads the resume and types answers taken only from `resume\facts.json`
   (name, email, phone, Pune, LinkedIn, GitHub, current employer and title,
   IIT (ISM) Dhanbad, degree, 2026, GPA) and from `data\apply_answers.json`;
4. pastes the job's cover note into a cover-letter box, if the form has one;
5. lists in the terminal every required question it could not answer;
6. waits. You check the form, answer what is left, complete any check the
   site shows, and click **Submit** yourself. The agent never clicks Submit,
   never presses Enter in a form, and never tries to get past a bot check.

When the site shows its own confirmation page, the job is marked `APPLIED`.
Press Enter in the terminal to skip a job, or type `q` and Enter to stop.

Not filled from your resume facts: yes/no questions about you (work permit,
sponsorship, non-compete, earlier applications), salary, notice period,
long written answers, and equal-opportunity questions (gender, disability
and so on). The agent fills these only with answers you wrote yourself in
`data\apply_answers.json` (created on first use, all answers empty; write
only what is true). Anything you agree to or sign is always left to you.

Forms that need an account or sign-in, or that refuse the browser, are
recorded as "Couldn't apply" with the reason. Apply to those by hand.
Workday and Oracle are not included, because they need an account. SmartRecruiters refused the
automated Edge window (HTTP 403) on every job tested, so its jobs are left out of
the queue and stay in the report for you to apply by hand (`apply <id>` still tries one).

The report has an **Applied** tab with four groups: Applied (date and how),
Needs you (the questions left), Couldn't apply (why), and Not finished.
`apply` refreshes the tab after every job. Every attempt is logged in
`data\applications.jsonl`. `mark <id> --status APPLIED` also appears there,
as "by hand".

Options: `apply <id>` for one job, `--limit N` (default 10), `--retry`
to include jobs that could not be applied to before, `--wait M` minutes per
form (default 20), `--no-build` to upload your own resume instead of building one.

## All commands

```text
doctor            config, resumes, company list, your links, problems to fix
probe [--detail]  test every source, board by board, writes nothing
run [--dry-run] [--fresh]   the pipeline
health            company boards and careers pages that keep failing or stay empty
refresh-companies [--full]  re-check the daily company list (monthly)
report [--html]   latest report (--html opens it the same way as track)
track             open the HTML report and save your status ticks while the window is open
list / show <id>  what is in the record
resume [<id>]     which resume to send, and why; with an id: the content chosen for that posting,
                  requirements shown, gaps, PDF checks (--build writes the PDF now)
library           the resume content library: counts per section, evidence gaps
                  (--show <section or id>, --rebuild, --generate <section> with the local model)
drafts            cover notes and .eml drafts waiting
apply [<id>]      fill Greenhouse/Lever/Ashby forms in Edge; you click Submit
                  (--list, --limit N, --retry, --wait M, --no-build)
mark <id>         record what you did
stats             source yield over the last 30 runs, your decisions
conflicts         contradictions between your six resumes
audit-resumes     check facts.json against the six PDFs
sheets-check      read every GitHub job sheet now, show what each produced
employers         the priority employer list (--top N, --tier 1, --awaiting, --today, --discovered,
                  --reference [--with-feed] for the companies from your sheets,
                  --portals for the daily company list with careers portals)
schedule install|status|remove
sources           collectors this build knows
```

## What happens in a run

```text
collect (parallel) -> drop abroad / off-target / blocked -> merge into history
  -> score -> eligibility gate -> cross-source dedupe -> verify with employer
  -> re-score with the full description -> contacts -> resume + PDF -> drafts -> report
```

**Sources** (public APIs and public files only):

- **GitHub job sheets**, job lists people publish on GitHub as CSV, Excel,
  JSON or Markdown tables, plus public Google Sheets (`GITHUB_SHEETS`). With
  `GITHUB_DISCOVER=true` it also finds recently updated repos. A row needs a
  role, a company and an apply link, and must not be closed, past its
  deadline or older than 45 days. Rows that link to Workday, Greenhouse,
  Lever or Ashby are verified with the employer like any ATS job.
- **Company careers pages** (`careers_pages`), the daily company list below.
- **Other job systems** (`other_systems`): Oracle Recruiting, SAP
  SuccessFactors, Phenom, iCIMS, Zoho Recruit, Keka, Workable, BambooHR,
  Breezy, Jobvite, Teamtailor and Freshteam boards, read through their public
  job lists (Oracle, SuccessFactors, Phenom and iCIMS by keyword, with India
  filtering). Eightfold and Darwinbox refuse automated readers and are not used.
- **Jooble** is on again since 2026-11-12 (it was off from 2026-10-23). Its
  listings cannot be confirmed open on the employer's site, so they appear as
  "not confirmed". Remove `jooble` from `ENABLED_COLLECTORS` to turn it off.
- **Workday**, 15 employer career sites (Accenture, Mastercard, PwC, Citi,
  Marsh McLennan, LSEG, S&P Global, Target, Deutsche Bank, Morgan Stanley,
  Gartner, Intel, Sprinklr, Salesforce). Configure as `Name=careers URL`.
- **Greenhouse, Lever, Ashby**, 21 product companies with India offices.
- Adzuna works too once you add a free key. Hacker News exists but is off:
  it returns US software jobs.

**Priority employers.** `data\employers\priority_employers.xlsx` (and `.csv`)
ranks 176 researched employers for entry-level BA, DA, analytics and
consulting roles in India, in three tiers. Tier 1 (100 employers) holds the
large employers (MBB and Big Four, global banks, big tech, top pharma, large
GCCs, India's biggest consumer tech) even when their entry-level pay is not
published, plus any employer scoring 60 or more. Undisclosed pay is shown as
"Not disclosed" and is never guessed. Each row has the evidence behind it: fresher
hiring signals, salary figures with their source and date, the verified
careers portal or job feed, India locations, eligibility, and what is still
unknown. The score (100 points: hiring evidence 25, pay evidence 25, role
relevance 20, access 10, graduate eligibility 10, development 10) is about
the employer only. It never changes a vacancy's match score, and a high rank
never means the employer is hiring now. Employers with confirmed hiring
evidence and a verified portal form the verified shortlist; the rest are
marked "awaiting verification".

In a run, every employer whose public job feed (Workday, Greenhouse, Lever,
Ashby, SmartRecruiters) was verified is searched every day, on top of the
boards in `.env`. The report shows an employer's rank next to its jobs.

**Daily company list (2,000 companies).** `data\employers\company_portals.xlsx`
(and `.csv`) is the list the agent goes through on every run: each company's
name and its official careers portal. It holds all priority employers plus
the companies from your sheets with the most BA/DA/BI-type postings. The
portal was found from the researched record, the official website on
Wikidata, or a common address whose page names the company, then the
site's Careers link. Each row says how the agent reads it:

- *job feed* (249 companies on 2026-10-23): the portal runs on a job system
  the agent reads directly: Workday, Greenhouse, Lever, Ashby, SmartRecruiters,
  or one of the other systems above (91 companies, such as KPMG, JPMorgan,
  Kotak, EY, Wipro, BCG, ABB, eClerx and Conduent). A board found on a careers
  page is used only when it lists India jobs and its address, page title or job
  texts name the company, so a parent company's or namesake's board is not
  read by mistake (Gallagher, TMF Group, Thoucentric were caught this way).
- *careers page* (636): the agent opens the careers page (and its "all
  openings" page) and keeps links that name an analyst-type role, opening a
  few of them to read the location and description. These jobs stay
  *uncertain* until you confirm them on the site.
- *not readable* (1,115): no website or careers page was found, the site
  shows a bot check (never bypassed), or robots.txt asks automated readers
  to stay away.

**Your own links.** `data\employers\my_careers_links.xlsx` lists every
not-readable company with an empty green column, "Your careers link". Paste
a careers link for any company you care about (or add new companies at the
bottom), save and close the file. The next run reads it, through the job
system when the link belongs to one, otherwise as a careers page. Your links
survive every rebuild of the list. LinkedIn and Naukri links are ignored.
`doctor` shows how many links were picked up.

**Keeping the list fresh.** `.\jobhunt.bat refresh-companies` re-checks each
company's website, careers page and job system, then rebuilds the list (the
old one is backed up first). Monthly is enough; the report reminds you after
30 days. `--full` also re-reads your job-market sheets and re-checks all
~7,800 companies in them for a feed (several hours). Between refreshes, every
run records how each board and page answered: `.\jobhunt.bat health` lists
the ones failing 3+ days in a row or empty for 14+ days, and the report shows
the worst. A board answering "not found" for 5 days in a row is skipped and
retried once a week. A few rows the automatic search got wrong are fixed by
hand in `CORRECTIONS` in `tools\build_company_portals.py`.

**Reference companies.** `data\employers\reference_companies.xlsx` (and
`.csv`) lists the companies from the two job-market spreadsheets you
supplied (the Indian Tech Job Market 2026 Naukri snapshot and the Entry
level job analysis): thousands of companies seen hiring in India, with how
many BA/DA/BI-type and entry-level postings each had, the roles, cities and
any posted pay. Anonymised employers ("Leading Client"), job titles typed
into the company column and recruitment agencies are left out or flagged.
Each company was checked for a public job feed; a feed counts only when the
feed itself names the company and lists at least one job in India. Those
companies are searched every day. The rest are used to recognise their jobs
when they arrive through other sources such as the GitHub sheets (the report says "on
your reference list"). `.\jobhunt.bat employers --reference` shows it. To
refresh with new spreadsheets:

```powershell
.\.venv\Scripts\python.exe tools\import_company_sheets.py "C:\path\one.xlsx" "C:\path\two.xlsx"
.\.venv\Scripts\python.exe tools\find_company_feeds.py
.\.venv\Scripts\python.exe tools\build_reference_list.py
```

The feed check only reads public job APIs and takes about an hour for
7,500 companies; it resumes where it stopped if interrupted. Employers that turn up in a
run but are not on the list go to `data\employers\discovered_employers.csv`,
so the list keeps growing. To correct or add an employer, edit
`tools\employer_research.py` and run
`.\.venv\Scripts\python.exe tools\build_priority_list.py`.

**LinkedIn and Naukri** you check yourself. Neither offers a job-search API,
and their terms forbid scraping. The agent never opens their pages: every
HTTP client it creates refuses those hosts, even through a redirect. When a
GitHub sheet lists a LinkedIn or Naukri job, the link is kept as a plain link
and the job stays *uncertain*. The agent does not read your mailbox.

**Verification.** A page loading is not proof. A job is *open* only when the
employer's system says so: Workday `canApply=true`, the Greenhouse, Lever or
SmartRecruiters job API answering, the posting being in today's complete board
listing, or (for the other job systems) the posting being in today's answer
from the employer's own system. It
is *closed* when that system says it is gone, *expired* when an aggregator
listing is older than 45 days, and *uncertain* otherwise. A failed check
never guesses; it is retried next run. Every verdict records its evidence and
an IST timestamp.

**Eligibility** is separate from the score, so lots of matching keywords can
never hide a hard requirement:

- *ineligible* (capped at WATCH): a minimum experience above `MAX_EXPERIENCE`
  (1, so "0-2" and "1-3 years" are in, "2+ years" is out), senior title ("Sr", "Senior", "Lead" and so on), an
  office outside India, a remote job limited to one country's residents or
  work-permit holders ("must be located in the US", "authorized to work in",
  "no visa sponsorship"), a language you have not listed, MBA or CA required (also "CA"
  in a finance title), a CGPA bar above 7.23. Course and certification adverts
  are dropped as not being jobs.
- *stretch* (capped at APPLY_LATER): mid-level title with no years stated, an
  MBA mentioned, unclear location, a remote job listed abroad ("Remote - US")
  with no residency limit in the text (check that they hire from India)
- *eligible*: everything else

**Listings with no job text.** Workday and similar lists give a title and a
line. A generic title there ("Process Analyst", "Graduate 2027") is kept with a
provisional relevance of 30 and checked with the employer whatever its score,
which reads the full text; it is then judged on the work it describes.
Verification takes jobs never checked first, then re-checks.

**How the experience asked is read** (`intelligence/eligibility.py`):

- the bar is the highest figure the posting *requires*; a figure marked
  preferred, nice to have, or under a "Preferred qualifications" heading only
  counts when nothing is required
- a figure in the title ("Data Analyst (3-5 YRS)") wins over the description
- when a posting gives one figure per degree ("Master's and 1+ year OR
  Bachelor's and 3+ years"), the bachelor's figure is used, because that is
  your degree
- "6+ years as a Business Analyst", "2.5+ years", "three (3) years", "Min.
  3yrs" and "Years of Expn - 8 to 14" are all read; company history ("a Top
  Workplace for the past 12 years") and programme length ("within 3 years")
  are not
- short listings from the other job systems (Oracle, SuccessFactors, Phenom,
  Zoho and the rest often list only the title) get their full job text
  fetched once, before verification, so the experience asked can be seen. The
  text is kept in jobs.csv, so each job is fetched only once.

**Pay** is shown on every report entry and in the Excel file as the posting
states it ("INR 8.5 LPA", "up to INR 3.6 LPA", "INR 25,000 a month"), read
from the job text or from a pay field the job system fills in (Lever, Ashby).
It is never estimated: most Indian postings publish no figure, and those show
"not stated". Set `MIN_SALARY` (a yearly amount in `SALARY_CURRENCY`, for
example `MIN_SALARY=400000`) to mark down jobs whose stated pay is below it;
jobs with no stated pay are never marked down.

**Duplicates.** The same vacancy from a careers page or GitHub sheet and from
the employer's job system becomes one record, and the employer copy wins
because it can be verified.

## Your resumes

### Format (approved 2026-10-23)

Every tailored resume uses your own Overleaf LaTeX template, in
`resume/latex/` (the v7 layout): Lato font, the same sizes, margins, spacing,
section order and icons, US Letter. It is compiled by Tectonic, a
self-contained LaTeX engine in `tools\tectonic\`. With v7's content the
generator reproduces your v7 PDF line for line (within 0.25 pt). The only
lines added to your template are marked `% jobhunt` and only take effect in
Tectonic, so the same files still compile on Overleaf.

### One page, always

The finished PDF is read back and must be exactly one page. If it is longer,
content is removed in this order and the PDF rebuilt (fonts, sizes, margins
and spacing are never changed to make it fit):

1. the JEE Advanced rank line (shown only when there is room)
2. a shorter summary that scores nearly as well (classic engine: a summary
   sentence that repeats another section)
3. the least relevant certification (2 kept)
4. the Soft Skills line
5. a shorter wording of the longest experience bullet (same work, same facts)
6. the second bullet of the last project
7. another certification (1 kept)
8. the second bullet of the first project
9. the least relevant experience bullet (3 kept)

A page that fits with room to spare is filled instead (since 2026-10-30), so
no inch of white space is left at the bottom. Only content that is already
evidence-checked is added, never a new claim:

- a third bullet for a project (one-line wordings, no fact stated twice)
- the project that was left off, with two or three bullets
- one "Additional Skills" line of skills from facts.json that the page does
  not show yet, the ones the posting names first

The mix that fills the most space is chosen, the PDF is rebuilt and checked
again, and anything that does not fit is taken back. The record of each PDF
lists what was added (`page_fill_steps`) and the space left (`space_below_pt`).
PDFs made before this (tag `latex-v7.1`) are rebuilt on the next run.

If it still does not fit, or any check fails, no file is written and the
job's notes say why. Other checks: no line runs into the margin, no missing
characters or unexpected fonts, selectable text containing every claim on
the page, nothing below the bottom margin, no heading stranded at the foot,
and the job id in the PDF metadata.

### Which resume, and what changes

For every job the full posting is read into requirements (title, seniority,
duties, required and preferred tools, years, education) and all six resumes
are scored out of 100: role alignment 25, experience 20, skills 25, projects
15, education 5, vocabulary coverage 10. Ties go to the resume closest to the
template. The chosen resume decides which of your own wordings are used
(for example v4's summary for Business Analyst roles, the Netflix Python
project from `resume-latest` for Python-heavy data roles).

`resume/facts.json` holds every claim, copied from your six PDFs. A tailored
resume can only select and reorder those claims:

- the summary uses your own summary sentences, plus a "Proficient in ..."
  sentence naming only tools from your resumes, the posting's tools first
- one wording per piece of work (the chosen resume's), most relevant first
- the two most relevant projects, with their GitHub links
- skills: the template's five lines; line 4 is your Product & Business,
  Visualization & Reporting or Business Analysis & Consulting line, whichever
  adds the most the posting asks for
- tools the posting wants that are not in your resumes are listed as gaps in
  the record and never added
- before writing, every line is checked against the bank; anything that does
  not trace back stops the write
- the A/B-testing scope conflict is resolved to v5/v6/v7 (see
  `DISPUTE_VERSION` in `resume/tailor.py`); both versions never appear together

`.\jobhunt.bat audit-resumes` confirms every claim and skill in `facts.json`
appears in at least one PDF. Your original PDFs are never modified.

The list above is the classic engine. Since 2026-10-24 tailored resumes are
written from the content library below; the classic engine remains as the
fallback (`RESUME_CONTENT_LIBRARY=false`, or if the library cannot load).

### The content library (new wording, same facts)

`data\resume_library\library.json` holds complete, ready-to-use candidates:
54 summaries, 52 skills sections, 36 experience bullets for five pieces of
Predis.ai work, and 31 project bullets. Every candidate stores its text,
section, the evidence it cites, the facts.json entries and source resumes
behind it, numbers and tools used, role families, generation method and model,
validation status and time.

How a candidate gets in:

1. evidence: `resume\content\evidence.json` splits facts.json into small facts
   ("A/B tests on 10 pages", "ranked the top and bottom 5 pizzas"); a test
   proves each one's numbers and tools are in facts.json
2. writing: `resume\content\authored\*.json` (your own wordings plus new
   ones), and lines the local model writes when it is running
3. checking (`resume\validate.py`): only the cited facts' numbers, tools and
   words may be used, sentence by sentence; a number must sit with its meaning
   ("25%" with "average ranking"); one sentence cannot join Predis.ai with a
   project; no inflated ownership ("built the system"), seniority, results,
   long dashes or vague words; correct length for one or two lines
4. duplicates: the same facts in other words count once (the spec's
   "Google Sheets report / reporting layer" pair is caught)
5. scoring: specificity, completeness, readability

For each job every approved candidate is scored out of 100 (responsibilities
30, skills you have 25, evidence strength 20, methods and deliverables 15,
clarity 10), then the page is optimised as a whole: one bullet per piece of
work, no fact stated twice, the projects that together cover the posting's
tools, and swaps toward the posting's own words where an equally strong
verified line exists. Skills you lack are listed as gaps and never written.

The library is built once and re-checked (not rewritten) whenever facts.json,
the evidence or the rules change. If a fact changes so that evidence no longer
matches (for example 25% becomes 20%), the library refuses to load and the
classic engine is used until the evidence file is updated.

`tools\compare_resume_engines.py` builds both engines' resumes for six sample
postings and measures them; results are in
`drafts\resume-demo\library-comparison\REPORT.md`.

### Output

- `drafts\tailored-resumes\Company_Role_Resume.pdf`, the resume
- `drafts\tailored-resumes\tex\Company_Role_Resume.tex`, the same resume as a
  single LaTeX file you can open in Overleaf and edit
- `drafts\tailored-resumes\records\Company_Role_Resume.json`, the record: job,
  chosen resume and why, all six scores, requirements, gaps, changes, what was
  left out, whether the JEE line was removed, page count, check results, time;
  with the library: every chosen candidate with its score, reasons and
  evidence, the requirements shown and not shown, posting keywords used, and
  any new lines written for the job
- `drafts\tailored-resumes\resume_log.jsonl`, one line per attempt, failures
  included
- resumes from the old renderer are regenerated and the old files moved to
  `drafts\tailored-resumes\old-format\`
- every job in the report gets a tailored PDF, verified-open and uncertain
  alike (`MAX_TAILORED_PER_RUN=0` means no cap; about 3 seconds each)
- every experience and project bullet prints on one line (measured: up to
  112 characters); PDFs made before this rule (tag `latex-v7`) are rebuilt

## Rules this code keeps

1. Contacts are attributable or absent. Only addresses the company published
   (in the posting, or on its own site via `COMPANY_DOMAINS`). No guessing, no
   Hunter.io or Clearbit.
2. Predis.ai is blocked as an employer at collection. Your Predis.ai
   experience still appears in resumes and drafts.
3. Drafts only. You send and apply yourself. `apply` fills forms, but only you
   click Submit (`tests\test_apply.py` checks the code has no submit action).
4. LinkedIn and Naukri pages are never fetched, and no mailbox is read.
5. `tests\test_constraints.py` checks these on every test run.

## Running it

There is no automatic schedule: the 3 PM task was removed on 2026-10-23
because a run needs the internet and an awake computer, which a fixed time
could not guarantee. Run `.\jobhunt.bat run` yourself once a day while you
are online. The run keeps the computer awake by itself and resumes if it is
cut off.

If you ever want the timed task back:

```powershell
.\jobhunt.bat schedule install    # daily 3 PM task (needs the PC awake and online then)
.\jobhunt.bat schedule remove     # take it away again
```

## Files

```text
data\jobs.csv                every job ever seen, with status and verification
data\jobs.db                 same, as SQLite
data\history\                daily snapshots
data\source_stats.json       per-source yield, for `stats`
data\source_health.json      per company board and page: last worked, days failing, for `health`
data\cache\http_cache.json   robots.txt, careers-page fingerprints, job descriptions (reused between runs)
data\run_checkpoint.jsonl    only while a run is unfinished: what it already fetched
data\resume_library\         library.json (every resume content candidate and its status),
                             generation_log.jsonl (builds and model-written lines)
data\employers\              priority employer list (.xlsx, .csv, top100, top200),
                             reference companies from your sheets (.xlsx, .csv),
                             company_portals.xlsx (the daily list), my_careers_links.xlsx (yours),
                             research sources, feed checks, discovered employers
tools\                       employer research records, the list builders, the
                             sheet importer and the feed finder
drafts\REPORT-latest.html    open this
drafts\tailored-resumes\     tailored PDFs
drafts\*.md, *.eml           cover notes and email drafts
logs\                        run logs, errors, scheduled-run logs
backups\                     copies taken before upgrades
```

## Install on Windows

```powershell
powershell -ExecutionPolicy Bypass -File setup.ps1
.\jobhunt.bat doctor
.\jobhunt.bat probe --detail
```

Edit `.env` in a text editor, not with PowerShell `-replace` and
`Set-Content`, which can corrupt the encoding. The agent tolerates a BOM, but
not a broken line.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests
```

## Limitations

- Jobs read from plain careers pages cannot be verified automatically, so they
  stay in the uncertain section unless the same vacancy appears on the
  employer's job system.
- Oracle, SuccessFactors, Phenom and iCIMS boards are searched by keyword, so
  a posting missing from one day's answer is not marked closed, only uncertain.
- GitHub sheets are community data. Rows linking to an employer system are
  verified; the rest stay uncertain. Without `GITHUB_TOKEN`, GitHub allows 60
  API calls an hour, enough for about two runs; file downloads do not count.
- The priority list was researched on 2026-10-23. Salary figures are
  self-reported (AmbitionBox, Glassdoor, levels.fyi, offer posts) or from
  third-party guides, never official offers. Some large employers run careers
  sites with no readable job list (Deloitte, McKinsey, TCS, Infosys and
  others); check those by hand or add a link in my_careers_links.xlsx.
  amazon.jobs has a public search the agent does not read yet.
- Workday and ATS boards only cover the companies you list. `stats` shows
  which ones produce matches; add boards over time.
- Rule-based scoring and drafts. Ollama is optional (`LLM_ENABLED=true`).
- Your CGPA is 7.23. Consulting firms often screen at 7.5; flagged only when
  the posting states a bar.
