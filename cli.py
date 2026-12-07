"""Command line interface.

    jobhunt doctor            check your config before wasting a run
    jobhunt probe [--detail]  test every source endpoint, board by board
    jobhunt run [--fresh]     the whole pipeline; run it yourself when online
    jobhunt health            company boards and pages that keep failing or stay empty
    jobhunt refresh-companies re-check the daily company list (monthly)
    jobhunt report [--html]   today's report
    jobhunt track             open the HTML report and save your status ticks
    jobhunt list              what is in the record
    jobhunt show <id>         one job in full
    jobhunt drafts            what is waiting for you
    jobhunt mark <id>         record APPLIED, NOT_RELEVANT, REJECTED, SENT
    jobhunt apply [<id>]      fill Greenhouse/Lever/Ashby forms in Edge; you click Submit
    jobhunt stats             which sources produce matches
    jobhunt schedule status   check the daily 3 PM IST task
    jobhunt audit-resumes     check facts.json against your six PDFs

There is no `send` command, and `apply` never clicks Submit. That is deliberate.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from collectors import available, build, make_client
from config import config_problems, load_settings
from core.engine import Engine
from core.models import Decision, JobStatus
from core.state import State
from intelligence.llm import Ollama

app = typer.Typer(
    add_completion=False,
    help="Personal job agent. Finds and scores jobs, drafts outreach, never sends.",
)
schedule_app = typer.Typer(help="Install, check or remove the daily 3:00 PM IST run.")
app.add_typer(schedule_app, name="schedule")

# Windows consoles default to cp1252; job titles carry characters it cannot
# encode, which used to crash printing. Re-wrap stdout as UTF-8.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
console = Console(no_color=bool(os.getenv("NO_COLOR")))

DECISION_STYLE = {
    "APPLY": "bold green",
    "APPLY_LATER": "yellow",
    "WATCH": "cyan",
    "SKIP": "dim",
    "UNDECIDED": "dim",
}


def _settings(dry_run: bool = False, verbose: bool = False):
    s = load_settings()
    s.dry_run = dry_run
    s.verbose = verbose
    return s


# ---------------------------------------------------------------------------


@app.command()
def doctor() -> None:
    """Check configuration and the local model before you rely on a run."""
    s = _settings()
    s.ensure_dirs()

    console.print(Panel("Configuration check", style="bold"))

    problems = config_problems(s)
    if problems:
        for p in problems:
            console.print(f"  [yellow]![/yellow] {p}")
    else:
        console.print("  [green]ok[/green] profile looks complete")

    console.print()
    console.print(f"  Collectors enabled: {', '.join(s.enabled_collectors) or 'none'}")
    unknown = [c for c in s.enabled_collectors if c not in available()]
    if unknown:
        console.print(f"  [red]![/red] unknown collector name(s), ignored: {', '.join(unknown)}")
    console.print(f"  Jooble key:         {'set' if s.jooble_key else 'not set'}")
    console.print(f"  Search queries:     {len(s.search_queries)} role-title variants")
    console.print(f"  Workday boards:     {len(s.workday_boards)}")
    console.print(f"  Greenhouse boards:  {', '.join(s.greenhouse_boards) or 'none'}")
    console.print(f"  Lever boards:       {', '.join(s.lever_boards) or 'none'}")
    console.print(f"  Ashby boards:       {', '.join(s.ashby_boards) or 'none'}")
    console.print(f"  Gemini sheet:       {'set' if s.gemini_sheet_url else 'not set'}")
    console.print(
        f"  Blocked employers:  "
        f"[red]{', '.join(s.blocked_companies) or 'NONE SET'}[/red]"
    )
    from datetime import date

    from core.employers import EmployerList

    emp = EmployerList.load_all(s.priority_employers_file, s.reference_companies_file)
    if len(emp):
        pri, ref = emp.priority, emp.reference
        feeds = [e for e in pri if e.feed and e.every]
        ref_feeds = [e for e in ref if e.feed and e.every]
        due = emp.due_feeds(date.today())
        console.print(
            f"  Priority employers: {len(pri)} ({sum(e.shortlisted for e in pri)} on the verified shortlist), "
            f"{len(feeds)} public feeds"
            + ("" if s.employer_rotation else " [yellow](rotation is off: EMPLOYER_ROTATION=false)[/yellow]")
        )
        if ref:
            console.print(f"  Reference companies (from your sheets): {len(ref)} more, {len(ref_feeds)} with a public feed")
        else:
            console.print(f"  [yellow]![/yellow] reference company list not found at {s.reference_companies_file}")
        from core.engine import REFRESH_AFTER_DAYS, company_list_age
        from core.portals import load_my_links, merged_portal_rows, my_link_problems

        portals = merged_portal_rows(s)
        if portals:
            how = [r.get("How the agent reads it", "") for r in portals]
            kinds: dict[str, int] = {}
            for r in portals:
                if r.get("How the agent reads it") == "job feed" and r.get("Agent feed"):
                    k = r["Agent feed"].split(":", 1)[0]
                    kinds[k] = kinds.get(k, 0) + 1
            console.print(
                f"  Daily company list: {len(portals)} companies; "
                f"{how.count('job feed')} read through their job system, {how.count('careers page')} careers pages "
                f"read directly, {sum(1 for h in how if h.startswith('not'))} not readable"
                + ("" if "careers_pages" in s.enabled_collectors else
                   " [yellow](careers_pages not in ENABLED_COLLECTORS)[/yellow]"))
            console.print("  Job systems:        " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items(), key=lambda x: -x[1])))
            if "other_systems" not in s.enabled_collectors and any(k not in ("workday", "greenhouse", "lever", "ashby", "smartrecruiters") for k in kinds):
                console.print("  [yellow]![/yellow] other_systems is not in ENABLED_COLLECTORS, so Oracle, SuccessFactors, "
                              "Phenom and similar boards are skipped")
            mine = load_my_links(s.my_careers_links_file)
            console.print(f"  Your careers links: {len(mine)} in {s.my_careers_links_file.name}"
                          + ("" if s.my_careers_links_file.exists() else " (file not created yet)"))
            for p in my_link_problems(s):
                console.print(f"  [yellow]![/yellow] your link ignored: {p}")
            age = company_list_age(s)
            if age is not None:
                note = (f" [yellow](older than {REFRESH_AFTER_DAYS} days: run `jobhunt refresh-companies`)[/yellow]"
                        if age >= REFRESH_AFTER_DAYS else "")
                console.print(f"  Company list built: {age} day(s) ago{note}")
        else:
            console.print(f"  [yellow]![/yellow] daily company list not found at {s.company_portals_file}")
        console.print(f"  Employer feeds searched today: {len(due)}")
    else:
        console.print(f"  [yellow]![/yellow] priority employer list not found at {s.priority_employers_file}")

    engine = Engine(s)
    if engine.bank is not None:
        n = len(engine.bank.variants)
        unresolved = [c for c in engine.bank.conflicts if "UNRESOLVED" in c.get("status", "")]
        console.print(f"  [green]ok[/green] fact bank loaded, {n} resume variants")
        if unresolved:
            console.print(
                f"  [yellow]![/yellow] {len(unresolved)} unresolved resume conflict(s), "
                f"run `jobhunt conflicts`"
            )
    else:
        console.print(f"  [yellow]![/yellow] no fact bank at {s.resume_facts}")

    missing = [
        v.get("file") for v in (engine.bank.variants.values() if engine.bank else [])
        if v.get("file") and not (s.resume_dir / v["file"]).exists()
    ]
    if missing:
        console.print(
            f"  [red]![/red] {len(missing)} resume PDF(s) missing from {s.resume_dir}: {', '.join(missing)}"
        )
    elif engine.bank is not None:
        console.print(f"  [green]ok[/green] all {len(engine.bank.variants)} resume PDFs present in {s.resume_dir}")
    console.print(
        f"  Thresholds:         apply>={s.apply_threshold} "
        f"later>={s.later_threshold} watch>={s.watch_threshold}"
    )
    console.print(f"  LLM band:           {s.llm_band_low}-{s.llm_band_high}")
    console.print()

    llm = Ollama(s)
    status = llm.status()
    if not status["enabled"]:
        console.print("  [dim]LLM disabled in config, running rules only[/dim]")
    else:
        key_state = "[green]set[/green]" if status["key_set"] else "[yellow]NOT SET[/yellow]"
        console.print(f"  NVIDIA NIM key:     {key_state}  ({status['url']})")
        console.print(f"  Fast tier:          {', '.join(status['fast_models']) or 'none'}")
        console.print(f"  Deep tier:          {', '.join(status['deep_models']) or 'none'}")
        console.print(
            f"  LLM budget:         {status['max_calls']} call(s) per run; "
            f"cache {'on' if s.llm_cache_enabled else 'off'} at {status['cache_path']}"
        )
        if not status["key_set"]:
            console.print(
                "  [yellow]![/yellow] set NVIDIA_API_KEY in .env for scoring, extraction, "
                "drafting and review; without it the agent uses rules only"
            )

    console.print()
    console.print("  Runs:               started by you (`jobhunt run`) when online; no scheduled task")
    from core.runtime import TargetHealth

    att = TargetHealth(s.data_dir / "source_health.json").attention()
    if att:
        console.print(f"  [yellow]![/yellow] {len(att)} company boards or pages keep failing or stay empty: `jobhunt health`")
    if (s.data_dir / "run_checkpoint.jsonl").exists():
        console.print("  [yellow]![/yellow] the last run was cut off; the next run resumes it (or use `jobhunt run --fresh`)")

    console.print()
    console.print(f"  Data:    {s.data_dir}")
    console.print(f"  Reports: {s.draft_dir}  (REPORT-latest.html)")
    console.print(f"  PDFs:    {s.tailored_dir}")


def _root():
    from config import ROOT

    return ROOT


@app.command()
def probe(
    detail: bool = typer.Option(
        False, "--detail", "-d",
        help="Test every board individually and show the HTTP status for each."
    ),
) -> None:
    """Hit every enabled source once and report what came back.

    Run this first. It tells you which endpoints work from your network and
    which board slugs you typed wrong, without touching your saved data.
    """
    s = _settings()
    collectors = build(s)
    if not collectors:
        console.print("[yellow]No collectors enabled.[/yellow]")
        raise typer.Exit(1)

    if detail:
        table = Table(title="Board-by-board probe", header_style="bold")
        table.add_column("Source")
        table.add_column("Board")
        table.add_column("Jobs", justify="right")
        table.add_column("Result")

        with make_client() as client:
            for col in collectors:
                targets = col.targets()
                if not targets:
                    with console.status(f"probing {col.name}"):
                        res = col.run(client)
                    table.add_row(
                        col.name, "[dim]n/a[/dim]", str(len(res.jobs)),
                        "[green]ok[/green]" if res.ok else f"[red]{res.error[:50]}[/red]",
                    )
                    continue
                for target, count, note in col.diagnose(client):
                    good = count > 0
                    style = "green" if good else ("yellow" if "no openings" in note or "no 'analyst'" in note else "red")
                    table.add_row(
                        col.name, str(target)[:46], str(count),
                        f"[{style}]{note[:52]}[/{style}]",
                    )
        console.print(table)
        console.print(
            "[dim]404 means the slug is wrong. Paste the careers URL into .env "
            "instead of a hand-typed slug; both are accepted.[/dim]"
        )
        return

    table = Table(title="Source probe", header_style="bold")
    table.add_column("Source")
    table.add_column("Jobs", justify="right")
    table.add_column("Time", justify="right")
    table.add_column("Result")

    with make_client() as client:
        for col in collectors:
            with console.status(f"probing {col.name}"):
                res = col.run(client)
            if res.ok:
                table.add_row(
                    col.name,
                    str(len(res.jobs)),
                    f"{res.seconds:.1f}s",
                    "[green]ok[/green]" if res.jobs else "[yellow]empty[/yellow]",
                )
            else:
                table.add_row(
                    col.name, "0", f"{res.seconds:.1f}s", f"[red]{res.error[:60]}[/red]"
                )
    console.print(table)


@app.command()
def run(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Score everything but write nothing to disk."
    ),
    force: bool = typer.Option(
        False, "--force", help="Re-score every job, ignoring the freshness window."
    ),
    verbose: bool = typer.Option(False, "--verbose", "-v"),
    fresh: bool = typer.Option(
        False, "--fresh", help="Ignore the saved progress of a cut-off run and fetch everything again."
    ),
    scheduled: bool = typer.Option(
        False, "--scheduled", help="Plainer output for a scheduled task (none is installed by default)."
    ),
    review_after: bool = typer.Option(
        False, "--review", help="After the run, diagnose logs and failures with the deep model."
    ),
) -> None:
    """Fresh search across every source, verify, score, tailor, draft, report.

    Checks the internet first, keeps the PC awake while it runs, waits for a
    dropped connection to come back, and resumes a run that was cut off
    earlier today (unless --fresh)."""
    s = _settings(dry_run=dry_run, verbose=verbose)
    from core.lock import RunLock
    from core.runtime import keep_awake, online

    if not online():
        console.print("[red]No internet connection.[/red] The agent reads company job systems and careers pages "
                      "online, so nothing was started. Connect and run it again.")
        raise typer.Exit(4)
    lock = RunLock(s.data_dir / "run.lock")
    if not lock.acquire():
        console.print(f"[red]Another run is in progress ({lock.holder()}). Not starting a second one.[/red]")
        raise typer.Exit(3)
    try:
        with keep_awake() as awake:
            if awake:
                console.print("[dim]Keeping the PC awake until the run finishes (the screen may still turn off).[/dim]")
            code = _run(s, dry_run, force, scheduled, fresh, review_after)
    finally:
        lock.release()
    raise typer.Exit(code)


def _run(s, dry_run: bool, force: bool, scheduled: bool, fresh: bool = False,
         review_after: bool = False) -> int:
    from core.clock import ist_stamp

    console.print(f"[dim]{'Scheduled' if scheduled else 'Manual'} run started {ist_stamp()}[/dim]")

    problems = config_problems(s)
    if problems:
        console.print("[yellow]Config warnings (run `jobhunt doctor` for detail):[/yellow]")
        for p in problems[:3]:
            console.print(f"  ! {p}")
        console.print()

    console.print(
        Panel(
            Text("Job agent", style="bold") + Text("  collect, score, draft. no sending."),
            style="blue",
        )
    )
    if dry_run:
        console.print("[yellow]Dry run: nothing will be written.[/yellow]\n")

    def on_event(kind: str, message: str) -> None:
        marks = {
            "ok": "[green]+[/green]",
            "fail": "[red]x[/red]",
            "skip": "[dim]-[/dim]",
            "warn": "[yellow]![/yellow]",
            "draft": "[cyan]>[/cyan]",
            "progress": "[dim].[/dim]",
        }
        if kind == "start":
            return
        console.print(f"  {marks.get(kind, ' ')} {message}")

    engine = Engine(s, on_event=on_event)
    result = engine.run(force_rescore=force, fresh=fresh)

    console.print()
    summary = Table.grid(padding=(0, 2))
    summary.add_row("Listings discovered", str(result.collected))
    summary.add_row("New / already known", f"{result.new} / {result.duplicates}")
    summary.add_row("Filtered out (abroad, off-target, blocked)", str(result.filtered_out))
    summary.add_row("Duplicates across sources", str(result.cross_duplicates))
    summary.add_row("Verified open", str(result.verified_open))
    summary.add_row("Uncertain (vacancy not confirmed)", str(result.uncertain))
    summary.add_row("Closed / expired this run", f"{result.closed} / {result.expired}")
    summary.add_row("Tailored PDFs", str(result.pdfs_generated))
    summary.add_row("Drafts written", str(result.drafted))
    summary.add_row("Failed sources", str(sum(1 for x in result.sources if not x.ok)))
    summary.add_row("Errors and warnings", str(len(result.errors)))
    summary.add_row("Time", f"{result.seconds:.1f}s")
    console.print(Panel(summary, title="Run", border_style="blue"))

    from core.report import referral_section, split_sections

    jobs = Engine(s).all_jobs() if not dry_run else {}
    if jobs:
        new, earlier, uncertain = split_sections(jobs)
        waiting = referral_section(jobs)
        if waiting:
            console.print(f"[dim]{len(waiting)} job(s) waiting for referral; in their own section of the report.[/dim]")
        if new:
            t = Table(title="New today: verified open, apply via the link", header_style="bold")
            t.add_column("id", style="dim")
            t.add_column("score", justify="right")
            t.add_column("company")
            t.add_column("role")
            t.add_column("eligibility")
            for j in new[:15]:
                t.add_row(j.job_id[:8], str(j.score), j.company[:24], j.role[:44], j.eligibility)
            console.print(t)
        else:
            console.print("[dim]No new verified-open matches this run.[/dim]")
        if earlier:
            console.print(f"[dim]{len(earlier)} verified-open match(es) from earlier runs still waiting on you.[/dim]")
        if uncertain:
            console.print(f"[dim]{len(uncertain)} good match(es) could not be verified; listed separately in the report.[/dim]")

    for e in result.errors[:8]:
        console.print(f"  [yellow]![/yellow] {e[:160]}")
    if len(result.errors) > 8:
        console.print(f"  [dim]... {len(result.errors) - 8} more in the report[/dim]")

    if not dry_run and result.report_path:
        console.print(f"\n[bold]Report:[/bold] {result.report_html}")
        console.print(f"        {result.report_path}")
        console.print(f"[bold]PDFs:[/bold]   {s.tailored_dir}")
        console.print("[dim]Nothing has been sent or submitted. Open the links and apply yourself.[/dim]")

    if not dry_run and (review_after or s.auto_review):
        _print_review(s)

    # Exit code for the scheduler log: 0 ok, 1 when every source failed.
    if result.sources and all(not x.ok for x in result.sources):
        return 1
    return 0


def _print_review(s, propose_fix: bool = False, apply: bool = False, days: int = 7):
    from intelligence.review import review as run_review

    console.print()
    console.print("[bold]Post-run review[/bold]")
    result = run_review(s, propose_fix=propose_fix, apply=apply, days=days)
    console.print(
        f"  {len(result.snapshot.tracebacks)} traceback(s), "
        f"{len(result.snapshot.warnings)} warning pattern(s), "
        f"{len(result.snapshot.unhealthy)} unhealthy target(s)"
    )
    console.print(f"  {'deep model' if result.model_used else 'rules only (model unavailable)'}")
    console.print(f"  [bold]Review:[/bold] {result.path}")
    if result.patch_path is not None:
        console.print(f"  [cyan]Patch:[/cyan] {result.patch_path} ({result.patch_reason or 'proposed change'})")
    if result.applied:
        console.print(f"  [green]Patch applied[/green] after tests passed: {result.test_summary}")
    elif result.reverted:
        console.print(f"  [yellow]Patch reverted[/yellow] after tests failed: {result.test_summary}")
    if result.error and not result.patch_path:
        console.print(f"  [dim]No patch proposed: {result.error}[/dim]")
    return result


@app.command()
def review(
    propose_fix: bool = typer.Option(
        False, "--propose-fix", help="Ask the deep model for a patch when a Python traceback points at this repo."
    ),
    apply: bool = typer.Option(
        False, "--apply", help="Apply a proposed patch ONLY if pytest passes; a backup is kept."
    ),
    days: int = typer.Option(7, "--days", help="How many days of source stats to inspect."),
) -> None:
    """Diagnose the last run. Optionally propose (and with --apply, test) a fix."""
    s = _settings()
    s.ensure_dirs()
    result = _print_review(s, propose_fix=propose_fix, apply=apply, days=days)
    if result.reverted:
        raise typer.Exit(1)
    if apply and result.patch_path is not None and not result.applied:
        raise typer.Exit(1)


@app.command("export")
def export_xlsx(
    output: str = typer.Option("", "--out", "-o", help="Where to write the .xlsx"),
    include_skipped: bool = typer.Option(
        False, "--all", help="Include SKIP jobs too (off by default, they are noise)."
    ),
) -> None:
    """Write an Excel file where the company name is a clickable link.

    jobs.csv already holds the full URL, but Excel treats a URL from a CSV as
    plain text. This produces real hyperlinks, plus filters and colour coding.
    """
    from pathlib import Path as _P

    s = _settings()
    jobs = Engine(s).all_jobs()
    if not jobs:
        console.print("[dim]Nothing recorded yet. Run `jobhunt run` first.[/dim]")
        raise typer.Exit(1)

    dest = _P(output) if output else (s.data_dir / "jobs.xlsx")
    try:
        from storage.excel import export as write_xlsx

        path = write_xlsx(jobs, dest, include_skipped=include_skipped)
    except ImportError:
        console.print(
            "[yellow]openpyxl is not installed.[/yellow] Add it with:\n"
            "  .venv\\Scripts\\python.exe -m pip install openpyxl   (Windows)\n"
            "  .venv/bin/python -m pip install openpyxl             (mac/Linux)"
        )
        raise typer.Exit(1)

    shown = sum(1 for j in jobs.values() if include_skipped or j.decision != "SKIP")
    console.print(f"[green]Wrote {shown} rows to {path}[/green]")
    console.print("[dim]Company names are clickable. Contacts open your mail client.[/dim]")


@app.command()
def verify(
    all_candidates: bool = typer.Option(False, "--all", help="Check WATCH/unread postings too, not only report matches."),
    budget: int = typer.Option(500, "--budget", help="Maximum network verification requests."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Check links without saving or rewriting reports."),
) -> None:
    """Verify stored jobs directly against their career-site links and update the report."""
    s = _settings(dry_run=dry_run)

    def on_event(kind: str, message: str) -> None:
        console.print(f"  {message}")

    vstats, result = Engine(s, on_event=on_event).verify_existing(
        report_only=not all_candidates, budget=budget, ignore_cooldown=True,
    )
    if vstats is None:
        console.print("[dim]Nothing recorded yet. Run `jobhunt run` first.[/dim]")
        raise typer.Exit(1)
    console.print(
        f"[green]Checked {vstats.checked} job(s) ({vstats.network_calls} network calls):[/green] "
        f"{vstats.open} open, {vstats.closed} closed, {vstats.expired} expired, {vstats.uncertain} uncertain"
    )
    if result.report_html:
        console.print(f"Updated report: {result.report_html}")


@app.command()
def report(
    html_: bool = typer.Option(False, "--html", help="Open the HTML report in your browser."),
) -> None:
    """Show the latest daily report (new verified-open matches first)."""
    s = _settings()
    md = s.draft_dir / "REPORT-latest.md"
    page = s.draft_dir / "REPORT-latest.html"
    if html_ and page.exists():
        track()
        return
    if not md.exists():
        console.print("[dim]No report yet. Run `jobhunt run` or the LinkedIn extension first.[/dim]")
        raise typer.Exit(1)
    console.print(md.read_text(encoding="utf-8"))


@app.command()
def track() -> None:
    """Open the HTML report and save your status ticks (Applied, Referral,
    Not interested, Not checked yet) to the job record while this window is open."""
    import webbrowser

    from core.marks import CHOICES, HOST, PORT, make_server

    s = _settings()
    page = s.draft_dir / "REPORT-latest.html"
    if not page.exists():
        console.print("[dim]No report yet. Run `jobhunt run` first.[/dim]")
        raise typer.Exit(1)

    def said(answer: dict, choice: str) -> None:
        console.print(f"  {answer['company']} / {answer['role']} -> {CHOICES.get(choice, choice)}")

    try:
        server = make_server(s, on_tick=said)
    except OSError:
        # Port taken: most likely another `track` window is already open.
        webbrowser.open(page.resolve().as_uri())
        console.print(f"[yellow]Port {PORT} is in use, probably by another `jobhunt track` window; "
                      f"your ticks go there. Opened {page}[/yellow]")
        return
    webbrowser.open(page.resolve().as_uri())
    console.print(Panel(
        f"Opened {page}\nTick a status for any job; each tick is saved to data/jobs.csv.\n"
        f"Keep this window open while you tick, then close it (or press Ctrl+C).\n"
        f"Only this computer can reach the helper ({HOST}:{PORT}).",
        title="Saving your ticks",
    ))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        console.print("Stopped. Ticks made from now on stay in the browser until you run this again.")


def _resume_record(job) -> dict:
    """The saved record of a job's tailored PDF, if there is one."""
    import json as _json

    path = Path(job.tailored_resume or "")
    if not job.tailored_resume or not path.exists():
        return {}
    rec_path = path.parent / "records" / f"{path.stem}.json"
    try:
        return _json.loads(rec_path.read_text(encoding="utf-8")) if rec_path.exists() else {}
    except Exception:  # noqa: BLE001
        return {}


