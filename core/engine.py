"""Pipeline orchestrator.

    collect -> filter -> merge -> score -> dedupe -> verify -> rescore
            -> contacts -> resumes and PDFs -> drafts -> report -> store

Every stage is wrapped so a failure degrades the run rather than ending it,
and a failed source never discards what the other sources returned. You
start runs yourself (`jobhunt run`) when you are online; core/runtime.py
keeps the PC awake, waits out a dropped connection, and lets a cut-off run
resume where it stopped.
"""

from __future__ import annotations

import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from collectors import build, make_client
from collectors.base import is_no_fetch
from collectors.other_systems import DETAIL_FILL_MAX, fill_thin_descriptions, needs_detail
from config import Settings
from core.clock import IST, ist_date, now_utc
from core.dedupe import ATS_SOURCES, mark_duplicates
from core.employers import EmployerList, apply_rotation, record_discovered
from core.history import History
from core.models import Decision, Job, JobStatus, RunResult, SourceResult
from core.report import is_main, is_sheet_lead, is_uncertain_candidate, write_report
from core.source_stats import SourceStats
from core.state import State
from enrichment.blocklist import Blocklist
from enrichment.contacts import find as find_contact, name_from_posting
from enrichment.verify import ats_from_url, verify_all
from intelligence.brain import CandidateBrain, get_brain
from intelligence.decider import decide
from intelligence.eligibility import THIN_TEXT, location_verdict, role_relevance
from intelligence.llm import LLMClient
from observability.logger import get_logger
from outreach.drafts import draft_for, write_index
from storage.csv_store import CsvStore
from storage.sqlite_store import SqliteStore

try:
    from resume.bank import FactBank
    from resume.picker import pick as pick_resume
    from resume.pdf import is_current_format
    from resume.tailor import InventionError, ResumeBuildError, tailor, write as write_resume
    _RESUME_OK = True
except Exception:  # noqa: BLE001
    _RESUME_OK = False

# Bump when scoring rules change so every stored job is re-scored once.
SCORE_VERSION = "2026-10-27.job-text-domain-v12"

# Do not re-run a network verification more often than this.
REVERIFY_HOURS = 6


def unread(job: Job) -> bool:
    """A listing whose full job text has not been read yet (Workday and similar
    lists give a title and a line). Its score says little until it is read."""
    return len((job.description or "").strip()) < THIN_TEXT


def new_first(job: Job) -> tuple[int, int]:
    """Sort key: jobs not yet shown in an earlier day's report first, then by score."""
    shown_before = bool(job.reported_at) and job.reported_at[:10] != ist_date()
    return (1 if shown_before else 0, -job.score)


