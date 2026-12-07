"""Post-run AI review and safe self-heal.

Builds a diagnostic snapshot from logs, source statistics, source health and
the latest report, asks the deep NVIDIA tier for a diagnosis, and optionally
stages a minimal fix for a Python traceback.  A staged patch is applied only
when the caller explicitly asks for it, is backed up first, and is reverted
if the test suite fails afterwards.

Nothing here sends email, submits an application or bypasses a challenge.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from config import Settings
from intelligence.llm import LLMClient

_log = logging.getLogger("jobhunt")

ROOT = Path(__file__).resolve().parent.parent
REVIEW_MARKER = "<!-- jobhunt-review -->"

REVIEW_SYSTEM = """You are a senior Python engineer diagnosing a personal job-search automation agent.

You receive a structured diagnostic snapshot from the last run. Your job:
1. Separate external issues (WAF/Cloudflare 429, weekend lulls, rate limits, dead boards) from real Python bugs.
2. Propose concrete user actions (pin productive GitHub sheets, refresh company portals, run `jobhunt health`).
3. When a Python traceback points at this repository, name the exact file and line.
4. Never suggest bypassing a CAPTCHA, Cloudflare challenge, login wall or rate limit.
5. Never suggest inventing experience, projects, skills or education.

Reply in Markdown with these sections exactly:
## Root cause
## External factors (NOT bugs)
## Code leads
## Recommended user actions
Be concise and specific. If there is no code bug, say so plainly.
"""

REVIEW_PROMPT = """Diagnostic snapshot
==================
{snapshot}

Candidate grounding (verified facts only; never invent anything beyond this):
{context}

Analyze the snapshot. Separate external failures from real code bugs.
Point at exact repository files only when a Python traceback exists.
"""

PATCH_SYSTEM = """You are a senior Python engineer fixing one specific bug in the jobhunt repository.

Return JSON only, with this shape:
{{"file": "repo/relative/path.py", "reason": "one sentence", "content": "the complete replacement file"}}

Constraints:
- Change only what is needed to fix the traceback.
- Preserve all existing behaviour for non-bug cases and keep the existing style.
- Return the ENTIRE file content, not a diff.
- Do not add dependencies, network calls, or secrets.
- If the cause is external (HTTP 429, Cloudflare, timeout), return {{"external": true, "reason": "..."}} instead.
"""

PATCH_PROMPT = """TRACEBACK:
{traceback}

SUSPECTED FILE: {file_path}

FILE CONTENT:
{file_content}