@app.command()
def resume(
    job_id: str = typer.Argument("", help="Job id, or blank for all APPLY jobs"),
    build: bool = typer.Option(False, "--build", help="Also write the tailored one-page PDF (needs one job id)"),
) -> None:
    """Show which resume to send, what goes on the page, and why."""
    s = _settings()
    engine = Engine(s)
    if engine.bank is None:
        console.print(f"[red]No fact bank loaded from {s.resume_facts}[/red]")
        raise typer.Exit(1)

    jobs = engine.all_jobs()
    if job_id:
        rows = [j for j in jobs.values() if j.job_id.startswith(job_id)]
    else:
        rows = [j for j in jobs.values() if j.decision == Decision.APPLY.value]
    rows.sort(key=lambda j: -j.score)

    if not rows:
        console.print("[dim]Nothing to recommend for.[/dim]")
        return

    from resume.picker import pick as pick_resume

    if job_id and len(rows) == 1:
        _resume_detail(engine, s, rows[0], build, jobs)
        return
    if build:
        console.print("[yellow]--build needs one job id.[/yellow]")

    table = Table(header_style="bold")
    table.add_column("id", style="dim")
    table.add_column("company")
    table.add_column("role")
    table.add_column("send")
    table.add_column("score")
    table.add_column("confidence")
    table.add_column("reads as")
    table.add_column("gaps (not on your resumes)")
    table.add_column("tailored PDF")

    for j in rows[:40]:
        rec = pick_resume(j, engine.bank, s.resume_dir)
        record = _resume_record(j)
        pdf = (f"{record.get('page_count')} page, {record.get('format_checks')}" if record
               else ("yes" if j.tailored_resume else "-"))
        table.add_row(
            j.job_id[:8], j.company[:20], j.role[:30],
            rec.variant, f"{rec.score:.0f}", rec.confidence, ", ".join(rec.families) or "unclear",
            ", ".join(rec.gaps[:4]), pdf,
        )
    console.print(table)
    console.print("[dim]`jobhunt resume <id>` for one job in detail (content chosen, requirements, PDF checks).[/dim]")


