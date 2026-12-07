# JobHunt NVIDIA NIM Upgrade - Implementation Plan

## Phase 1: Fix Immediate Collection Bugs

### 1.1 Fix `collectors/careers.py` Playwright caching crash
- **Issue**: Line 352-354 calls `self._remember(cache, url, None, fp, relevant, "", [])` with `page=None`, but `_remember()` at line 494 does `page.headers.get("etag", "")` which raises `AttributeError`
- **Fix**: 
  - Modify `_remember()` to handle `page=None` gracefully (already partially done at lines 495-497 but need to verify)
  - Remove duplicate `_robots` definition (lines 78 and 88)
  - Add proper logging with `logging.getLogger("jobhunt")`

### 1.2 Fix `collectors/workday.py` partial 429 resilience
- **Issue**: First 5 boards (Accenture, Mastercard, PwC x2, Citi) return HTTP 429 with `cf-mitigated: challenge`, causing `edge_cooldown` to skip all remaining ~134 Workday boards
- **Fix**:
  - Implement per-host cooldown tracking instead of global
  - Sort boards by health (recently healthy first) using `data/source_health.json`
  - Only trip circuit breaker when NO boards work, not when some are challenged
  - Keep conservative pacing (PACE_SECONDS, low concurrency, jitter)

### 1.3 Add unit tests
- `test_remember_handles_none_page` - already exists in test_careers.py
- `test_playwright_success_path_caches_jobs` - already exists
- Need to add: `test_workday_partial_429_resilience`, `test_workday_health_sorting`

## Phase 2: NVIDIA NIM LLM Brain

### 2.1 Configure NVIDIA NIM in `config.py` / `.env.example` / `intelligence/llm.py`
- Endpoint: `https://integrate.api.nvidia.com/v1/chat/completions`
- Read `NVIDIA_API_KEY` from `.env`, sanitize whitespace/quotes/`Bearer ` prefix
- Register secret with `collectors.base.register_secret()`
- Tiered models:
  - **Fast/JSON** (scoring, extraction): `nvidia/nemotron-3.5-lightning-30b-a3b` → `nvidia/nemotron-3.5-bolt-e4b` → `nvidia/nemotron-3.5-super-vl-120b-a12b`
  - **Deep/Prose** (review, cover letters, resume gaps): `nvidia/nemotron-3-ultra-550b-a55b` → `nvidia/nemotron-3.5-super-vl-120b-a12b` → `nvidia/nemotron-3.5-lightning-30b-a3b`
- Env overrides: `NVIDIA_FAST_MODEL`, `NVIDIA_DEEP_MODEL`
- Retired model mapping from `ai-agent-extension/background.js`

### 2.2 Critical NVIDIA NIM Request/Response Handling
- JSON mode: send `"chat_template_kwargs": {"enable_thinking": false}` for Nemotron 3.5/Ultra
- Auto-retry once without `chat_template_kwargs` on HTTP 400/422
- Sufficient `max_tokens`: 4096 (JSON), 8192 (prose/review)
- Temperature: 0.1 (JSON), 0.35 (prose)
- Strip `thinking...` blocks and handle `reasoning_content` fallback
- Failover on 429/503/5xx/404 to next model in tier, then to Ollama
- On 401/403: stop retrying, surface clear actionable error (never leak key)

### 2.3 Backward Compatibility
- Keep `Ollama` class as alias/wrapper exposing same interface
- Add `"nvidia"` to `updater/llm_verify.py` PROVIDERS
- Add `LLM_MAX_CALLS_PER_RUN` (default 150)
- Add persistent LLM response cache: `data/cache/llm_cache.json` keyed by `(job_id, text_hash, prompt_version)`

### 2.4 Security Cleanup
- Remove hardcoded fallback API key in `run_browser_agent.py` line 12
- Update `jobhunt doctor` in `cli.py` to report active NVIDIA models and key status

## Phase 3: "Train" (Ground & Personalize) the LLM

### 3.1 Create `intelligence/brain.py`
- Combine `Settings.profile` + verified claims from `resume/facts.json`
- Summarize candidate's real ticks from `data/jobs.csv` and `data/report_marks.jsonl`
- Recent `APPLIED` / `REFERRAL` titles/companies vs `NOT_RELEVANT` titles/reasons
- Cache once per run as compact few-shot preference guidance

### 3.2 Smart Scoring & Filtering (`intelligence/decider.py`)
- Use **fast** NVIDIA tier for jobs in `LLM_BAND_LOW..LLM_BAND_HIGH`
- Inject preference memory into prompts
- Bounded by `LLM_MAX_SHIFT` and `gate()`

### 3.3 Structured HTML Extraction Fallback (`collectors/careers.py`)
- Only when static HTML + JSON-LD + Playwright finds 0 jobs on reachable URL
- Ask **fast** NVIDIA model to extract `[{title, url, location}]` from page text
- Verify every extracted `url` exists verbatim in page's links (no fabrication)
- Bounded per run, cached by page fingerprint

### 3.4 Outreach Drafts & Resume Gap-Filling
- Route through **deep** NVIDIA tier
- Keep `facts.json` grounding and `InventionError` checks

## Phase 4: Post-Run AI Review & Safe Self-Heal

### 4.1 Add `jobhunt review` CLI Command
- Build diagnostic snapshot from:
  - Latest `logs/jobhunt.log` and `logs/errors.log`
  - Last 7 days `data/source_stats.json`
  - Failing/idle targets in `data/source_health.json`
  - Summary counts from `drafts/REPORT-latest.md`
- Call **deep** NVIDIA model to produce:
  1. Root-cause diagnosis (separate WAF/429s from real bugs)
  2. Actionable user steps
  3. Exact suspected code locations
- Write `drafts/REVIEW-latest.md` and print summary

### 4.2 Safe Self-Heal Mode (`jobhunt review --propose-fix` / `--apply`)
- **Never** auto-overwrite `.py` files mid-run without verification
- Generate minimal unified diff under `drafts/patches/`
- Run `pytest` and record pass/fail counts
- Only apply with explicit `--apply` AND 100% pytest pass
- Save timestamped backup under `backups/` first
- Auto-revert if any test fails

## Acceptance Criteria
- All existing tests pass: `.\.venv\Scripts\pytest.exe`
- `.\jobhunt.bat doctor` reports NVIDIA models correctly
- `.\jobhunt.bat run --dry-run` works
- `.\jobhunt.bat review` produces meaningful diagnosis
- No API keys in logs
- Graceful degradation to rules-only when NVIDIA unavailable