Return the complete fixed file as JSON. Fix only this bug.
"""


@dataclass
class Snapshot:
    """Everything the reviewer is allowed to see, in one place."""

    generated_at: str
    tracebacks: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source_notes: list[str] = field(default_factory=list)
    unhealthy: list[str] = field(default_factory=list)
    report_excerpt: str = ""
    external_only: bool = False

    def has_code_bug(self) -> bool:
        return bool(self.tracebacks)

    def to_text(self) -> str:
        parts = [
            "Diagnostic snapshot",
            "==================",
            f"Generated: {self.generated_at}",
            "",
            "Python tracebacks:",
            *(self.tracebacks or ["(none)"]),
            "",
            "Repeated warnings:",
            *([f"- {w}" for w in self.warnings] or ["- none"]),
            "",
            "Source notes:",
            *([f"- {n}" for n in self.source_notes] or ["- none"]),
            "",
            "Unhealthy targets:",
            *([f"- {u}" for u in self.unhealthy] or ["- none"]),
            "",
            "Latest report (excerpt):",
            self.report_excerpt or "(no report yet)",
        ]
        if self.external_only:
            parts.extend(["", "Assessment: external failures only; no Python traceback was found."])
        return "\n".join(parts)


@dataclass
class ReviewResult:
    snapshot: Snapshot
    path: Path
    text: str
    model_used: bool = False
    patch_path: Path | None = None
    patch_reason: str = ""
    applied: bool = False
    reverted: bool = False
    test_summary: str = ""
    error: str = ""


# ---------------------------------------------------------------------------
# Snapshot
# ---------------------------------------------------------------------------

_EXTERNAL_TERMS = (
    "429",
    "403",
    "502",
    "503",
    "504",
    "timeout",
    "timed out",
    "cloudflare",
    "cf-mitigated",
    "captcha",
    "waf",
    "blocked",
    "rate limit",
    "too many requests",
    "connection reset",
    "connection refused",
)


def _read_tail(path: Path, lines: int) -> str:
    if not path.exists():
        return ""
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            content = fh.readlines()
        return "".join(content[-lines:])
    except OSError:
        return ""


def _extract_tracebacks(text: str, max_age_days: int | None = 7) -> list[str]:
    """Extract complete Python tracebacks, stopping at the next log line.

    Old errors are ignored so a review of today's run does not keep blaming a
    bug that was already fixed weeks ago. A block with no timestamp is kept.
    """
    text = text or ""
    cutoff = date.today() - timedelta(days=max_age_days) if max_age_days else None
    out: list[str] = []
    for match in re.finditer(r"(?m)^Traceback \(most recent call last\):", text):
        start = match.start()
        stamp: date | None = None
        for previous in reversed(text[:start].splitlines()[-5:]):
            found = re.match(r"(\d{4}-\d{2}-\d{2})[ T]", previous)
            if found:
                try:
                    stamp = date.fromisoformat(found.group(1))
                except ValueError:
                    stamp = None
                break
        if cutoff and stamp and stamp < cutoff:
            continue
        chunk = text[start:]
        chunk = re.split(r"\n\d{4}-\d{2}-\d{2}[ T]", chunk, maxsplit=1)[0]
        chunk = re.split(r"\n\s*\n", chunk, maxsplit=1)[0].strip()
        if chunk:
            out.append(f"[{stamp.isoformat()}] {chunk}" if stamp else chunk)
    return out


def _warning_patterns(log_text: str, limit: int = 12) -> list[str]:
    counts: dict[str, int] = {}
    order: list[str] = []
    for line in (log_text or "").splitlines():
        match = re.search(r"\b(WARNING|ERROR|CRITICAL)\b", line)
        if not match:
            continue
        body = line[match.end():].strip(" :-|")
        if not body:
            continue
        # Collapse variable numbers for grouping, but keep HTTP statuses and
        # versioned model names (nemotron-3.5-lightning-30b-a3b) readable.
        pattern = re.sub(
            r"(?<![A-Za-z0-9._-])\d+(?![A-Za-z0-9._-])",
            lambda m: m.group(0)
            if m.group(0) in {"400", "401", "403", "404", "408", "429", "500", "502", "503", "504"}
            else "N",
            body,
        )[:160]
        if pattern not in counts:
            counts[pattern] = 0
            order.append(pattern)
        counts[pattern] += 1
    rows = [f"{counts[p]}x {p}" for p in order]
    rows.sort(key=lambda row: int(row.split("x", 1)[0]), reverse=True)
    return rows[:limit]


def _parse_day(value: Any) -> date | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _source_notes(stats_path: Path, days: int) -> list[str]:
    if not stats_path.exists():
        return []
    try:
        rows = json.loads(stats_path.read_text(encoding="utf-8")).get("rows", [])
    except (OSError, ValueError):
        return ["[error parsing source_stats.json]"]
    if not isinstance(rows, list):
        return []
    cutoff = date.today() - timedelta(days=max(1, days) - 1)
    by_source: dict[str, list[dict]] = {}
    for row in rows:
        if not isinstance(row, dict) or "source" not in row:
            continue
        day = _parse_day(row.get("date"))
        if day is None or day < cutoff:
            continue
        by_source.setdefault(str(row.get("source")), []).append(row)

    notes: list[str] = []
    for source, source_rows in sorted(by_source.items()):
        source_rows.sort(key=lambda row: str(row.get("date", "")))
        collected = sum(int(row.get("collected") or 0) for row in source_rows)
        relevant = sum(int(row.get("relevant") or 0) for row in source_rows)
        failed = sum(
            1
            for row in source_rows
            if str(row.get("status", "")).lower() in {"fail", "failed", "error"}
        )
        note = (
            f"{source}: {len(source_rows)} run(s), collected {collected}, "
            f"relevant {relevant}, failed {failed}"
        )
        previous = [int(row.get("collected") or 0) for row in source_rows[:-1]]
        previous = [value for value in previous if value >= 10]
        last = int(source_rows[-1].get("collected") or 0)
        if previous:
            baseline = sum(previous) / len(previous)
            if baseline >= 20 and last < baseline * 0.5:
                note += f" (DROP from ~{int(baseline)} to {last})"
        notes.append(note)
    return notes


def _unhealthy_notes(health_path: Path) -> list[str]:
    if not health_path.exists():
        return []
    try:
        targets = json.loads(health_path.read_text(encoding="utf-8")).get("targets", {})
    except (OSError, ValueError):
        return ["[error parsing source_health.json]"]
    if not isinstance(targets, dict):
        return []
    rows: list[str] = []
    for key, value in targets.items():
        if not isinstance(value, dict):
            continue
        fail_days = int(value.get("fail_days") or 0)
        if fail_days <= 0:
            continue
        why = value.get("last_problem") or value.get("why") or ""
        rows.append(f"{key}: fail_days={fail_days} {str(why)[:160]}".strip())
    return rows[:30]


def build_snapshot(settings: Settings, days: int = 7) -> Snapshot:
    """Read only local artifacts; never makes a network call."""
    log_dir = Path(settings.log_dir)
    data_dir = Path(settings.data_dir)
    draft_dir = Path(settings.draft_dir)

    error_log = _read_tail(log_dir / "errors.log", 300)
    jobhunt_log = _read_tail(log_dir / "jobhunt.log", 500)
    tracebacks = _extract_tracebacks(error_log, max_age_days=days)
    warnings = _warning_patterns(jobhunt_log)

    report_excerpt = ""
    report_path = draft_dir / "REPORT-latest.md"
    if report_path.exists():
        try:
            report_excerpt = report_path.read_text(encoding="utf-8", errors="replace")[:2500]
        except OSError:
            report_excerpt = ""

    external_only = bool(
        not tracebacks
        and warnings
        and all(
            any(term in warning.lower() for term in _EXTERNAL_TERMS)
            for warning in warnings
        )
    )

    return Snapshot(
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
        tracebacks=tracebacks,
        warnings=warnings,
        source_notes=_source_notes(data_dir / "source_stats.json", days),
        unhealthy=_unhealthy_notes(data_dir / "source_health.json"),
        report_excerpt=report_excerpt,
        external_only=external_only,
    )


def _build_snapshot(settings: Settings) -> dict[str, Any]:
    """Backward-compatible dictionary view used by older callers."""
    snapshot = build_snapshot(settings)
    return {
        "date": snapshot.generated_at[:10],
        "source_stats": "\n".join(snapshot.source_notes) or "No source stats.",
        "source_health": "\n".join(snapshot.unhealthy) or "No failing targets.",
        "error_log": "\n\n".join(snapshot.tracebacks) or "[no tracebacks]",
        "jobhunt_log": "\n".join(snapshot.warnings) or "[no warnings]",
        "report_summary": snapshot.report_excerpt or "No report yet.",
        "snapshot": snapshot,
    }


# ---------------------------------------------------------------------------
# Diagnosis
# ---------------------------------------------------------------------------


def _rules_fallback(snapshot: Snapshot) -> str:
    leads = []
    for traceback in snapshot.tracebacks:
        suspect = _find_suspect_file(traceback)
        if suspect:
            leads.append(f"- `{suspect[0]}` ({suspect[1]})")
    if not leads:
        leads.append("- No repository file could be identified from the log.")
    external = [
        f"- {warning}" for warning in snapshot.warnings if warning
    ] or ["- No warning patterns were found."]
    return (
        "## Root cause\n\n"
        f"Rules-only diagnosis (the deep model was unavailable). "
        f"{len(snapshot.tracebacks)} Python traceback(s) were found.\n\n"
        "## External factors (NOT bugs)\n\n"
        + "\n".join(external)
        + "\n\n## Code leads\n\n"
        + "\n".join(leads)
        + "\n\n## Recommended user actions\n\n"
        "- Run `jobhunt health` to see which boards keep failing.\n"
        "- Run `jobhunt doctor` for configuration problems.\n"
        "- Set `NVIDIA_API_KEY` to enable the AI diagnosis.\n"
    )


def diagnose(
    snapshot: Snapshot,
    settings: Settings,
    llm: Any,
    brain: Any = None,
) -> tuple[str, bool]:
    """Ask the deep tier for a diagnosis. Returns (text, model_used)."""
    try:
        available = bool(llm is not None and llm.available())
    except Exception:  # noqa: BLE001 - a broken client degrades to rules
        available = False
    if not available:
        return _rules_fallback(snapshot), False

    context = ""
    if brain is not None:
        try:
            context = brain.deep_context()
        except Exception:  # noqa: BLE001 - grounding must never break review
            context = ""
    if not context:
        context = "Use only facts visible in the report and the code."

    prompt = REVIEW_PROMPT.format(snapshot=snapshot.to_text(), context=context)
    try:
        text = llm.generate(
            prompt,
            system=REVIEW_SYSTEM,
            task="deep",
            job_id="review",
            prompt_version="review.v1",
        )
    except Exception as exc:  # noqa: BLE001
        _log.warning("review model call failed: %s", exc)
        text = None
    if not text or not str(text).strip():
        return _rules_fallback(snapshot), False
    return str(text).strip(), True


# ---------------------------------------------------------------------------
# Patch proposal and application
# ---------------------------------------------------------------------------


def _relative_repo_path(raw: str) -> Path | None:
    try:
        candidate = Path(raw).resolve()
        return candidate.relative_to(ROOT.resolve())
    except (OSError, ValueError):
        return None


def _candidate_files(tracebacks: list[str]) -> list[tuple[Path, int, str]]:
    """Repository-relative files mentioned in tracebacks, most recent first."""
    seen: set[Path] = set()
    out: list[tuple[Path, int, str]] = []
    for traceback in reversed(tracebacks):
        for match in re.finditer(r'File "([^"]+)", line (\d+)', traceback):
            rel = _relative_repo_path(match.group(1))
            if rel is None or rel.suffix != ".py" or rel in seen:
                continue
            if "tests" in rel.parts or "site-packages" in rel.parts:
                continue
            if not (ROOT / rel).exists():
                continue
            seen.add(rel)
            out.append((rel, int(match.group(2)), traceback))
    return out


def _find_suspect_file(traceback: str) -> tuple[str, str] | None:
    """Return (repo-relative path, location) for the most relevant frame."""
    for match in reversed(list(re.finditer(r'File "([^"]+)", line (\d+), in (\w+)', traceback))):
        raw, line, func = match.groups()
        rel = _relative_repo_path(raw)
        if rel is not None:
            return rel.as_posix(), f"line {line} in {func}"
    return None


def propose_patch(
    snapshot: Snapshot,
    llm: Any,
    settings: Settings,
) -> tuple[Path | None, str, str]:
    """Stage a full-file replacement as a unified diff. Does not modify source."""
    candidates = _candidate_files(snapshot.tracebacks)
    if not candidates:
        return None, "", "no Python traceback pointing at a repository file"

    rel, _line, traceback = candidates[0]
    target = ROOT / rel
    try:
        original = target.read_text(encoding="utf-8")
    except OSError as exc:
        return None, "", f"could not read {rel}: {exc}"

    prompt = PATCH_PROMPT.format(
        traceback=traceback,
        file_path=rel.as_posix(),
        file_content=original,
    )
    try:
        response = llm.generate_json(
            prompt,
            system=PATCH_SYSTEM,
            task="deep",
            job_id="review-patch",
            prompt_version="patch.v1",
        )
    except Exception as exc:  # noqa: BLE001
        return None, "", f"model call failed: {exc}"
    if not isinstance(response, dict):
        return None, "", "the model did not return a patch"
    if response.get("external"):
        return None, "", f"the model classified this as external: {response.get('reason', '')}"
    if not response.get("content") or not response.get("file"):
        return None, "", "the model returned no file content"

    proposed_rel = _relative_repo_path(str(response["file"]))
    if proposed_rel is None:
        proposed_rel = Path(str(response["file"]))
    if proposed_rel != rel:
        return None, "", f"the model tried to change a different file: {response['file']}"

    content = str(response["content"])
    try:
        compile(content, rel.as_posix(), "exec")
    except SyntaxError as exc:
        return None, "", f"the proposed file does not compile: {exc}"

    diff = "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            content.splitlines(keepends=True),
            fromfile=f"a/{rel.as_posix()}",
            tofile=f"b/{rel.as_posix()}",
        )
    )
    if not diff:
        return None, "", "the model returned an unchanged file"

    patches_dir = Path(settings.draft_dir) / "patches"
    patches_dir.mkdir(parents=True, exist_ok=True)
    patch_path = patches_dir / f"fix-{datetime.now():%Y%m%d-%H%M%S}.diff"
    patch_path.write_text(diff, encoding="utf-8")
    return patch_path, str(response.get("reason") or "proposed change"), ""


def _parse_patch(diff: str) -> tuple[str, list[tuple[int, list[str], list[str]]]]:
    """Parse one-file unified diff into (target, hunks)."""
    target = ""
    hunks: list[tuple[int, list[str], list[str]]] = []
    lines = diff.splitlines(keepends=True)
    index = 0
    while index < len(lines):
        line = lines[index]
        if line.startswith("+++ "):
            name = line[4:].strip().split("\t", 1)[0]
            if name.startswith("b/"):
                name = name[2:]
            target = name
        elif line.startswith("@@ "):
            match = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if not match:
                raise ValueError(f"unsupported hunk header: {line.strip()}")
            start = int(match.group(1))
            old_lines: list[str] = []
            new_lines: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].startswith(("@@ ", "--- ", "+++ ")):
                body = lines[index]
                if body.startswith("\\"):
                    pass
                elif body.startswith("+"):
                    new_lines.append(body[1:])
                elif body.startswith("-"):
                    old_lines.append(body[1:])
                elif body.startswith(" "):
                    old_lines.append(body[1:])
                    new_lines.append(body[1:])
                else:
                    break
                index += 1
            hunks.append((start, old_lines, new_lines))
            continue
        index += 1
    if not target:
        raise ValueError("the diff has no target file")
    if not hunks:
        raise ValueError("the diff has no hunks")
    return target, hunks


def _apply_unified_diff(source: str, diff: str) -> str:
    _target, hunks = _parse_patch(diff)
    original = source.splitlines(keepends=True)
    out: list[str] = []
    cursor = 0
    for start, old_lines, new_lines in hunks:
        index = max(0, start - 1)
        if original[index:index + len(old_lines)] != old_lines:
            raise ValueError("the patch does not match the current file")
        out.extend(original[cursor:index])
        out.extend(new_lines)
        cursor = index + len(old_lines)
    out.extend(original[cursor:])
    return "".join(out)


def _run_pytest() -> tuple[int, str]:
    """Run the project's test suite once. Returns (returncode, output)."""
    exe = ROOT / ".venv" / "Scripts" / "pytest.exe"
    command = [str(exe), "-q", "--tb=short"] if exe.exists() else [sys.executable, "-m", "pytest", "-q", "--tb=short"]
    try:
        result = subprocess.run(
            command,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=900,
        )
        return result.returncode, (result.stdout or "") + (result.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"pytest could not run: {exc}"


def _summary(output: str) -> str:
    rows = [line.strip() for line in (output or "").splitlines() if line.strip()]
    return rows[-1] if rows else "pytest produced no output"


def apply_patch(
    patch_path: Path,
    settings: Settings,
    pytest_runner: Callable[[], tuple[int, str]] | None = None,
) -> tuple[bool, bool, str]:
    """Apply a staged diff, run pytest, and revert automatically on failure."""
    patch_path = Path(patch_path)
    try:
        diff = patch_path.read_text(encoding="utf-8")
        target_name, _hunks = _parse_patch(diff)
    except (OSError, ValueError) as exc:
        return False, False, f"could not read the patch: {exc}"

    target = (ROOT / target_name).resolve()
    try:
        target.relative_to(ROOT.resolve())
    except ValueError:
        return False, False, f"refusing to write outside the repository: {target_name}"
    if not target.exists():
        return False, False, f"target file not found: {target_name}"

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = Path(settings.data_dir).parent / "backups" / stamp / target_name
    try:
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)
    except OSError as exc:
        return False, False, f"could not create a backup: {exc}"

    try:
        original = target.read_text(encoding="utf-8")
        target.write_text(_apply_unified_diff(original, diff), encoding="utf-8")
    except (OSError, ValueError) as exc:
        try:
            shutil.copy2(backup, target)
        except OSError:
            pass
        return False, True, f"patch failed and was reverted: {exc}"

    runner = pytest_runner or _run_pytest
    try:
        code, output = runner()
    except Exception as exc:  # noqa: BLE001 - always restore on a broken runner
        shutil.copy2(backup, target)
        return False, True, f"pytest failed to run; patch reverted: {exc}"

    if code != 0:
        shutil.copy2(backup, target)
        return False, True, _summary(output)

    return True, False, _summary(output)