def _resume_detail(engine, s, job, build: bool, jobs: dict) -> None:
    from resume.compose import compose
    from resume.picker import pick as pick_resume

    rec = pick_resume(job, engine.bank, s.resume_dir)
    req = rec.requirements
    console.print(Panel(f"{job.role} at {job.company}\n{job.job_url}", title=f"job {job.job_id[:8]}"))
    console.print(f"[bold]Source resume:[/bold] {rec.variant} ({rec.file}), {rec.score}/100, {rec.confidence}")
    console.print(f"  {rec.why}")
    console.print("  all six: " + ", ".join(f"{v.variant} {v.total}" for v in rec.scores))
    console.print(f"[bold]Posting asks for:[/bold] duties: {', '.join(req.responsibilities) or 'none detected'}")
    console.print(f"  skills you have: {', '.join(req.skills_supported) or 'none named'}")
    console.print(f"  [red]missing (never added):[/red] {', '.join(req.skills_missing) or 'none'}")

    lib = engine.content_library()
    if lib is None:
        console.print("[yellow]Content library not available; the classic engine (your own sentences) is used.[/yellow]")
    else:
        comp = compose(job, req, lib)
        console.print("[bold]Best content for this posting[/bold] (score /100):")
        if comp.summary:
            console.print(f"  summary {comp.summary.cand.id} ({comp.summary.total}): {comp.summary.cand.text}")
        for x in comp.experience:
            console.print(f"  experience {x.cand.id} ({x.total}): {x.cand.text}")
        for name, items in comp.projects:
            for x in items:
                console.print(f"  {name} {x.cand.id} ({x.total}): {x.cand.text}")
        if comp.skills:
            console.print(f"  skills {comp.skills.cand.id} ({comp.skills.total}): {comp.skills.cand.family}")
        console.print(f"[bold]Requirements shown on the page:[/bold] {', '.join(comp.covered + comp.skills_shown) or 'none'}")
        if comp.uncovered:
            console.print(f"  not shown: {', '.join(comp.uncovered)}")
        console.print(f"[bold]Posting keywords used:[/bold] {', '.join(comp.keywords[:20]) or 'none'}")

    if build:
        from resume.tailor import ResumeBuildError, tailor, write as write_resume

        try:
            llm = engine.llm if (lib is not None and engine.llm.available()) else None
            doc = tailor(job, engine.bank, rec, library=lib, llm=llm)
            path = write_resume(job, doc, s.tailored_dir, rec=rec, bank=engine.bank)
            job.tailored_resume = str(path)
            job.resume_variant, job.resume_file = rec.variant, rec.file
            job.touch()
            engine.csv.save(jobs)
        except ResumeBuildError as exc:
            console.print(f"[red]No PDF written: {exc}[/red]")
            return
    record = _resume_record(job)
    if record:
        console.print(f"[bold]Tailored PDF:[/bold] {record.get('output')}")
        console.print(f"  {record.get('page_count')} page, checks: {record.get('format_checks')}, "
                      f"engine: {record.get('content_engine', 'classic')}, generated {record.get('generated_at')}")
        new = record.get("new_candidates") or []
        console.print(f"  new lines written for this job: {len([n for n in new if isinstance(n, dict) and n.get('status') == 'approved']) or 'none'}"
                      + (f" ({new[0]})" if new and isinstance(new[0], str) else ""))
    elif job.tailored_resume and Path(job.tailored_resume).exists():
        console.print(f"[yellow]Old-format PDF from the previous renderer: {job.tailored_resume}[/yellow]")
        console.print("[dim]It is replaced on the next run, "
                      "or now with `jobhunt resume <id> --build`.[/dim]")
    else:
        console.print("[dim]No tailored PDF yet. `jobhunt resume <id> --build` writes one.[/dim]")