class Engine:
    def __init__(self, settings: Settings, on_event=None):
        self.s = settings
        self.log = get_logger(settings.log_dir, settings.verbose)
        self.state = State.load(settings.state_path)
        self.csv = CsvStore(settings.csv_path)
        self.db = SqliteStore(settings.db_path)
        self.llm = LLMClient(settings)
        self.brain = CandidateBrain(settings)
        self.blocklist = Blocklist(settings.blocked_companies)
        self.history = History(settings.data_dir, keep=settings.history_keep)
        self.source_stats = SourceStats(settings.data_dir / "source_stats.json")
        self.bank = self._load_bank()
        self._library = None
        self._library_loaded = False
        self.employers = self._load_employers()
        # Optional callback so the CLI can draw progress without the engine
        # knowing anything about Rich.
        self.on_event = on_event or (lambda *_a, **_k: None)
        # Checkpoint, caches, per-source health and the connection guard for
        # one run (core/runtime.py). Created in run(); None outside a run.
        self.runtime = None
        self._gemini_row_states: dict[str, str] = {}

    def _emit(self, kind: str, message: str) -> None:
        self.on_event(kind, message)

    def _load_bank(self):
        if not _RESUME_OK or not self.s.resume_facts.exists():
            return None
        try:
            return FactBank.load(self.s.resume_facts)
        except Exception:  # noqa: BLE001
            self.log.exception("could not load resume fact bank")
            return None

    def content_library(self):
        """The resume content library (resume/library.py), loaded once per run
        and re-validated, not regenerated, if facts.json changed. None means
        the classic engine (your own sentences, selected and ordered) is used."""
        if self._library_loaded:
            return self._library
        self._library_loaded = True
        if self.bank is None or not getattr(self.s, "resume_library", True):
            return None
        try:
            from resume import library as content_library

            self._library = content_library.load(self.bank, self.s.resume_facts)
        except Exception:  # noqa: BLE001
            self.log.exception("could not load the resume content library; using the classic resume engine")
            self._library = None
        return self._library

    def _load_employers(self) -> EmployerList:
        try:
            return EmployerList.load_all(getattr(self.s, "priority_employers_file", None),
                                         getattr(self.s, "reference_companies_file", None))
        except Exception:  # noqa: BLE001
            self.log.exception("could not load the priority employer list")
            return EmployerList([])

    def rotate_employer_feeds(self) -> dict:
        """Add today's share of priority-employer feeds to the collectors."""
        try:
            summary = apply_rotation(self.s, date.fromisoformat(ist_date()[:10]), self.employers)
        except Exception:  # noqa: BLE001
            self.log.exception("employer rotation failed")
            return {"due": 0, "added": {}, "skipped": [], "portals": {}}
        added = sum(len(v) for v in summary["added"].values())
        if summary["due"]:
            self._emit("progress", f"employer feeds: {summary['due']} due today, {added} added to the "
                                   f"boards in .env")
        p = summary.get("portals") or {}
        if p:
            self._emit("progress", f"company portal list: {p['companies']} companies, {p['job_feed']} read through "
                                   f"their job system, {p['careers_page']} careers pages read directly"
                                   + (f", {p['your_links']} from your own links" if p.get("your_links") else "")
                                   + ("" if p.get("careers_page_collector_on") else
                                      " (careers_pages is not in ENABLED_COLLECTORS, so those pages are skipped)"))
        return summary

    # -- stages ------------------------------------------------------------

    def collect(self, result: RunResult | None = None) -> tuple[list[SourceResult], dict[str, set[str]], set[str]]:
        """Run every enabled source. Returns (results, ids seen per source,
        sources whose fetch was complete)."""
        results: list[SourceResult] = []
        seen: dict[str, set[str]] = {}
        complete: set[str] = set()
        collectors = build(self.s)
        if not collectors:
            self.log.warning("No collectors enabled")
            return results, seen, complete

        runnable = []
        for col in collectors:
            setup = col.not_configured() if hasattr(col, "not_configured") else ""
            if setup:
                # Waiting for a key or login: say so, but it is not a failure
                # and must not trip the circuit breaker.
                self._emit("skip", f"{col.name} not set up yet: {setup}")
                results.append(SourceResult(name=col.name, complete=False, warnings=[f"not set up: {setup}"]))
                continue
            if self.state.is_tripped(col.name):
                self._emit(
                    "skip",
                    f"{col.name} skipped after 3 failures in a row; it is retried "
                    f"automatically after 12 hours (or run `jobhunt reset-sources`)",
                )
                results.append(SourceResult(name=col.name, error="circuit breaker open", complete=False))
            else:
                runnable.append(col)

        # Sources are independent services, so they are searched in parallel.
        # Results are handled in the configured order afterwards.
        from concurrent.futures import ThreadPoolExecutor

        rt = self.runtime

        def run_one(col, client):
            col.runtime = rt
            if hasattr(col, "llm"):
                col.llm = self.llm
            targets = getattr(col, "targets", None)
            if rt is not None and not (targets() if callable(targets) else []):
                # A source searched as a whole (Jooble, GitHub sheets): reuse its
                # answer if an interrupted run earlier today already fetched it.
                rows = rt.checkpoint.get(col.name, "*")
                if rows is not None:
                    return SourceResult(name=col.name, jobs=[Job.from_row(r) for r in rows], complete=False,
                                        warnings=["reused from the interrupted run earlier today"])
                res = col.run(client)
                if res.ok and not rt.net.offline:
                    rt.checkpoint.put(col.name, "*", [j.to_row() for j in res.jobs])
                return res
            return col.run(client)

        if rt is not None and rt.checkpoint.reused_from:
            self._emit("ok", f"resuming the run cut off at {rt.checkpoint.reused_from[:16].replace('T', ' ')} UTC: "
                             f"companies already fetched then are reused, only the rest is fetched now")
        self._emit("progress", f"searching {', '.join(c.name for c in runnable)} in parallel ...")
        with make_client() as client, ThreadPoolExecutor(max_workers=max(1, len(runnable))) as pool:
            fetched = list(pool.map(lambda c: run_one(c, client), runnable))
        if rt is not None:
            rt.save()
            if rt.checkpoint.resumed:
                self._emit("ok", f"{rt.checkpoint.resumed} company boards and pages reused from the interrupted run")
            hits = rt.cache.hits
            if hits["pages"] or hits["details"]:
                self._emit("ok", f"unchanged since last run, not downloaded again: {hits['pages']} careers pages, "
                                 f"{hits['details']} job descriptions")
            if rt.skipped:
                self._emit("skip", f"{len(rt.skipped)} board(s) skipped after answering 'not found' for days "
                                   f"(retried weekly; see `jobhunt health`)")

        for col, res in zip(runnable, fetched):
            results.append(res)
            if col.name == "gemini_sheet":
                self._gemini_row_states = dict(getattr(col, "row_states", {}) or {})
            if not res.ok:
                n = self.state.record_failure(col.name)
                self.log.error("%s failed (%d in a row): %s", col.name, n, res.error)
                self._emit("fail", f"{col.name}: {res.error}")
                continue
            seen[col.name] = {j.job_id for j in res.jobs}
            if res.complete:
                complete.add(col.name)
            # Blocked employers are removed here, at the earliest possible
            # point, so they never reach storage, drafts or the report.
            kept, removed = self.blocklist.filter(res.jobs)
            if removed:
                names = sorted({j.company for j in removed})
                self._emit("skip", f"{col.name}: blocked {len(removed)} posting(s) from {', '.join(names)}")
                if result is not None:
                    result.blocked += len(removed)
            res.jobs = kept
            self.state.record_success(col.name)
            self.log.info("%s returned %d jobs in %.1fs", col.name, len(res.jobs), res.seconds)
            note = f", {len(res.warnings)} partial failure(s)" if res.warnings else ""
            self._emit("ok", f"{col.name}: {len(res.jobs)} listings in {res.seconds:.0f}s{note}")
            for w in res.warnings:
                self.log.info("%s partial failure: %s", col.name, w)
        return results, seen, complete

    @staticmethod
    def prefilter(job: Job) -> str:
        """Reason to drop a freshly collected listing before it is stored,
        or "" to keep it. Drops only what can never be a match: a location
        clearly outside India, or a title in a function you are not
        targeting. Everything else is kept and scored."""
        if job.source == "gemini_sheet":
            return ""
        verdict, note = location_verdict(job.location, job.remote)
        if verdict == "foreign":
            return note
        rel, note, _ = role_relevance(job.role, job.description)
        if rel == 0:
            return note
        return ""

    def score_all(self, jobs: dict[str, Job], force: bool = False, only: list[Job] | None = None) -> tuple[int, int, int]:
        """Score everything that needs it. Returns (scored, llm_calls, killed)."""
        scored = llm_calls = killed = 0
        use_llm = self.llm.available()
        if self.s.llm_enabled and not use_llm:
            self._emit("warn", "Ollama is not reachable, scoring with rules only.")

        if only is not None:
            targets = only
        else:
            targets = [
                j for j in jobs.values()
                if force
                or j.status == JobStatus.NEW.value
                or not self.state.is_fresh(j.job_id, self.s.rescore_after_days)
            ]

        for job in targets:
            try:
                card, used = decide(job, self.s, self.llm if use_llm else None, self.brain)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("scoring failed for %s", job.job_id)
                job.reason = f"scoring error: {exc}"
                job.decision = Decision.SKIP.value
                continue
            scored += 1
            llm_calls += int(used)
            killed += int(card.killed)
            self.state.mark_seen(job.job_id)
            if scored % 100 == 0:
                self._emit("progress", f"scored {scored}/{len(targets)}")
        return scored, llm_calls, killed

    def fill_details(self, jobs: dict[str, Job]) -> list[Job]:
        """Fetch the full text of short listings that could reach the report.
        Each one is fetched once: the longer text is kept in jobs.csv."""
        thin = [
            j for j in jobs.values()
            if needs_detail(j) and not j.acted and not j.dup_of
            and (j.score >= self.s.watch_threshold or unread(j)) and j.role_relevance > 0
            and j.eligibility != "ineligible" and j.verification not in ("closed", "expired")
        ]
        if not thin:
            return []
        thin.sort(key=lambda j: -j.score)
        self._emit("progress", f"reading the full text of {min(len(thin), DETAIL_FILL_MAX)} short listing(s) ...")
        cache = self.runtime.cache if self.runtime is not None else None
        try:
            with make_client() as client:
                filled = fill_thin_descriptions(thin, client, cache=cache)
        except Exception:  # noqa: BLE001
            self.log.exception("full-text stage failed")
            return []
        self._emit("ok", f"full job text read for {len(filled)} of {min(len(thin), DETAIL_FILL_MAX)} short listing(s)")
        return filled

    @staticmethod
    def _needs_link_recheck(j: Job) -> bool:
        """True when an uncertain record previously received a placeholder
        'not confirmed' status without actually checking its career-site URL."""
        if j.verification != "uncertain" or is_no_fetch(j.job_url) or j.source == "jooble":
            return False
        ev = (j.verify_evidence or "").lower()
        return any(m in ev for m in (
            "which the agent cannot confirm",
            "its search is capped",
            "not on the company's careers page today",
            "employer page not confirmed",
        ))

    def verification_candidates(self, jobs: dict[str, Job], ignore_cooldown: bool = False) -> list[Job]:
        """Jobs worth a network check, best first. Recently verified ones
        are skipped so a second run on the same day costs almost nothing."""
        out = []
        for j in jobs.values():
            if j.acted or j.dup_of or j.verification in ("closed", "expired"):
                continue
            if j.source == "gemini_sheet":
                # Gemini Sheet rows never scrape non-ATS HTML. Only structured ATS
                # links (or never-stamped rows, which get stamped free) enter here.
                if not ats_from_url(j.job_url) and j.verification:
                    continue
                if ats_from_url(j.job_url) and not ignore_cooldown and _hours_since_ist(j.verified_at) < REVERIFY_HOURS and j.verification:
                    continue
                out.append(j)
                continue
            if j.role_relevance == 0:
                continue
            if j.score < self.s.watch_threshold and not unread(j):
                continue
            if j.eligibility == "ineligible" and j.source != "workday":
                # Workday list entries have no description; the detail page
                # may show the job is in fact eligible, so they still get checked.
                continue
            if is_no_fetch(j.job_url) and j.verification:
                continue
            if not ignore_cooldown and _hours_since_ist(j.verified_at) < REVERIFY_HOURS and j.verification:
                if not self._needs_link_recheck(j):
                    continue
            if j.eligibility == "ineligible" and j.verification == "open":
                continue  # already confirmed and you cannot apply; save the budget
            out.append(j)
        # Never-checked jobs come first, then report-worthy APPLY/APPLY_LATER
        # items, then checkable career links over uncheckable aggregators, then
        # ATS links first, then highest score.
        out.sort(key=lambda j: (
            bool(j.verification),
            not (j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value) or j.score >= self.s.later_threshold),
            is_no_fetch(j.job_url) or j.source == "jooble",
            not (j.source in ATS_SOURCES or ats_from_url(j.job_url)),
            -j.score,
        ))
        return out

    def attach_fallbacks(self, jobs: dict[str, Job]) -> tuple[int, int]:
        """Give every unverifiable listing a search link on the employer's own site.

        Returns (links added, model calls used). The links come from sources
        that belong to the employer (its own ATS link, WORKDAY_BOARDS,
        COMPANY_DOMAINS, the priority/reference/portal lists); the model is
        asked only as a last resort, with a small budget for the run.
        """
        from core.fallbacks import FallbackResolver, needs_fallback

        targets = [
            j for j in jobs.values()
            if not j.dup_of and not j.acted and j.source != "gemini_sheet" and needs_fallback(j)
        ]
        if not targets:
            return 0, 0
        llm = self.llm if self.llm.available() else None
        resolver = FallbackResolver(self.s, llm)
        added = 0
        for job in targets:
            try:
                if resolver.apply(job):
                    added += 1
            except Exception:  # noqa: BLE001 - one bad row must not stop the rest
                self.log.exception("fallback link failed for %s", job.job_id)
        if added:
            self._emit("ok", f"{added} listing(s) got a search link on the employer's own site")
        return added, resolver.calls

    def enrich_contacts(self, jobs: dict[str, Job]) -> int:
        """Attach an attributable contact to the jobs you are being asked to
        act on. Only addresses the employer published; nothing is guessed."""
        targets = [j for j in jobs.values() if is_main(j) and not j.contact_email]
        if not targets:
            return 0
        found = 0
        with make_client() as client:
            for job in targets:
                try:
                    contact = find_contact(job, client, self.s.company_domains)
                except Exception:  # noqa: BLE001
                    self.log.exception("contact lookup failed for %s", job.job_id)
                    continue
                if contact.found:
                    job.contact_email = contact.email
                    job.contact_source = contact.evidence
                    found += 1
                if not job.contact_name:
                    job.contact_name = name_from_posting(job)
                job.notes = _merge_note(job.notes, f"contact:{contact.tier}")
                job.touch()
        return found

    def _sync_gemini_sheet_states(self, jobs: dict[str, Job]) -> None:
        """Apply status updates made inside the Gemini Google Sheet (Applied,
        Interviewing, Skipped, Closed, Expired) without clobbering stronger
        user-set statuses in jobs.csv."""
        for jid, action in (self._gemini_row_states or {}).items():
            prior = jobs.get(jid)
            if prior is None:
                continue
            if action == "CLOSED":
                if prior.status != JobStatus.APPLIED.value and prior.verification != "closed":
                    prior.verification = "closed"
                    prior.verify_evidence = "marked closed in Google Sheet"
                    prior.touch()
            elif action == "EXPIRED":
                if prior.status != JobStatus.APPLIED.value and prior.verification != "expired":
                    prior.verification = "expired"
                    prior.verify_evidence = "older than max posting age in Google Sheet"
                    prior.touch()
            elif action == "APPLIED":
                if prior.status != JobStatus.APPLIED.value:
                    prior.status = JobStatus.APPLIED.value
                    prior.touch()
            elif action == "INTERVIEWING":
                if prior.status != JobStatus.APPLIED.value:
                    prior.status = JobStatus.APPLIED.value
                prior.notes = _merge_note(prior.notes, "Sheet status: Interviewing")
                prior.touch()
            elif action == "NOT_RELEVANT":
                if prior.status not in (JobStatus.APPLIED.value, JobStatus.REFERRAL.value, JobStatus.NOT_RELEVANT.value):
                    prior.status = JobStatus.NOT_RELEVANT.value
                    prior.touch()

    def match_resumes(self, jobs: dict[str, Job]) -> tuple[int, int]:
        """Recommend a resume for every good match, and write a tailored,
        validated PDF for every job the report shows: the verified-open ones,
        the uncertain ones, and every active Gemini Google Sheet lead
        (MAX_TAILORED_PER_RUN caps a run; 0 means no cap). Returns
        (recommended, pdfs_generated)."""
        if self.bank is None:
            return 0, 0
        targets = [
            j for j in jobs.values()
            if (
                (j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value) and not j.acted and not j.dup_of)
                or is_sheet_lead(j)
            )
        ]
        recommended = generated = 0
        tailor_budget = self.s.max_tailored_per_run
        # Order: non-duplicate verified-open and active sheet leads before
        # uncertain ones, and new today first. Duplicate sheet leads run after
        # their canonicals so they can reuse an already-built PDF cleanly.
        targets.sort(key=lambda j: (
            1 if (j.dup_of and is_sheet_lead(j)) else 0,
            0 if (is_main(j) or is_sheet_lead(j)) else 1,
            *new_first(j),
        ))
        for job in targets:
            if job.dup_of and is_sheet_lead(job):
                canon = jobs.get(job.dup_of)
                if canon is not None and canon.tailored_resume and _exists(canon.tailored_resume) and is_current_format(Path(canon.tailored_resume)):
                    job.resume_variant = canon.resume_variant or job.resume_variant
                    job.resume_file = canon.resume_file or job.resume_file
                    job.resume_why = canon.resume_why or job.resume_why
                    job.tailored_resume = canon.tailored_resume
                    if job.resume_variant:
                        recommended += 1
                    job.touch()
                    continue
            try:
                # Fresh for every job: the posting is re-read and all six
                # resumes are compared (their text is cached per process).
                rec = pick_resume(job, self.bank, self.s.resume_dir)
            except Exception:  # noqa: BLE001
                self.log.exception("resume pick failed for %s", job.job_id)
                continue
            recommended += 1
            job.resume_variant = rec.variant
            job.resume_file = rec.file
            job.resume_why = f"{rec.confidence} ({rec.score}/100): {rec.why}"
            if rec.warnings:
                job.notes = _merge_note(job.notes, "; ".join(rec.warnings))

            current = bool(job.tailored_resume) and job.tailored_resume.endswith(".pdf") \
                and _exists(job.tailored_resume) and is_current_format(Path(job.tailored_resume))
            shown = is_main(job) or is_uncertain_candidate(job) or is_sheet_lead(job)
            want_pdf = self.s.tailor_resumes and shown and not self.s.dry_run and not current
            if want_pdf and (tailor_budget <= 0 or generated < tailor_budget):
                old = job.tailored_resume if job.tailored_resume and _exists(job.tailored_resume) else ""
                try:
                    library = self.content_library()
                    llm = self.llm if (library is not None and self.llm.available()) else None
                    doc = tailor(job, self.bank, rec, library=library, llm=llm)
                    path = write_resume(job, doc, self.s.tailored_dir, rec=rec, bank=self.bank)
                    job.tailored_resume = str(path)
                    if old and Path(old).resolve() != path.resolve():
                        _archive_old_resume(Path(old), self.s.tailored_dir)
                    generated += 1
                    note = "resume: 1 page verified" + ("; JEE line dropped to fit" if doc.jee_removed else "")
                    job.notes = _merge_note(_drop_note(job.notes, "resume"), note)
                    self._emit("draft", f"tailored PDF: {path.name} (from {rec.variant}, 1 page verified)")
                except InventionError as exc:
                    self.log.error("refused to write tailored resume: %s", exc)
                    self._emit("fail", f"tailoring refused for {job.company}: {exc}")
                except ResumeBuildError as exc:
                    # Never deliver an unverified or two-page file; keep going with other jobs.
                    self.log.error("tailored resume failed checks for %s: %s", job.job_id, exc)
                    self._emit("fail", f"resume not ready for {job.company}: {exc}")
                    job.notes = _merge_note(_drop_note(job.notes, "resume"), f"resume: not generated ({str(exc)[:120]})")
                except Exception:  # noqa: BLE001
                    self.log.exception("tailoring failed for %s", job.job_id)
            job.touch()
        return recommended, generated

    def draft_all(self, jobs: dict[str, Job]) -> list[Job]:
        """Write outreach drafts for verified-open matches that do not have
        one yet. Drafts only. Nothing is ever sent."""
        candidates = [
            j for j in jobs.values()
            if (is_main(j) or is_sheet_lead(j)) and not self.state.has_draft(j.job_id)
        ]
        candidates.sort(key=lambda j: (0 if is_main(j) else 1, *new_first(j)))
        candidates = candidates[: self.s.max_drafts_per_run]

        written: list[Job] = []
        for job in candidates:
            if self.s.dry_run:
                self._emit("draft", f"[dry run] would draft {job.company} / {job.role}")
                written.append(job)
                continue
            try:
                path = draft_for(job, self.s, self.llm)
            except Exception as exc:  # noqa: BLE001
                self.log.exception("draft failed for %s", job.job_id)
                self._emit("fail", f"draft failed for {job.company}: {exc}")
                continue
            self.state.mark_drafted(job.job_id, str(path))
            self._emit("draft", f"{job.company} / {job.role} -> {path.name}")
            written.append(job)

        if written and not self.s.dry_run:
            write_index([j for j in jobs.values() if (is_main(j) or is_sheet_lead(j)) and j.draft_path], self.s)
        return written

    # -- entry point -------------------------------------------------------

    def run(self, force_rescore: bool = False, fresh: bool = False, use_runtime: bool = True) -> RunResult:
        started = time.monotonic()
        self.s.ensure_dirs()
        result = RunResult()
        if use_runtime and not self.s.dry_run:
            from core.runtime import RunContext

            try:
                self.runtime = RunContext(self.s.data_dir, fresh=fresh, on_event=self._emit,
                                          net_wait_minutes=getattr(self.s, "net_wait_minutes", 10))
            except Exception:  # noqa: BLE001 - never block a run on its helpers
                self.log.exception("run helpers unavailable; fetching everything")
                self.runtime = None

        # 1. Collect. A failed source is reported and skipped; the others continue.
        #    Priority employers due today are added to the ATS boards first.
        rotation = self.rotate_employer_feeds()
        sources, seen_today, complete = self.collect(result)
        result.sources = sources
        incoming: list[Job] = []
        for res in sources:
            if not res.ok:
                result.errors.append(f"source {res.name} failed: {res.error}")
            for w in res.warnings:
                kind = "" if w.startswith("not set up") else "partial failure: "
                result.errors.append(f"source {res.name} {kind}{w}")
            for job in res.jobs:
                why = self.prefilter(job)
                if why:
                    result.filtered_out += 1
                else:
                    incoming.append(job)
        result.collected = sum(len(r.jobs) for r in sources) + result.blocked

        # Employers outside the priority list are remembered for later research,
        # so the list keeps growing instead of limiting where jobs come from.
        if not self.s.dry_run and len(self.employers):
            try:
                found = record_discovered(
                    incoming, self.employers, self.s.data_dir / "employers" / "discovered_employers.csv",
                    ist_date()[:10], blocked=self.blocklist.blocks,
                )
                if found:
                    self._emit("ok", f"{found} employer(s) not on the priority list noted in data/employers/discovered_employers.csv")
            except Exception as exc:  # noqa: BLE001
                self.log.exception("could not record discovered employers")
                result.errors.append(f"discovered employers not saved: {exc}")

        # 2. Merge into the record. Ticks you make in the report after this
        #    moment are re-applied before the record is saved (step 7).
        from core.marks import replay, stamp

        loaded_at = stamp()
        jobs, new, dupes = self.csv.upsert(incoming)
        self._sync_gemini_sheet_states(jobs)
        result.new, result.duplicates = new, dupes
        self._emit("ok", f"{new} new listing(s), {dupes} already known")

        # 3. Score. A rules change re-scores everything once.
        force = force_rescore or self.state.score_version != SCORE_VERSION
        if force and not force_rescore:
            self._emit("progress", "scoring rules changed, re-scoring all stored jobs once")
        scored, llm_calls, killed = self.score_all(jobs, force=force)
        result.scored, result.llm_calls, result.killed = scored, llm_calls, killed

        # 3b. Short listings from the other job systems: read the full job
        #     text, so the experience asked and any pay figure can be seen.
        filled = self.fill_details(jobs)
        if filled:
            self.score_all(jobs, only=filled)

        # 4. Cross-source duplicates, then verification (plus follow-up for newly promoted canonicals).
        mark_duplicates(jobs)
        candidates = self.verification_candidates(jobs)
        self._emit("progress", f"verifying up to {min(len(candidates), self.s.verify_max_per_run)} shortlisted listing(s) with the employer ...")
        # Snapshot verification inputs so we only re-score jobs whose evidence
        # actually changed (verification status, description or location), not
        # every candidate that already carries a pre-existing verdict.
        before = {j.job_id: (j.verification, j.description, j.location) for j in candidates}
        try:
            with make_client() as client:
                vstats = verify_all(
                    jobs, client,
                    seen_today=seen_today,
                    complete_sources=complete,
                    candidates=candidates,
                    max_age=self.s.max_posting_age_days,
                    budget=self.s.verify_max_per_run,
                    on_progress=lambda m: self._emit("progress", m),
                )
            result.closed, result.expired = vstats.closed, vstats.expired
            result.errors += [f"verification: {e}" for e in vstats.errors[:20]]
            self._emit("ok", f"verification: {vstats.checked} checked, {vstats.network_calls} employer calls")
        except Exception as exc:  # noqa: BLE001
            self.log.exception("verification stage failed")
            result.errors.append(f"verification stage failed: {exc}")
            vstats = None

        # 5. Verification may have fetched the full description or changed the
        #    location, so re-score what it touched and re-verify newly un-duped rows.
        touched = [
            j for j in candidates
            if before.get(j.job_id) != (j.verification, j.description, j.location)
        ]
        if touched:
            self.score_all(jobs, only=touched)
        mark_duplicates(jobs)
        if vstats is not None:
            rem = self.s.verify_max_per_run - vstats.network_calls
            if rem > 0:
                checked_ids = {j.job_id for j in candidates}
                promoted = [
                    j for j in self.verification_candidates(jobs)
                    if j.job_id not in checked_ids and (
                        j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
                        or j.score >= self.s.later_threshold
                    )
                ]
                if promoted:
                    with make_client() as client:
                        v2 = verify_all(
                            jobs, client,
                            seen_today=seen_today, complete_sources=complete,
                            candidates=promoted, max_age=self.s.max_posting_age_days,
                            budget=rem,
                        )
                    result.closed += v2.closed
                    result.expired += v2.expired
                    t2 = [j for j in promoted if j.verification]
                    if t2:
                        self.score_all(jobs, only=t2)
                    mark_duplicates(jobs)
        result.cross_duplicates = sum(1 for j in jobs.values() if j.dup_of)

        # 6. Contacts, resumes and tailored PDFs, drafts.
        try:
            result.contacts_found = self.enrich_contacts(jobs)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("contact stage failed")
            result.errors.append(f"contact stage failed: {exc}")
        # 6b. Search links on the employer's own site for anything the agent
        #     could not confirm, so no report row ends in a dead link.
        try:
            links, llm_calls = self.attach_fallbacks(jobs)
            result.fallback_links = links
            result.llm_calls += llm_calls
        except Exception as exc:  # noqa: BLE001
            self.log.exception("fallback link stage failed")
            result.errors.append(f"fallback link stage failed: {exc}")
        try:
            result.resumes_matched, result.pdfs_generated = self.match_resumes(jobs)
            result.resumes_tailored = result.pdfs_generated
        except Exception as exc:  # noqa: BLE001
            self.log.exception("resume stage failed")
            result.errors.append(f"resume stage failed: {exc}")
        drafted = self.draft_all(jobs)
        result.drafted = len(drafted)

        # 7. Counts for the report.
        result.verified_open = sum(1 for j in jobs.values() if j.verification == "open" and not j.dup_of)
        result.uncertain = sum(1 for j in jobs.values() if j.verification == "uncertain" and not j.dup_of)
        result.delta = self.history.diff(jobs, interesting={Decision.APPLY.value, Decision.APPLY_LATER.value})
        source_rows = self._source_rows(sources, jobs)
        result.counts = Counter(j.decision for j in jobs.values())

        notes = self._run_notes(rotation, fallbacks=result.fallback_links)
        result.notes = notes
        if not self.s.dry_run:
            self._save_and_write_report(jobs, result, source_rows, loaded_at, rotation=rotation, notes=notes)
            self.history.write(jobs)
            self.source_stats.record(source_rows)
            self.source_stats.save()
            self.state.score_version = SCORE_VERSION
            self.state.prune()
            self.state.finish_run()
            if self.runtime is not None:
                if self.runtime.net.offline:
                    # Keep the checkpoint: the next run fetches only what was missed.
                    self.runtime.save()
                    result.errors.append("the internet connection dropped and did not come back; run again when "
                                         "online and only the companies that were missed are fetched")
                else:
                    self.runtime.finish()

        result.seconds = time.monotonic() - started
        self.log.info(
            "run complete: %d collected, %d new, %d open, %d pdfs, %d drafted, %d errors, %.1fs",
            result.collected, result.new, result.verified_open, result.pdfs_generated,
            result.drafted, len(result.errors), result.seconds,
        )
        for e in result.errors:
            self.log.warning("run issue: %s", e)
        return result

    def _save_and_write_report(self, jobs: dict[str, Job], result: RunResult, source_rows: list[dict],
                               loaded_at: str, rotation=None, notes: dict | None = None) -> None:
        from core.marks import replay, token

        try:
            ticked = replay(jobs, self.s.data_dir, loaded_at)
            if ticked:
                self._emit("ok", f"{ticked} status tick(s) made in the report during the run kept")
        except Exception:  # noqa: BLE001
            self.log.exception("could not re-apply report ticks")
        try:
            from applying.forms import ApplicationLog, report_data

            applied = report_data(jobs, ApplicationLog(self.s.data_dir / "applications.jsonl"))
        except Exception:  # noqa: BLE001
            self.log.exception("applied tab failed")
            applied = None
        try:
            md, page = write_report(jobs, result, source_rows, self.s.draft_dir,
                                    employers=self.employers, rotation=rotation, notes=notes,
                                    applied=applied, ticks_key=token(self.s.data_dir))
            result.report_path, result.report_html = str(md), str(page)
            result.digest_path = str(md)
        except Exception as exc:  # noqa: BLE001
            self.log.exception("report failed")
            result.errors.append(f"report failed: {exc}")
        today = ist_date()
        for j in jobs.values():
            if (is_main(j) or is_sheet_lead(j)) and not j.reported_at:
                j.reported_at = today
        try:
            replay(jobs, self.s.data_dir, loaded_at)
        except Exception:  # noqa: BLE001
            self.log.exception("could not re-apply report ticks")
        self.csv.save(jobs)
        try:
            self.db.rebuild(jobs)
        except Exception:  # noqa: BLE001
            self.log.exception("sqlite rebuild failed")

    def verify_existing(self, report_only: bool = True, budget: int | None = None, ignore_cooldown: bool = True):
        """Re-check stored jobs directly against their career-site links,
        re-score any enriched postings, and refresh the daily reports."""
        import re as _re
        from core.marks import stamp

        self.s.ensure_dirs()
        loaded_at = stamp()
        jobs = self.csv.load()
        if not jobs:
            return None, RunResult()
        # Clean legacy junk locations from LinkedIn extension DOM scraps.
        li_cleaned = []
        for j in jobs.values():
            if j.source == "linkedin":
                loc = _re.sub(r"\s+", " ", (j.location or "").strip()).strip("·•|- ")
                if not loc or not _re.search(r"[a-zA-Z]", loc) or (j.company and loc.lower() == j.company.strip().lower()):
                    j.location = "India"
                    li_cleaned.append(j)
        if li_cleaned:
            self.score_all(jobs, only=li_cleaned)

        candidates = self.verification_candidates(jobs, ignore_cooldown=ignore_cooldown)
        if report_only:
            candidates = [
                j for j in candidates
                if j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
                or j.score >= self.s.later_threshold
            ]
        cap = budget if budget is not None else max(self.s.verify_max_per_run, len(candidates))
        self._emit("progress", f"verifying {min(len(candidates), cap)} listing(s) directly against their links ...")
        with make_client() as client:
            vstats = verify_all(
                jobs, client,
                seen_today={},
                complete_sources=set(),
                candidates=candidates,
                max_age=self.s.max_posting_age_days,
                budget=cap,
                on_progress=lambda m: self._emit("progress", m),
            )
            touched = [j for j in candidates if j.verification]
            if touched:
                self.score_all(jobs, only=touched)
            mark_duplicates(jobs)
            rem = cap - vstats.network_calls
            if rem > 0:
                checked_ids = {j.job_id for j in candidates}
                promoted = [
                    j for j in self.verification_candidates(jobs, ignore_cooldown=ignore_cooldown)
                    if j.job_id not in checked_ids and (
                        not report_only
                        or j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
                        or j.score >= self.s.later_threshold
                    )
                ]
                if promoted:
                    v2 = verify_all(
                        jobs, client,
                        seen_today={}, complete_sources=set(),
                        candidates=promoted, max_age=self.s.max_posting_age_days,
                        budget=rem,
                    )
                    vstats.checked += v2.checked
                    vstats.network_calls += v2.network_calls
                    vstats.closed += v2.closed
                    vstats.expired += v2.expired
                    vstats.errors.extend(v2.errors)
                    t2 = [j for j in promoted if j.verification]
                    if t2:
                        self.score_all(jobs, only=t2)
                    mark_duplicates(jobs)
        vstats.open = sum(1 for j in jobs.values() if j.verification == "open")
        vstats.uncertain = sum(1 for j in jobs.values() if j.verification == "uncertain")
        result = RunResult(
            closed=vstats.closed,
            expired=vstats.expired,
            verified_open=sum(1 for j in jobs.values() if j.verification == "open" and not j.dup_of),
            uncertain=sum(1 for j in jobs.values() if j.verification == "uncertain" and not j.dup_of),
            cross_duplicates=sum(1 for j in jobs.values() if j.dup_of),
            counts=Counter(j.decision for j in jobs.values()),
            errors=[f"verification: {e}" for e in vstats.errors[:40]],
        )
        try:
            result.fallback_links, fb_calls = self.attach_fallbacks(jobs)
            result.llm_calls += fb_calls
        except Exception as exc:  # noqa: BLE001
            self.log.exception("fallback link stage failed")
            result.errors.append(f"fallback link stage failed: {exc}")
        if not self.s.dry_run:
            source_rows = []
            for src_name in sorted({j.source for j in jobs.values() if j.source}):
                mine = [j for j in jobs.values() if j.source == src_name and not j.dup_of]
                relevant = sum(
                    1 for j in mine
                    if j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value)
                    and j.verification not in ("closed", "expired")
                )
                source_rows.append({
                    "source": src_name,
                    "collected": len(mine),
                    "relevant": relevant,
                    "open": sum(1 for j in mine if is_main(j)),
                    "status": "verified",
                })
            self._save_and_write_report(jobs, result, source_rows, loaded_at,
                                        notes=self._run_notes(None, fallbacks=result.fallback_links))
        return vstats, result

    def _run_notes(self, rotation, fallbacks: int = 0) -> dict:
        """Run reliability and list-freshness notes for the report."""
        notes: dict = {"attention": [], "resumed": 0, "cache_hits": {}, "net_waits": 0, "skipped": [],
                       "list_age_days": None, "fallbacks": fallbacks}
        rt = self.runtime
        if rt is not None:
            notes.update(attention=rt.health.attention(), resumed=rt.checkpoint.resumed,
                         cache_hits=dict(rt.cache.hits), net_waits=rt.net.waits, skipped=list(rt.skipped))
        notes["list_age_days"] = company_list_age(self.s)
        return notes

    def _source_rows(self, sources: list[SourceResult], jobs: dict[str, Job]) -> list[dict]:
        rows = []
        for res in sources:
            if res.name == "gemini_sheet":
                mine = [j for j in jobs.values() if j.source == res.name]
                relevant = sum(1 for j in mine if is_sheet_lead(j))
                opened = sum(1 for j in mine if j.verification == "open" and not j.acted)
            else:
                mine = [j for j in jobs.values() if j.source == res.name and not j.dup_of]
                relevant = sum(1 for j in mine if j.decision in (Decision.APPLY.value, Decision.APPLY_LATER.value) and j.verification not in ("closed", "expired"))
                opened = sum(1 for j in mine if is_main(j))
            if not res.ok:
                status = f"failed: {res.error[:80]}"
            elif res.warnings:
                status = f"ok, {len(res.warnings)} partial failure(s)"
            else:
                status = "ok"
            rows.append({
                "source": res.name, "collected": len(res.jobs), "relevant": relevant,
                "open": opened, "status": status if status != "ok" else "ok",
            })
        return rows

    def all_jobs(self) -> dict[str, Job]:
        return self.csv.load()


