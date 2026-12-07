# Jobhunt NVIDIA NIM Upgrade - Implementation Plan

## Part 1: Fix Immediate Collection Bugs

### 1.1 Fix careers.py _remember() Playwright caching crash (lines 352, 494)
- Problem: When Playwright succeeds, `_remember(cache, url, None, fp, relevant, "", [])` passes `page=None`
- Inside `_remember()` at line 494: `page.headers.get("etag", "")` raises AttributeError
- Fix: Handle `page is None` safely in `_remember()`, store empty etag/modified
- Also remove duplicate `_robots` definition (lines 78 and 88)
- Add proper logging with `logging.getLogger("jobhunt")`

### 1.2 Fix workday.py partial-429 resilience
- Problem: First 5 boards (Accenture, Mastercard, PwC x2, Citi) return HTTP 429 with cf-mitigated
- Current code: `edge_cooldown` triggers after 5 consecutive 429s and skips ALL remaining ~134 boards
- Fix:
  - Sort boards by recent health from `data/source_health.json` first
  - Scope cooldowns per-host/cluster rather than globally
  - Increase threshold before triggering cooldown
  - Keep `source_failures["workday"]` accurate
  - Don't trip 12h source breaker for edge challenges on some tenants

### 1.3 Add unit tests
- Test `careers.py` `_remember(page=None)` fix
- Test `workday.py` partial-429 resilience

## Part 2: NVIDIA NIM LLM Brain (intelligence/llm.py & updater/llm_verify.py)

### 2.1 Configure NVIDIA NIM in config.py / .env.example / intelligence/llm.py
- Endpoint: `https://integrate.api.nvidia.com/v1/chat/completions`
- Read `NVIDIA_API_KEY` from .env, sanitize whitespace/quotes/Bearer prefix
- Register with `collectors.base.register_secret()` for log redaction

### 2.2 Tiered NVIDIA models by task type (from background.js)
- Fast/JSON tasks (scoring, HTML extraction):
  - Primary: `nvidia/nemotron-3.5-lightning-30b-a3b`
  - Fallbacks: `nvidia/nemotron-3.5-bolt-e4b` → `nvidia/nemotron-3.5-super-vl-120b-a12b`
- Deep reasoning/prose/diagnostics (review, cover letters, resume bullets):
  - Primary: `nvidia/nemotron-3-ultra-550b-a55b` (configurable via `NVIDIA_DEEP_MODEL`)
  - Fallbacks: `nvidia/nemotron-3.5-super-vl-120b-a12b` → `nvidia/nemotron-3.5-lightning-30b-a3b`
- Env overrides: `NVIDIA_FAST_MODEL`, `NVIDIA_DEEP_MODEL`
- Retired model mapping from background.js `RETIRED_MODEL_MAP`

### 2.3 Critical NVIDIA NIM request/response handling (from background.js)
- JSON mode: send `chat_template_kwargs: {enable_thinking: false}` for Nemotron 3.5/Ultra
- Auto-retry once without `chat_template_kwargs` on HTTP 400/422
- Sufficient max_tokens: 4096 (JSON), 8192 (prose/review) - NOT 700
- Temperature: 0.1 (JSON), 0.35 (prose)
- Strip `</think>...` blocks and handle `reasoning_content` fallback before JSON extraction
- On 429/503/5xx/404: failover to next model in tier, then to Ollama/other providers
- On 401/403: stop retrying, surface clear actionable error (never leak key)

### 2.4 Backward compatibility
- Keep `Ollama` class in `intelligence/llm.py` as compatible alias/wrapper
- Expose: `.available()`, `.generate(prompt, system="", json_mode=False, task="fast"|"deep")`, `.generate_json()`, `.calls`, `.model`
- Add `"nvidia"` to `updater/llm_verify.py` PROVIDERS and default `LINKEDIN_LLM_ORDER`
- Per-run call cap: `LLM_MAX_CALLS_PER_RUN` (default 150)
- Persistent LLM response cache: `data/cache/llm_cache.json` keyed by `(job_id, text_hash, prompt_version)`