@app.command()
def library(
    rebuild: bool = typer.Option(False, "--rebuild", help="Re-validate every candidate and save the library"),
    show: str = typer.Option("", "--show", help="A category (e.g. summary, experience:ab_test) or a candidate id"),
    generate: str = typer.Option("", "--generate", help="Ask the local model for more: experience:<family> or project:<name>"),
    count: int = typer.Option(5, "--count", help="How many to ask for with --generate"),
) -> None:
    """The resume content library: counts per section, evidence gaps, and every candidate."""
    from resume import library as content_library

    s = _settings()
    engine = Engine(s)
    if engine.bank is None:
        console.print(f"[red]No fact bank loaded from {s.resume_facts}[/red]")
        raise typer.Exit(1)
    lib = content_library.build(engine.bank, s.resume_facts) if rebuild else engine.content_library()
    if lib is None:
        console.print("[red]No content library (resume/content/authored is missing).[/red]")
        raise typer.Exit(1)

    if generate:
        from resume.generate import generate_batch

        try:
            added = generate_batch(lib, engine.bank, engine.llm, generate, count)
        except (RuntimeError, ValueError) as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)
        for c in added:
            style = "green" if c.approved else "red"
            console.print(f"[{style}]{c.status}[/{style}] {c.text}")
            for e in c.errors[:3]:
                console.print(f"    {e}")
        return

    if show:
        c = lib.by_id(show)
        if c is not None:
            console.print(Panel(c.as_text(), title=f"{c.id} [{c.status}]"))
            console.print(f"section {c.category}, angle '{c.angle}', for {', '.join(c.job_families)}")
            console.print(f"method {c.generation_method} ({c.model}), validated {c.validated_at} ({c.validator_version})")
            console.print(f"scores {c.scores}; tools {', '.join(c.tools) or '-'}; numbers {', '.join(c.metrics) or '-'}")
            console.print(f"source resumes {', '.join(c.source_resumes)}; facts {', '.join(c.fact_refs)}")
            for a in c.evidence:
                atom = lib.atoms.get(a)
                console.print(f"  evidence {a}: {atom.statement if atom else '?'}")
            for e in c.errors:
                console.print(f"  [red]{e}[/red]")
            return
        rows = [c for c in lib.candidates if c.category == show or c.section == show]
        for c in sorted(rows, key=lambda c: (c.status != "approved", -c.quality)):
            style = {"approved": "green", "duplicate": "yellow"}.get(c.status, "red")
            console.print(f"[{style}]{c.id}[/{style}] ({c.quality:.2f}) {c.as_text()[:160]}")
        return

    table = Table(header_style="bold", title=f"Resume content library ({lib.path})")
    for col in ("category", "approved", "near-duplicates", "rejected", "target", "evidence gap"):
        table.add_column(col)
    gaps = content_library.evidence_gaps(lib)
    for cat, row in lib.counts().items():
        table.add_row(cat, str(row.get("approved", 0)), str(row.get("duplicate", 0)), str(row.get("rejected", 0)),
                      str(content_library.TARGET_PER_CATEGORY), gaps.get(cat, "")[:70])
    console.print(table)
    console.print(f"[dim]built {lib.built_at}, facts fingerprint {lib.fingerprint}. "
                  "`jobhunt library --show <category or id>` lists or explains candidates.[/dim]")