REFRESH_AFTER_DAYS = 30


def company_list_age(settings) -> int | None:
    """Days since the daily company list was rebuilt, or None when unknown."""
    import json
    from pathlib import Path

    p = Path(getattr(settings, "company_portals_file", "")).with_name("company_portals_summary.json")
    try:
        built = json.loads(p.read_text(encoding="utf-8")).get("built", "")
        return (date.today() - date.fromisoformat(built)).days
    except (OSError, ValueError, json.JSONDecodeError):
        return None


def _exists(path: str) -> bool:
    from pathlib import Path

    try:
        return Path(path).exists()
    except OSError:
        return False


def _hours_since_ist(stamp: str) -> float:
    """Hours since an 'YYYY-MM-DD HH:MM IST' stamp; large if unparseable."""
    try:
        when = datetime.strptime(stamp.replace(" IST", ""), "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    except (ValueError, AttributeError):
        return 1e9
    return (now_utc() - when).total_seconds() / 3600


def _drop_note(existing: str, prefix: str) -> str:
    """Remove earlier notes that start with `prefix:` (so a status is replaced, not stacked)."""
    parts = [p.strip() for p in (existing or "").split("|") if p.strip()]
    return " | ".join(p for p in parts if not p.startswith(f"{prefix}:"))


def _archive_old_resume(old: Path, tailored_dir: Path) -> None:
    """Move a resume made by the old renderer into tailored-resumes/old-format/
    (kept, not deleted) once its replacement has passed every check."""
    from resume.pdf import is_current_format

    try:
        if old.exists() and not is_current_format(old):
            dest = tailored_dir / "old-format"
            dest.mkdir(parents=True, exist_ok=True)
            target = dest / old.name
            if not target.exists():
                old.replace(target)
    except OSError:
        pass


def _merge_note(existing: str, addition: str) -> str:
    """Append a note without duplicating it across daily runs."""
    parts = [p.strip() for p in (existing or "").split("|") if p.strip()]
    if addition and addition not in parts:
        parts.append(addition)
    return " | ".join(parts)[:400]
