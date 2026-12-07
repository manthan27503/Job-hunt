# LinkedIn Recommended Openings → jobhunt report

This folder turns the jobs LinkedIn shows you under **Recommended** into
verified cards at the top of the jobhunt HTML report. It is deliberately split
in two:

- **`extension/`** reads only what is visible on your logged-in LinkedIn page.
- **`updater/`** decides what is legitimate, deduplicates against `jobs.csv`,
  backs up the report, and injects the cards.

The extension never sees your API keys and never writes to the report itself.

---

## 3-step setup

### 1. Start the local receiver

Double-click **`start_sync_server.bat`** in the jobhunt folder (or run
`python tools/sync_server.py`). It listens on `http://127.0.0.1:8765` only.

Check it in a browser: <http://127.0.0.1:8765/health> should say `"online"`.

### 2. Load the extension

1. Open `chrome://extensions`.
2. Turn on **Developer mode** (top right).
3. Click **Load unpacked** and choose `C:\Users\asus\jobhunt\extension`.
4. Pin **Jobhunt - LinkedIn Recommended Openings** to the toolbar.

### 3. Scan and review

1. Open <https://www.linkedin.com/jobs/collections/recommended/> while logged in.
2. Click the extension, then **Scan this tab**. Leave the tab in front; a
   25-card scan usually takes 1–3 minutes because the delays are human-like.
3. The popup shows **Scanned / Easy Apply / Added / Duplicates / Filtered /
   Kept**. Kept jobs appear at the top of the **Jobs** tab in
   `drafts/REPORT-latest.html` with three badges:
   **LinkedIn Opening**, **Easy Apply** or **External Apply**, and the trust
   label (`Verified MNC`, `Established Product Co.`, `Verified Indian Unicorn`,
   `Verified Employer`, `Verified EdTech`, …).

The receiver also serves the live report at
<http://127.0.0.1:8765/report>, which is the easiest way to open it from the
popup.

---

## What gets rejected

`updater/blacklist.json` is applied by `updater/sync_jobs.py`, not by the
extension. Edit it and rescan; no extension reload is needed.

- **Company blacklist** — training institutes, placement mills and unpaid
  internship sellers (QSpiders, Besant, Tap Academy, Masai, Coding Ninjas,
  InternPe, Oasis Infobyte, …). Matched by name or alias.
- **Company-name red flags** — `training`, `institute`, `academy`,
  `placement`, `bootcamp`, `upskilling`, `100% placement`, …
- **Description red flags** — `training cum placement`, `pay after placement`,
  `registration fee`, `security deposit`, `stipend based training`,
  `certification program`, `internship with training fee`,
  `100% placement guarantee`, `income sharing agreement`, `unpaid training`,
  `service bond`, `commission only`, …
- **Industry rule** — an E-Learning / Education Management employer hiring a
  software, data, analyst, PM, sales, marketing, HR or operations role is
  rejected unless it is in the tier-1 EdTech exception list.
- **Unknown small employers** — no whitelist hit, no LinkedIn verification
  badge, and fewer than 200 employees is rejected by default.
- **EdTech exceptions** — Coursera, Udemy, upGrad, Unacademy, PhysicsWallah,
  Scaler, Great Learning, Simplilearn, Edureka, Vedantu, Eruditus, Emeritus,
  Classplus and Teachmint are allowed to hire product/engineering roles.

Soft red flags lower the trust score instead of rejecting outright. The score
and the reasons are printed on every card.

## Adding an employer you trust

Open `updater/trusted_companies.json` and add an entry:

```json
{
  "name": "Acme Analytics",
  "aliases": ["Acme Analytics India", "Acme"],
  "tier": "product",
  "label": "Established Product Co.",
  "domain": "acme.com"
}
```

Use `"label": "Verified MNC"` for a large multinational, or
`"label": "Verified Indian Unicorn"` for a funded Indian product company. The
label is what appears on the card. Aliases are matched as whole words, so
`Acme` will not match `AcmeCorp`.

To blacklist a company, add it to `company_blacklist` in
`updater/blacklist.json` with a `reason`.

## Free AI second opinion

The deterministic filter handles the clear cases. For an employer that lands in
the **review** band, `updater/llm_verify.py` asks the first configured provider
in this chain:

```
Groq → Cerebras → Gemini → OpenRouter → Mistral → GitHub Models
     → Together AI → Hugging Face → local Ollama
```

Gemini is deliberately not first: it rate-limits most often here. Every
provider is optional. Add keys to `.env` (not `.env.example`):

| Provider | Free key | Variable |
|---|---|---|
| Groq | <https://console.groq.com/keys> | `GROQ_API_KEY` |
| Cerebras | <https://cloud.cerebras.ai/> | `CEREBRAS_API_KEY` |
| Gemini | <https://aistudio.google.com/apikey> | `GEMINI_API_KEY` or `GOOGLE_API_KEY` |
| OpenRouter | <https://openrouter.ai/keys> | `OPENROUTER_API_KEY` |
| Mistral | <https://console.mistral.ai/api-keys/> | `MISTRAL_API_KEY` |
| GitHub Models | <https://github.com/settings/tokens> | `GITHUB_MODELS_TOKEN` or `GITHUB_TOKEN` |
| Together AI | <https://api.together.xyz/settings/api-keys> | `TOGETHER_API_KEY` |
| Hugging Face | <https://huggingface.co/settings/tokens> | `HF_TOKEN` |
| Ollama | no key, `ollama serve` | `OLLAMA_HOST`, `OLLAMA_MODEL` |