@app.command()
def conflicts() -> None:
    """List contradictions between your resumes that you need to resolve."""
    s = _settings()
    engine = Engine(s)
    if engine.bank is None:
        console.print(f"[red]No fact bank loaded from {s.resume_facts}[/red]")
        raise typer.Exit(1)

    items = engine.bank.conflicts
    if not items:
        console.print("[green]No recorded conflicts.[/green]")
        return

    for c in items:
        sev = c.get("severity", "")
        style = {"high": "red", "medium": "yellow"}.get(sev, "dim")
        console.print(Panel(c.get("field", ""), style=style))
        for key in ("version_a", "seen_in_a", "version_b", "seen_in_b", "status"):
            if c.get(key):
                console.print(f"  {key.replace('_', ' ')}: {c[key]}")
        console.print()


@app.command("list")
def list_jobs(
    decision: str = typer.Option(
        "APPLY", "--decision", "-d", help="APPLY, APPLY_LATER, WATCH, SKIP or ALL"
    ),
    limit: int = typer.Option(30, "--limit", "-n"),
) -> None:
    """Show what is in the record, best first."""
    s = _settings()
    jobs = Engine(s).all_jobs()
    rows = [
        j
        for j in jobs.values()
        if decision.upper() == "ALL" or j.decision == decision.upper()
    ]
    rows.sort(key=lambda j: -j.score)
    rows = rows[:limit]

    if not rows:
        console.print(f"[dim]Nothing with decision {decision.upper()}.[/dim]")
        return

    table = Table(header_style="bold", show_lines=False)
    table.add_column("id", style="dim", no_wrap=True)
    table.add_column("score", justify="right")
    table.add_column("company")
    table.add_column("role")
    table.add_column("location")
    table.add_column("src", style="dim")
    table.add_column("decision")

    for j in rows:
        table.add_row(
            j.job_id[:8],
            str(j.score),
            j.company[:22],
            j.role[:38],
            (j.location or "-")[:20],
            j.source[:10],
            Text(j.decision, style=DECISION_STYLE.get(j.decision, "")),
        )
    console.print(table)
    console.print(f"[dim]{len(rows)} shown. `jobhunt show <id>` for detail.[/dim]")


@app.command()
def show(job_id: str) -> None:
    """Full detail for one job, including why it scored what it did."""
    s = _settings()
    jobs = Engine(s).all_jobs()
    match = next((j for j in jobs.values() if j.job_id.startswith(job_id)), None)
    if match is None:
        console.print(f"[red]No job starting with {job_id}[/red]")
        raise typer.Exit(1)

    console.print(Panel(f"{match.company} - {match.role}", style="bold"))
    grid = Table.grid(padding=(0, 2))
    grid.add_row("Score", f"{match.score} (rules {match.rule_score}, llm {match.llm_score or '-'})")
    grid.add_row("Decision", Text(match.decision, style=DECISION_STYLE.get(match.decision, "")))
    grid.add_row("Location", match.location or "not stated")
    grid.add_row("Remote", "yes" if match.remote else "no")
    grid.add_row("Source", match.source)
    grid.add_row("Posted", match.posted_at or "unknown")
    grid.add_row("Contact", match.contact_email or "none found")
    grid.add_row("URL", match.job_url)
    grid.add_row("Status", match.status)
    if match.resume_variant:
        grid.add_row("Send resume", f"{match.resume_variant} ({match.resume_file})")
        grid.add_row("Resume choice", match.resume_why)
    if match.tailored_resume:
        grid.add_row("Tailored", match.tailored_resume)
    if match.notes:
        grid.add_row("Notes", match.notes)
    if match.draft_path:
        grid.add_row("Draft", match.draft_path)
    console.print(grid)

    console.print(Panel(match.reason or "no reason recorded", title="Why", border_style="dim"))
    if match.matched_skills:
        console.print(f"[green]Matched:[/green] {match.matched_skills}")
    if match.missing_skills:
        console.print(f"[yellow]Missing:[/yellow] {match.missing_skills}")
    console.print(
        Panel((match.description or "")[:1500] or "no description", title="Posting", border_style="dim")
    )


@app.command()
def drafts() -> None:
    """List drafts written but not yet marked as sent."""
    s = _settings()
    jobs = Engine(s).all_jobs()
    pending = [
        j for j in jobs.values()
        if j.status == JobStatus.DRAFTED.value and j.draft_path
    ]
    pending.sort(key=lambda j: -j.score)

    if not pending:
        console.print("[dim]No drafts waiting.[/dim]")
        return

    table = Table(title="Waiting on you", header_style="bold")
    table.add_column("id", style="dim")
    table.add_column("score", justify="right")
    table.add_column("company")
    table.add_column("contact")
    table.add_column("file")

    for j in pending:
        from pathlib import Path

        table.add_row(
            j.job_id[:8],
            str(j.score),
            j.company[:22],
            j.contact_email or "[dim]form[/dim]",
            Path(j.draft_path).name,
        )
    console.print(table)
    console.print(f"[dim]Open them in {s.draft_dir}. Mark one sent with `jobhunt mark <id>`.[/dim]")


@app.command()
def mark(
    job_id: str,
    status: str = typer.Option(
        "APPLIED", "--status",
        help="APPLIED, REFERRAL, NOT_RELEVANT, REJECTED, SENT (email sent), ARCHIVED, or SCORED to undo",
    ),
    note: str = typer.Option("", "--note", help="Anything you want to remember."),
) -> None:
    """Record what you did with a job. It stops appearing in the report after this."""
    s = _settings()
    engine = Engine(s)
    jobs = engine.all_jobs()
    match = next((j for j in jobs.values() if j.job_id.startswith(job_id)), None)
    if match is None:
        console.print(f"[red]No job starting with {job_id}[/red]")
        raise typer.Exit(1)

    try:
        match.status = JobStatus(status.upper()).value
    except ValueError:
        console.print(f"[red]Unknown status {status}[/red]")
        raise typer.Exit(1)
    if note:
        match.notes = (match.notes + " | " + note).strip(" |")
    match.touch()
    engine.csv.save(jobs)
    from core.marks import record

    record(s.data_dir, match.job_id, match.status, "jobhunt mark")  # survives a run going on now
    console.print(f"[green]{match.company} / {match.role} -> {match.status}[/green]")
    try:
        from applying.forms import APPLIED, ApplicationLog, report_data
        from core.report import refresh_applied

        log = ApplicationLog(s.data_dir / "applications.jsonl")
        if match.status == "APPLIED":
            log.add(match, APPLIED, how="by hand (jobhunt mark)")
        refresh_applied(s.draft_dir, report_data(jobs, log))
    except Exception as exc:  # noqa: BLE001
        console.print(f"[dim]Applied tab not refreshed: {exc}[/dim]")


def _cover_note(job) -> str:
    """The note from the job's draft, without an email subject line."""
    from core.report import _draft_text

    text = _draft_text(job)
    if text.startswith("Subject:"):
        text = text.split("\n\n", 1)[1] if "\n\n" in text else ""
    return text.strip()


def _resume_for(s, job) -> str:
    """The checked tailored PDF, else the recommended resume from your own six."""
    from core.report import validated_resume

    path = validated_resume(job)
    if path:
        return str(Path(path).resolve())
    if job.resume_file and (s.resume_dir / job.resume_file).exists():
        return str((s.resume_dir / job.resume_file).resolve())
    return ""


def _build_tailored(engine, s, job, jobs) -> str:
    """Write the job's tailored one-page PDF now (same builder and checks as
    `jobhunt resume <id> --build`). Returns the PDF path, or '' with the reason printed."""
    from core.report import validated_resume
    from resume.picker import pick as pick_resume
    from resume.tailor import tailor, write as write_resume

    if engine.bank is None:
        return ""
    try:
        rec = pick_resume(job, engine.bank, s.resume_dir)
        lib = engine.content_library()
        llm = engine.llm if (lib is not None and engine.llm.available()) else None
        doc = tailor(job, engine.bank, rec, library=lib, llm=llm)
        path = write_resume(job, doc, s.tailored_dir, rec=rec, bank=engine.bank)
    except Exception as exc:  # noqa: BLE001  (ResumeBuildError or a LaTeX failure)
        console.print(f"  [yellow]Tailored PDF not built ({exc}); using your own resume instead.[/yellow]")
        return ""
    job.tailored_resume = str(path)
    job.resume_variant, job.resume_file = rec.variant, rec.file
    job.touch()
    engine.csv.save(jobs)
    return str(Path(path).resolve()) if validated_resume(job) else ""