# ---------------------------------------------------------------------------
# Report link and entry point
# ---------------------------------------------------------------------------


def link_review(settings: Settings | None = None, out_dir: Path | None = None) -> bool:
    """Append or refresh a link to REVIEW-latest.md in REPORT-latest.md."""
    draft_dir = Path(out_dir or (settings.draft_dir if settings else ROOT / "drafts"))
    report = draft_dir / "REPORT-latest.md"
    review = draft_dir / "REVIEW-latest.md"
    if not report.exists() or not review.exists():
        return False
    try:
        text = report.read_text(encoding="utf-8", errors="replace")
        if REVIEW_MARKER in text:
            text = text.split(REVIEW_MARKER, 1)[0].rstrip() + "\n"
        text += (
            f"\n{REVIEW_MARKER}\n"
            "## Post-run review\n\n"
            "The diagnostic review for this run is in [REVIEW-latest.md](REVIEW-latest.md). "
            "It separates external failures from code bugs and lists the next steps.\n"
        )
        report.write_text(text, encoding="utf-8")
        return True
    except OSError:
        return False


def review(
    settings: Settings,
    llm: Any = None,
    brain: Any = None,
    propose_fix: bool = False,
    apply: bool = False,
    days: int = 7,
) -> ReviewResult:
    """Build, diagnose and save the review. Never raises for a normal failure."""
    settings.ensure_dirs()
    snapshot = build_snapshot(settings, days=days)
    if llm is None:
        llm = LLMClient(settings)
    text, used = diagnose(snapshot, settings, llm, brain=brain)

    review_path = Path(settings.draft_dir) / "REVIEW-latest.md"
    review_md = (
        f"# AI Review - {snapshot.generated_at[:10]}\n\n"
        f"{text}\n\n"
        "## Appendix: diagnostic snapshot\n\n"
        "```\n"
        f"{snapshot.to_text()}\n"
        "```\n"
    )
    error = ""
    try:
        review_path.parent.mkdir(parents=True, exist_ok=True)
        review_path.write_text(review_md, encoding="utf-8")
        link_review(settings)
    except OSError as exc:
        error = f"could not save the review: {exc}"

    result = ReviewResult(
        snapshot=snapshot,
        path=review_path,
        text=text,
        model_used=used,
        error=error,
    )

    if propose_fix:
        patch, reason, patch_error = propose_patch(snapshot, llm, settings)
        if patch is not None:
            result.patch_path = patch
            result.patch_reason = reason
        elif patch_error:
            result.error = patch_error

    if apply:
        if result.patch_path is None:
            patches = sorted((Path(settings.draft_dir) / "patches").glob("*.diff"))
            if patches:
                result.patch_path = patches[-1]
        if result.patch_path is None:
            result.error = result.error or "no staged patch to apply"
        else:
            applied, reverted, summary = apply_patch(result.patch_path, settings)
            result.applied = applied
            result.reverted = reverted
            result.test_summary = summary
            if not applied and not reverted:
                result.error = summary

    return result


def run_review(
    settings: Settings,
    propose_fix: bool = False,
    apply: bool = False,
    auto: bool = False,
) -> ReviewResult:
    """Backward-compatible wrapper for callers that used the older entry point."""
    result = review(settings, propose_fix=propose_fix, apply=apply)
    return result