### 2.5 Security cleanup
- Remove hardcoded fallback API key in `run_browser_agent.py` line 12
- Update `jobhunt doctor` in `cli.py` to report active NVIDIA fast/deep models and key status

## Part 3: Train/Ground the LLM (intelligence/brain.py)

### 3.1 Candidate & Preference Memory
- Combine `Settings.profile` + verified claims from `resume/facts.json`
- Summarize real ticks from `data/jobs.csv` and `data/report_marks.jsonl`:
  - Recent `APPLIED` / `REFERRAL` titles/companies
  - `NOT_RELEVANT` titles/reasons as few-shot preference guidance
- Cache once per run

### 3.2 Smart Scoring & Filtering (intelligence/decider.py)
- Use fast NVIDIA tier for jobs in `LLM_BAND_LOW..LLM_BAND_HIGH` and borderline `WATCH`
- Inject preference memory into prompts
- Catch subtle domain mismatches, disguised senior/sales/coding-only roles, true entry-level fits
- Bounded by `LLM_MAX_SHIFT` and `gate()`

### 3.3 Structured HTML Extraction Fallback (collectors/careers.py)
- When static HTML + JSON-LD + Playwright finds 0 jobs on reachable careers_pages URL with real page text
- Ask fast NVIDIA model (bounded per run, cached by page fingerprint)
- Extract `[{title, url, location}]` strictly from page's anchors/text
- Verify every extracted `url` exists verbatim in page's links (no fabrication)

### 3.4 Outreach Drafts & Resume Gap-Filling
- Route through deep NVIDIA tier
- Keep `facts.json` grounding and `InventionError` checks intact

## Part 4: Post-Run AI Review & Safe Self-Heal (jobhunt review)

### 4.1 CLI command `jobhunt review` (+ optional `--review` / `AUTO_REVIEW=true`)
- Build diagnostic snapshot from:
  - Latest `logs/jobhunt.log` and `logs/errors.log` tracebacks
  - Last 7 days `data/source_stats.json` (flag sudden collector drops)
  - Failing/idle targets in `data/source_health.json`
  - Summary counts from `drafts/REPORT-latest.md`
- Call deep NVIDIA model to produce:
  1. Root-cause diagnosis (external WAF/429s vs real Python bugs)
  2. Actionable user steps (pin productive sheets, refresh portals, check health)
  3. Exact suspected code locations for tracebacks/bugs
- Write `drafts/REVIEW-latest.md` and print concise terminal summary
- Link/embed in `REPORT-latest.md`

### 4.2 Safe Self-Heal Mode (`jobhunt review --propose-fix` / `--apply`)
- NEVER let `jobhunt run` blindly overwrite .py files mid-run
- When tracebacks/collector code bugs detected (NOT external anti-bot/429):
  - Generate minimal unified diff under `drafts/patches/`
  - Run `pytest` and record exact pass/fail counts
  - Only apply when `--apply` explicitly passed AND pytest passes 100%
  - Save timestamped backup under `backups/` first
  - Auto-revert if any test fails

## Acceptance Criteria
- All safety invariants preserved: no auto-submit, no LinkedIn/Naukri fetch, no invented facts, no CAPTCHA bypass, no key logging
- Clean degradation to rule-based operation if NVIDIA NIM unavailable
- Offline unit tests with httpx.MockTransport for:
  - NVIDIA NIM client (chat_template_kwargs, 400/422 retry, thinking stripping, reasoning_content, failover, caching, secret redaction)
  - careers.py _remember(page=None) fix + URL-verified LLM extraction
  - workday.py partial-429 resilience
  - intelligence/brain.py preference extraction from jobs.csv
  - jobhunt review diagnosis + pytest-gated patch safety
- Verify: pytest passes, jobhunt.bat doctor, jobhunt.bat run --dry-run, jobhunt.bat review