@app.command("apply")
def apply_cmd(
    job_id: str = typer.Argument("", help="One job id from the report, or blank for the whole queue"),
    limit: int = typer.Option(10, "--limit", help="At most this many forms in one session"),
    list_only: bool = typer.Option(False, "--list", help="Show the queue and past results; open no browser"),
    retry: bool = typer.Option(False, "--retry", help="Include jobs that could not be applied to before"),
    wait: int = typer.Option(20, "--wait", help="Minutes to wait for you to click Submit on each form"),
    no_build: bool = typer.Option(False, "--no-build", help="Do not build missing tailored PDFs; use your own resume"),
) -> None:
    """Fill application forms (Greenhouse, Lever, Ashby) in an Edge window. You click Submit."""
    from applying.forms import APPLIED, ApplicationLog, Profile, queue, report_data, site_of
    from core.clock import ist_stamp
    from core.lock import RunLock
    from core.report import refresh_applied

    s = _settings()
    s.ensure_dirs()
    engine = Engine(s)
    jobs = engine.all_jobs()
    log = ApplicationLog(s.data_dir / "applications.jsonl")
    answers = s.data_dir / "apply_answers.json"
    profile = Profile.load(s.resume_facts, answers)
    todo = queue(jobs, log, only=job_id, retry=retry)

    if job_id and not todo:
        match = next((j for j in jobs.values() if j.job_id.startswith(job_id)), None)
        if match is None:
            console.print(f"[red]No job starting with {job_id}[/red]")
        elif not site_of(match.job_url):
            console.print(f"[yellow]{match.company}: the form is not on Greenhouse, Lever, Ashby or SmartRecruiters. "
                          f"Apply by hand: {match.job_url}[/yellow]")
        else:
            console.print(f"[yellow]{match.company}: already marked {match.status}.[/yellow]")
        raise typer.Exit(1)

    if list_only:
        data = report_data(jobs, log)
        table = Table(title=f"Apply queue ({len(todo)})", header_style="bold")
        for col in ("id", "score", "company", "role", "site", "eligibility", "resume"):
            table.add_column(col)
        for j in todo:
            res = _resume_for(s, j)
            table.add_row(j.job_id[:8], str(j.score), j.company[:24], j.role[:40], site_of(j.job_url), j.eligibility,
                          "tailored" if "tailored-resumes" in res else ("built when you apply" if res else "[red]none[/red]"))
        console.print(table)
        console.print("So far: " + ", ".join(f"{k.replace('_', ' ')} {len(data[k])}"
                                             for k in ("applied", "needs_you", "couldnt", "not_finished")))
        console.print(f"[dim]Your own answers for other questions: {answers}[/dim]")
        return

    if not todo:
        console.print("[dim]Nothing in the apply queue. It holds verified-open matches on Greenhouse, Lever and Ashby "
                      "that you have not acted on. SmartRecruiters jobs are left for you to apply by hand.[/dim]")
        return
    try:
        from applying.browser import ApplySession
    except ImportError:
        console.print("[red]Playwright is not installed in .venv. Run: .\\.venv\\Scripts\\python.exe -m pip install "
                      "playwright[/red]")
        raise typer.Exit(1)

    lock = RunLock(s.data_dir / "run.lock")
    if not lock.acquire():
        console.print(f"[red]A run is in progress ({lock.holder()}). Apply after it finishes.[/red]")
        raise typer.Exit(1)

    batch = todo[:limit]
    console.print(Panel(
        f"{len(batch)} form(s) this session ({len(todo)} in the queue).\n"
        "Each opens in its own Edge window, separate from your normal browser. The agent uploads the resume and "
        "types answers only from resume/facts.json and data/apply_answers.json.\n"
        "[bold]You check the form and click Submit yourself.[/bold] The agent never clicks it.",
        title="Assisted apply", border_style="cyan"))
    counts = {k: 0 for k in ("applied", "needs_you", "couldnt", "not_finished")}
    session = None
    current = None
    try:
        session = ApplySession(profile, console.print, wait_minutes=wait)
        for i, j in enumerate(batch, 1):
            console.print(f"\n[bold][{i}/{len(batch)}] {j.company}: {j.role}[/bold]  "
                          f"({site_of(j.job_url)}, score {j.score}, {j.eligibility})")
            console.print(f"  {j.job_url}")
            if j.eligibility_notes:
                console.print(f"  [dim]Eligibility: {j.eligibility_notes}[/dim]")
            resume = _resume_for(s, j)
            if "tailored-resumes" not in resume and not no_build:
                console.print("  Building the tailored one-page PDF for this job...")
                resume = _build_tailored(engine, s, j, jobs) or resume
            if not resume:
                console.print(f"  [yellow]No resume PDF for this job yet; skipped. Build one with "
                              f"`.\\jobhunt.bat resume {j.job_id[:8]} --build`.[/yellow]")
                continue
            console.print(f"  Resume: {Path(resume).name}")
            current = j
            att = session.run(j, resume, _cover_note(j))
            current = None
            log.add(j, att.result, att.reason, unanswered=att.unanswered, filled=att.filled, resume=resume)
            counts[att.result] += 1
            if att.result == APPLIED:
                j.status = "APPLIED"
                j.notes = (j.notes + f" | applied: agent-filled form, you submitted, {ist_stamp()}").strip(" |")
                j.touch()
                engine.csv.save(jobs)
                try:
                    engine.db.rebuild(jobs)
                except Exception:  # noqa: BLE001
                    pass
                console.print("  [green]Applied: the site confirmed it. Marked APPLIED.[/green]")
            else:
                label = {"needs_you": "Needs you", "couldnt": "Couldn't apply", "not_finished": "Not finished"}
                console.print(f"  [yellow]{label[att.result]}: {att.reason}[/yellow]")
            refresh_applied(s.draft_dir, report_data(jobs, log))
            if att.stop or not session.alive:
                break
    except KeyboardInterrupt:
        if current is not None:
            log.add(current, "not_finished", "stopped with Ctrl+C")
            counts["not_finished"] += 1
        console.print("\n[dim]Stopped.[/dim]")
    finally:
        if session is not None:
            session.close()
        lock.release()
        refresh_applied(s.draft_dir, report_data(jobs, log))
    console.print(
        f"\nThis session: applied {counts['applied']}, needs you {counts['needs_you']}, "
        f"couldn't apply {counts['couldnt']}, not finished {counts['not_finished']}. "
        f"See the Applied tab in {s.draft_dir / 'REPORT-latest.html'}."
    )


@app.command()
def stats() -> None:
    """Where your matches come from, and how the scoring is distributed."""
    from collections import Counter

    s = _settings()
    jobs = Engine(s).all_jobs()
    if not jobs:
        console.print("[dim]Nothing recorded yet. Run `jobhunt run` first.[/dim]")
        return

    values = list(jobs.values())
    by_source = Counter(j.source for j in values)
    by_decision = Counter(j.decision for j in values)
    applies = [j for j in values if j.decision == Decision.APPLY.value]
    by_company = Counter(j.company for j in applies)

    t1 = Table(title="By source", header_style="bold")
    t1.add_column("source")
    t1.add_column("jobs", justify="right")
    t1.add_column("apply", justify="right")
    t1.add_column("hit rate", justify="right")
    for src, n in by_source.most_common():
        hits = sum(1 for j in applies if j.source == src)
        t1.add_row(src, str(n), str(hits), f"{(hits / n * 100):.0f}%" if n else "-")
    console.print(t1)

    t2 = Table(title="Decisions", header_style="bold")
    t2.add_column("decision")
    t2.add_column("count", justify="right")
    for name in ("APPLY", "APPLY_LATER", "WATCH", "SKIP"):
        t2.add_row(Text(name, style=DECISION_STYLE.get(name, "")), str(by_decision.get(name, 0)))
    console.print(t2)

    if by_company:
        t3 = Table(title="Companies worth applying to", header_style="bold")
        t3.add_column("company")
        t3.add_column("openings", justify="right")
        for comp, n in by_company.most_common(15):
            t3.add_row(comp[:30], str(n))
        console.print(t3)

    scores = [j.score for j in values if j.score]
    if scores:
        console.print(
            f"\n[dim]Average score {sum(scores) / len(scores):.0f}, "
            f"best {max(scores)}, {len(values)} jobs tracked.[/dim]"
        )

    from core.source_stats import SourceStats

    rows = SourceStats(s.data_dir / "source_stats.json").summary(days=30)
    if rows:
        t4 = Table(title="Source yield, last 30 run-days", header_style="bold")
        for col in ("source", "runs", "failures", "listings", "relevant", "verified open", "relevant %"):
            t4.add_column(col, justify="right" if col != "source" else "left")
        for r in rows:
            t4.add_row(r["source"], str(r["runs"]), str(r["failures"]), str(r["collected"]),
                       str(r["relevant"]), str(r["open"]), f"{r['relevant_rate']}")
        console.print(t4)
        console.print("[dim]Drop boards and queries that stay at 0 relevant for weeks.[/dim]")

    acted = Counter(j.status for j in values if j.acted)
    if acted:
        console.print("[dim]Your decisions: " + ", ".join(f"{k} {v}" for k, v in acted.items()) + "[/dim]")