Change the order with `LINKEDIN_LLM_ORDER` and the per-call timeout with
`LINKEDIN_LLM_TIMEOUT`. The popup's **Free AI fallback chain** panel shows
which providers the receiver can see (it never shows the key itself). If no
provider is configured, the deterministic verdict stands.

The AI is only a tie-breaker. A hard blacklist hit or a hard description red
flag is always rejected, even if a model disagrees.

## Where the cards live

- `data/linkedin_recommended.json` — the durable store of every kept opening.
- `data/jobs.csv` — each kept opening is also written as a normal jobhunt row,
  so the report's status radios (`Applied`, `Referral`, `Not interested`) work.
- `drafts/REPORT-latest.html` and `drafts/REPORT-<today>.html` — the injected
  section, wrapped in `<!--linkedin-opening:start-->` / `:end` markers.
- `backups/linkedin-opening/` — a `.bak` copy of every report before it is
  changed. The newest 40 are kept.

`core/report.py` re-injects the saved section after `write_report()` and
`refresh_applied()`, so a normal jobhunt run does not erase the LinkedIn cards.
The section is placed above **New today: verified open** in the Jobs tab. It
keeps the tick you already made on a card when the report is regenerated.

## Manual use without Chrome

The extension can export a JSON file, or you can build one yourself:

```json
{
  "fetched_at": "2026-11-28T05:00:00+00:00",
  "jobs": [
    {
      "jobId": "1234567890",
      "title": "Data Analyst",
      "company": "Google",
      "location": "Bengaluru, Karnataka, India",
      "work_mode": "Hybrid",
      "easy_apply": true,
      "company_verified": true,
      "employee_count": "10,001+ employees",
      "industry": "Software Development",
      "description": "SQL, Python, Power BI. 0-2 years."
    }
  ]
}
```

Then:

```powershell
python updater/sync_jobs.py --input linkedin_jobs.json
```

Use `--no-csv` to update only the report and the JSON store. Add `--dry-run`
to run the filter and dedupe without saving or injecting anything.

### Standalone receiver

If you do not want to run the main sync server, start the small receiver on
port 8766:

```powershell
python updater/sync_jobs.py --serve
```

Then change **Settings → Local receiver** in the popup to
`http://127.0.0.1:8766`. It exposes the same `/api/linkedin/*` routes plus
`/report`.

## Settings

The popup's **Settings** panel controls:

- **Max jobs per scan** — default 25. Keep it modest; LinkedIn starts throttling
  long sessions.
- **Min/Max delay** — default 1.2–2.8 seconds between cards. Do not set these
  near zero.
- **Sync automatically after scan** — on by default. Turn it off to review the
  payload before sending it.
- **Dry run** — sends the batch through the full filter and dedupe, but saves
  nothing and injects nothing. Use it to test config changes.

Server-side defaults live in `updater/settings.json`:
`allow_review`, `min_employee_count`, `reject_edtech_roles`,
`llm_verify_ambiguous`, `keep_days`, and the section title.

## Using LinkedIn openings in the daily run

The Chrome extension is the harvester. If you also want the kept openings to flow
through the normal `jobhunt run` pipeline (scoring, dedupe, resumes, drafts),
enable the collector in `.env`:

```
ENABLED_COLLECTORS=...,linkedin
```

It reads `data/linkedin_recommended.json` (written by the receiver) and never
opens LinkedIn itself, so it respects the project's no-fetch rule. With no store
yet it reports "not configured" and is skipped.

**Receiver offline.** Start `start_sync_server.bat`. Check
<http://127.0.0.1:8765/health>. The popup's endpoint must match the port.

**"Open a LinkedIn Jobs tab first."** The scan only runs on
`https://www.linkedin.com/jobs/*`. Use **Open Recommended** in the popup.

**"No job cards found."** LinkedIn sometimes renders the list after a manual
scroll. Scroll once, wait for cards, then scan again. If the page is the
single-job view (`/jobs/view/...`), open the Recommended collection instead.

**Cards are found but descriptions are empty.** LinkedIn did not update the
right pane fast enough. The job is still kept if the card text and trust
signals are enough; the description is simply omitted. Increase the max delay
in Settings and rescan.

**A real company was filtered.** Add it to
`updater/trusted_companies.json` and rescan. For an EdTech company, add it to
both `companies` and `edtech_exceptions`.

**A fake company got through.** Add it to `company_blacklist` in
`updater/blacklist.json`, or add a new description pattern. Then run a dry run
to confirm before saving.

**The report lost the LinkedIn cards.** Run
`python -c "from updater.sync_jobs import inject_saved_into_reports; print(inject_saved_into_reports())"`.
The store in `data/linkedin_recommended.json` is the source of truth.

**LinkedIn shows a challenge or rate limit.** Stop. Do not increase speed or
scan repeatedly. Wait, complete the challenge manually, and use a smaller
`maxJobs`.

## Privacy and safety

- Everything stays on this computer. The receiver binds `127.0.0.1` only.
- The extension reads the page you already have open. It does not log in,
  store your password, or call LinkedIn's private API.
- The extension does not click **Apply**. It only opens the job detail pane to
  read it. You still apply yourself.
- Report edits are backed up first, and the injector is idempotent: scanning
  the same job twice produces a duplicate count, not a second card.
- Scraping LinkedIn can conflict with its terms. Use human-like delays, keep
  batches small, and treat this as a personal assistant for jobs you can
  already see, not a bulk crawler.