@app.command("reset-sources")
def reset_sources() -> None:
    """Clear the circuit breakers so broken sources get tried again."""
    s = _settings()
    state = State.load(s.state_path)
    if not state.source_failures:
        console.print("[dim]No sources are tripped.[/dim]")
        return
    names = ", ".join(state.source_failures)
    state.source_failures = {}
    state.save()
    console.print(f"[green]Reset: {names}[/green]")


@app.command()
def sources() -> None:
    """List every collector this build knows about."""
    for name in available():
        console.print(f"  {name}")


@app.command()
def employers(
    top: int = typer.Option(30, "--top", help="How many employers to show"),
    awaiting: bool = typer.Option(False, "--awaiting", help="Show employers still awaiting verification"),
    tier: int = typer.Option(0, "--tier", help="Show only Tier 1, 2 or 3"),
    today: bool = typer.Option(False, "--today", help="Show only the employer feeds the next run will search"),
    discovered: bool = typer.Option(False, "--discovered", help="Show employers seen in runs that are not on the list yet"),
    reference: bool = typer.Option(False, "--reference", help="Show the reference companies from your job-market sheets"),
    with_feed: bool = typer.Option(False, "--with-feed", help="With --reference: only companies the agent searches daily"),
    portals: bool = typer.Option(False, "--portals", help="Show the daily company list: name and careers portal"),
) -> None:
    """The priority employer list: ranks, evidence and feed rotation. Reads files only."""
    import csv
    from datetime import date

    from core.employers import EmployerList

    s = _settings()
    if portals:
        from core.employers import load_portal_rows

        rows = load_portal_rows(s.company_portals_file)
        if not rows:
            console.print(f"[red]No company list at {s.company_portals_file}[/red]. Build it with: "
                          ".venv\\Scripts\\python.exe tools\\build_company_portals.py")
            raise typer.Exit(1)
        t = Table(title=f"Daily company list ({len(rows)} companies, each read every run)")
        for c in ("no.", "company", "careers portal", "read as", "jobs on page at check"):
            t.add_column(c, overflow="fold")
        for r in rows[:top]:
            t.add_row(r["No."], r["Company"], r["Careers portal"] or "-", r["How the agent reads it"],
                      r["Analyst-type jobs on page at check"] or "-")
        console.print(t)
        console.print(f"[dim]Full list: {s.company_portals_file.with_suffix('.xlsx')}[/dim]")
        return
    if reference:
        path = s.reference_companies_file
        if not path.exists():
            console.print(f"[red]No reference list at {path}[/red]. Build it with: "
                          ".venv\\Scripts\\python.exe tools\\build_reference_list.py")
            raise typer.Exit(1)
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        total, fed = len(rows), sum(1 for r in rows if r["Agent feed"])
        if with_feed:
            rows = [r for r in rows if r["Agent feed"]]
        t = Table(title=f"Reference companies from your sheets ({total} total, {fed} searched daily through a public feed)")
        for c in ("ref", "company", "analyst-type postings", "entry level", "posted pay (LPA)", "cities", "feed"):
            t.add_column(c, overflow="fold")
        for r in rows[:top]:
            t.add_row(r["Ref rank"], r["Company"], r["BA/DA/BI-type postings in sheets"], r["Entry-level postings of these"],
                      r["Posted pay for these roles (LPA)"] or "-", r["Cities"], (r["Agent feed"].split(":", 1)[0] or "-"))
        console.print(t)
        console.print(f"[dim]Full detail: {path.with_suffix('.xlsx')}[/dim]")
        return
    if discovered:
        path = s.data_dir / "employers" / "discovered_employers.csv"
        if not path.exists():
            console.print("No employers recorded yet; they are noted during runs.")
            return
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        t = Table(title=f"Employers seen in runs, not on the priority list ({len(rows)})")
        for c in ("company", "listings", "first seen", "last seen", "sources", "sample role"):
            t.add_column(c, overflow="fold")
        for r in rows[:top]:
            t.add_row(r["company"], r["listings"], r["first_seen"], r["last_seen"], r["sources"], r["sample_role"])
        console.print(t)
        return

    path = s.priority_employers_file
    if not path.exists():
        console.print(f"[red]No list at {path}[/red]. Build it with: .venv\\Scripts\\python.exe tools\\build_priority_list.py")
        raise typer.Exit(1)
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    emp = EmployerList.load(path)
    if today:
        due = {e.name for e in emp.due_feeds(date.today())}
        rows = [r for r in rows if r["Company"] in due]
    elif awaiting:
        rows = [r for r in rows if r["List status"] != "Verified shortlist"]
    if tier:
        rows = [r for r in rows if r.get("Tier") == f"Tier {tier}"]
    t = Table(title=f"Priority employers ({len(emp)} total; rank is about the employer, not a vacancy)")
    for c in ("rank", "tier", "company", "score", "confidence", "hiring", "fresher pay evidence", "feed", "every"):
        t.add_column(c, overflow="fold")
    for r in rows[:top]:
        pay = r["Compensation evidence and salary range"].split(". ", 1)[0]
        feed = r["Agent feed"].split(":", 1)[0] if r["Agent feed"] else "-"
        every = f"{r['Check every (days)']}d" if r["Check every (days)"] else "-"
        t.add_row(r["Rank"], r.get("Tier", ""), r["Company"], r["Employer priority score"], r["Evidence confidence"],
                  r["Hiring-frequency classification"], pay, feed, every)
    console.print(t)
    console.print(f"[dim]Full detail and sources: {path.with_suffix('.xlsx')}[/dim]")


@app.command()
def health(
    top: int = typer.Option(60, "--top", help="How many problem boards and pages to list"),
) -> None:
    """Company boards and careers pages that keep failing or have shown no jobs for weeks.
    Reads the record kept by runs; fetches nothing."""
    from core.runtime import EMPTY_FLAG_DAYS, FAILING_FLAG_DAYS, TargetHealth

    s = _settings()
    h = TargetHealth(s.data_dir / "source_health.json")
    if not h.rows:
        console.print("[dim]No record yet: it is built up by runs.[/dim]")
        return
    per: dict[str, list[int]] = {}
    for r in h.rows.values():
        c = per.setdefault(r["collector"], [0, 0, 0])
        c[0] += 1
        c[1] += int(r.get("fail_days", 0) == 0 and bool(r.get("last_ok")))
        c[2] += int(bool(r.get("last_jobs")))
    t = Table(title="Company boards and pages per source", header_style="bold")
    for col in ("source", "boards or pages", "working at last run", "have shown jobs"):
        t.add_column(col, justify="left" if col == "source" else "right")
    for name, (n, ok, jobs) in sorted(per.items()):
        t.add_row(name, str(n), str(ok), str(jobs))
    console.print(t)
    att = h.attention()
    if not att:
        console.print("[green]Nothing needs attention.[/green]")
        return
    t2 = Table(title=f"Needs attention ({len(att)}): failing {FAILING_FLAG_DAYS}+ days in a row, or no jobs for "
                     f"{EMPTY_FLAG_DAYS}+ days", header_style="bold")
    for col in ("source", "company board or page", "problem", "last worked"):
        t2.add_column(col, overflow="fold")
    for r in att[:top]:
        t2.add_row(r["collector"], r["target"][:70], r["why"][:90], r.get("last_ok") or "never")
    console.print(t2)
    console.print("[dim]A board that keeps failing has usually moved. Put its new careers link in "
                  "data/employers/my_careers_links.xlsx, or run `jobhunt refresh-companies`. Boards answering "
                  "'not found' for 5+ days are skipped and retried weekly.[/dim]")


DEFAULT_SHEETS = (
    r"~/Downloads/Indian_Tech_Job_Market_2026_Dashboard.xlsx",
    r"~/Downloads/Entry level job analysis).xlsx",
)


@app.command("refresh-companies")
def refresh_companies(
    full: bool = typer.Option(False, "--full", help="Also re-read your job-market sheets and re-check all ~7,800 "
                                                    "companies in them for a job feed (several hours)."),
    sheets: list[str] = typer.Option(None, "--sheet", help="A job-market .xlsx to import (with --full). "
                                                           "Default: the two sheets in your Downloads folder."),
    top: int = typer.Option(2000, "--top", help="How many companies the daily list holds."),
) -> None:
    """Re-check the daily company list: websites, careers pages and job systems.

    Monthly is enough. Takes one to two hours (more with --full); keep the PC
    online. Your own links in my_careers_links.xlsx are kept. The current list
    is backed up to backups/ first."""
    import shutil
    import subprocess
    from datetime import datetime
    from pathlib import Path

    from core.lock import RunLock
    from core.runtime import keep_awake, online

    s = _settings()
    if not online():
        console.print("[red]No internet connection; nothing was changed.[/red]")
        raise typer.Exit(4)
    root = _root()
    py = sys.executable
    steps: list[tuple[str, list[str]]] = []
    if full:
        files = [str(Path(p).expanduser()) for p in (sheets or DEFAULT_SHEETS)]
        files = [f for f in files if Path(f).exists()]
        if files:
            steps.append(("read your job-market sheets", [py, "tools/import_company_sheets.py", *files]))
        else:
            console.print("[yellow]No job-market sheets found; keeping the companies already imported.[/yellow]")
        steps.append(("check every sheet company for a public job feed", [py, "tools/find_company_feeds.py", "--recheck"]))
        steps.append(("rebuild the reference list", [py, "tools/build_reference_list.py"]))
    steps += [
        ("find each company's website and careers page", [py, "tools/find_careers_pages.py", "--recheck", "--top", str(top)]),
        ("find careers pages that run on Oracle, SuccessFactors, Phenom and others", [py, "tools/find_other_feeds.py", "--recheck"]),
        ("rebuild the daily company list and my_careers_links.xlsx", [py, "tools/build_company_portals.py"]),
    ]
    lock = RunLock(s.data_dir / "run.lock")
    if not lock.acquire():
        console.print(f"[red]A run is in progress ({lock.holder()}); try again after it finishes.[/red]")
        raise typer.Exit(3)
    try:
        backup = root / "backups" / f"refresh-{datetime.now():%Y%m%d-%H%M}"
        shutil.copytree(s.company_portals_file.parent, backup / "employers")
        console.print(f"[dim]Current lists backed up to {backup}[/dim]")
        with keep_awake():
            for i, (what, cmd) in enumerate(steps, 1):
                console.print(f"\n[bold]Step {i} of {len(steps)}:[/bold] {what}")
                code = subprocess.call(cmd, cwd=str(root))
                if code != 0:
                    console.print(f"[red]Step {i} failed (exit {code}). The lists from before are in {backup}.[/red]")
                    raise typer.Exit(code)
    finally:
        lock.release()
    console.print("\n[green]Company list refreshed.[/green] Check it with `jobhunt doctor`; the next run uses it.")


@app.command("sheets-check")
def sheets_check(
    show: int = typer.Option(10, "--show", help="How many parsed rows to print that pass the India and role filters"),
) -> None:
    """Read every GitHub job sheet now and show what each file produced.
    Stores nothing; a normal run does the storing."""
    from collections import Counter

    from collectors.sheets import GeminiSheetCollector, GitHubSheetsCollector
    from core.engine import Engine

    s = _settings()
    if s.gemini_sheet_url:
        gcol = GeminiSheetCollector(s)
        with make_client() as client:
            gres = gcol.run(client)
        if gres.error:
            console.print(f"[red]Gemini sheet error: {gres.error}[/red]")
        else:
            st = gcol.file_stats[0] if gcol.file_stats else None
            console.print(
                f"[bold]Gemini Google Sheet:[/bold] {len(gres.jobs)} active lead(s)"
                + (f" ({st.rows} row(s), {st.note})" if st and st.note else f" ({st.rows} row(s))" if st else "")
            )
            for j in gres.jobs[:show]:
                console.print(f"  - {j.company} | {j.role} | {j.location or 'location not stated'} | {j.job_url or 'no link'}")
        console.print()

    col = GitHubSheetsCollector(s)
    with make_client() as client:
        res = col.run(client)
    if res.error:
        console.print(f"[red]{res.error}[/red]")
    t = Table(title="GitHub job sheets", show_lines=False)
    for c in ("file", "rows", "jobs", "pass filters", "notes"):
        t.add_column(c, overflow="fold")
    passing = [j for j in res.jobs if not Engine.prefilter(j)]
    by_origin = Counter(j.original_source.split(" (via")[0] for j in passing)
    for st in col.file_stats:
        skipped = ", ".join(f"{k} {v}" for k, v in st.skipped.most_common(3))
        notes = "; ".join(x for x in (("discovered" if st.discovered else ""), st.note, skipped) if x)
        t.add_row(st.origin.replace("github.com/", ""), str(st.rows), str(st.jobs), str(by_origin.get(st.origin, 0)), notes)
    console.print(t)
    console.print(f"{len(res.jobs)} job rows read, {len(passing)} pass the India and target-role filters.")
    for w in res.warnings:
        console.print(f"  [yellow]warning:[/yellow] {w}")
    for j in passing[:show]:
        console.print(f"  - {j.company} | {j.role} | {j.location or 'location not stated'} | {j.job_url}")
    console.print("[dim]Nothing stored. LinkedIn and Naukri links are listed, never opened.[/dim]")


@app.command("audit-resumes")
def audit_resumes() -> None:
    """Check that every claim and skill in resume/facts.json appears in your six PDFs."""
    from resume.bank import FactBank, audit_against_pdfs

    s = _settings()
    if not s.resume_facts.exists():
        console.print(f"[red]No fact bank at {s.resume_facts}[/red]")
        raise typer.Exit(1)
    bank = FactBank.load(s.resume_facts)
    res = audit_against_pdfs(bank, s.resume_dir)
    console.print(f"Read {res['read']} of {len(bank.variants)} resume PDFs, checked {res['checked']} claims and skills.")
    for m in res["missing_files"]:
        console.print(f"  [red]missing:[/red] {m}")
    for kind, text, cov in res["unsupported"]:
        console.print(f"  [red]not found in any PDF[/red] ({kind}, {int(cov * 100)}% of words): {text[:90]}")
    if res["missing_files"] or res["unsupported"]:
        raise typer.Exit(1)
    console.print("[green]Every claim in facts.json traces back to at least one of your PDFs.[/green]")


@schedule_app.command("install")
def schedule_install() -> None:
    """Create or replace the daily 3:00 PM IST task (never creates a duplicate)."""
    from core.schedule import install, status

    ok, msg = install(_root())
    console.print(("[green]" if ok else "[red]") + msg + ("[/green]" if ok else "[/red]"))
    if not ok:
        raise typer.Exit(1)
    _print_schedule(status(_root()))


@schedule_app.command("status")
def schedule_status_cmd() -> None:
    """Read the task back from Task Scheduler and check every setting."""
    from core.schedule import status

    info = status(_root())
    _print_schedule(info)
    if info.get("problems"):
        raise typer.Exit(1)


@schedule_app.command("remove")
def schedule_remove() -> None:
    """Delete the daily task."""
    from core.schedule import remove

    ok, msg = remove()
    console.print(msg or ("removed" if ok else "failed"))


def _print_schedule(info: dict) -> None:
    grid = Table.grid(padding=(0, 2))
    for label, key in (
        ("Installed", "exists"), ("State", "state"), ("Trigger start", "start_boundary"),
        ("Next run (local)", "next_run"), ("Last run (local)", "last_run"),
        ("Last result", "last_result"), ("Run if missed", "start_when_available"),
        ("Overlap policy", "multiple_instances"), ("Runs as", "user"), ("Logon type", "logon_type"),
        ("Working dir", "workdir"), ("PC time zone", "timezone"),
    ):
        if key in info:
            grid.add_row(label, str(info.get(key)))
    console.print(Panel(grid, title="Daily schedule", border_style="blue"))
    last = _root() / "logs" / "scheduled-last.txt"
    if last.exists():
        console.print(f"[dim]Last scheduled run: {last.read_text(encoding='ascii', errors='replace').strip()}[/dim]")
    for p in info.get("problems") or []:
        console.print(f"  [yellow]![/yellow] {p}")
    if not info.get("problems"):
        console.print("[green]Schedule looks correct.[/green]")


@app.command("sync-server")
def sync_server_cmd() -> None:
    """Run the local Chrome Extension sync server on 127.0.0.1:8765."""
    from tools.sync_server import main as sync_main

    sync_main()


if __name__ == "__main__":
    app()
