"""Run history and change detection.

Requirement being served: run daily, keep a history, and report only what is
new or materially changed. The hard part is "materially", because almost
every posting changes in some trivial way between runs and a digest that
reports all of them is the same as no digest.

What counts as material:

  * the job is new
  * the decision bucket moved, for example WATCH to APPLY
  * the score moved by more than SCORE_NOISE points
  * the salary range changed
  * the location changed
  * the title changed
  * a contact address appeared where there was none before
  * the posting came back after disappearing

What does not count, and is therefore never reported:

  * description edits that do not change any of the above
  * updated_at moving
  * re-ordering of skills in the posting
  * the same posting appearing from a second source

Each run writes a snapshot to data/history/. The snapshots are small, so a
year of daily runs is a few megabytes, and they let you answer questions the
current CSV cannot, such as how long a role stayed open.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from core.models import Job

SCORE_NOISE = 4  # score moves of this size or less are not reported


def _now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def fingerprint(job: Job) -> dict:
    """The fields whose change is worth telling you about."""
    return {
        "company": job.company,
        "role": job.role,
        "score": job.score,
        "decision": job.decision,
        "location": job.location,
        "salary_min": job.salary_min,
        "salary_max": job.salary_max,
        "has_contact": bool(job.contact_email),
        "job_url": job.job_url,
        "source": job.source,
    }


@dataclass
class Change:
    job: Job
    kind: str                       # new, changed, returned
    details: list[str] = field(default_factory=list)


@dataclass
class Delta:
    new: list[Change] = field(default_factory=list)
    changed: list[Change] = field(default_factory=list)
    returned: list[Change] = field(default_factory=list)
    disappeared: list[str] = field(default_factory=list)
    unchanged: int = 0
    first_run: bool = False

    @property
    def reportable(self) -> list[Change]:
        """Only what the digest should mention, best score first."""
        items = self.new + self.returned + self.changed
        items.sort(key=lambda c: -c.job.score)
        return items

    @property
    def nothing_to_report(self) -> bool:
        return not self.reportable


class History:
    def __init__(self, data_dir: Path, keep: int = 180):
        self.dir = data_dir / "history"
        self.keep = keep

    # -- snapshots ---------------------------------------------------------

    def _snapshots(self) -> list[Path]:
        if not self.dir.exists():
            return []
        return sorted(self.dir.glob("run-*.json"))

    def latest(self) -> dict:
        snaps = self._snapshots()
        if not snaps:
            return {}
        try:
            return json.loads(snaps[-1].read_text(encoding="utf-8")).get("jobs", {})
        except (json.JSONDecodeError, OSError):
            return {}

    def write(self, jobs: dict[str, Job]) -> Path:
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "count": len(jobs),
            "jobs": {jid: fingerprint(j) for jid, j in jobs.items()},
        }
        path = self.dir / f"run-{_now_stamp()}.json"
        path.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        self._prune()
        return path

    def _prune(self) -> None:
        snaps = self._snapshots()
        for old in snaps[: max(0, len(snaps) - self.keep)]:
            try:
                old.unlink()
            except OSError:
                pass

    # -- comparison --------------------------------------------------------

    def diff(self, jobs: dict[str, Job], interesting: set[str] | None = None) -> Delta:
        """Compare the current record against the previous snapshot.

        `interesting` optionally limits reporting to certain decisions, so the
        digest does not announce that a SKIP job moved from 12 to 19.
        """
        previous = self.latest()
        delta = Delta(first_run=not previous)

        for jid, job in jobs.items():
            if interesting is not None and job.decision not in interesting:
                continue

            before = previous.get(jid)
            now = fingerprint(job)

            if before is None:
                if delta.first_run:
                    # On the very first run everything is technically new.
                    # Report it, but the caller knows it is a baseline.
                    delta.new.append(Change(job=job, kind="new", details=["first run"]))
                else:
                    delta.new.append(
                        Change(job=job, kind="new", details=["not seen before"])
                    )
                continue

            reasons = _material_changes(before, now)
            if reasons:
                delta.changed.append(Change(job=job, kind="changed", details=reasons))
            else:
                delta.unchanged += 1

        if previous:
            live = set(jobs)
            for jid in previous:
                if jid not in live:
                    delta.disappeared.append(jid)

        return delta


def _material_changes(before: dict, now: dict) -> list[str]:
    out: list[str] = []

    if before.get("decision") != now.get("decision"):
        out.append(f"decision moved {before.get('decision')} to {now.get('decision')}")

    old_score, new_score = before.get("score", 0), now.get("score", 0)
    if abs(new_score - old_score) > SCORE_NOISE:
        direction = "up" if new_score > old_score else "down"
        out.append(f"score {direction} {old_score} to {new_score}")

    if before.get("role") != now.get("role"):
        out.append(f"title changed to {now.get('role')}")

    if (before.get("location") or "") != (now.get("location") or ""):
        out.append(
            f"location changed from {before.get('location') or 'unstated'} "
            f"to {now.get('location') or 'unstated'}"
        )

    if (before.get("salary_min"), before.get("salary_max")) != (
        now.get("salary_min"),
        now.get("salary_max"),
    ):
        out.append("salary range changed")

    if not before.get("has_contact") and now.get("has_contact"):
        out.append("a contact address appeared")

    return out


def write_digest(delta: Delta, jobs_dir: Path, settings) -> Path:
    """The file to read after a daily run. Only new and changed material."""
    from pathlib import Path as _P

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"# Job digest, {stamp}", ""]

    if delta.first_run:
        lines.append(
            "_First run, so everything below is a baseline rather than news. "
            "Tomorrow's digest will only show changes._"
        )
        lines.append("")

    if delta.nothing_to_report:
        lines.append("Nothing new or materially changed since the last run.")
        lines.append("")
        lines.append(f"- {delta.unchanged} tracked opportunities unchanged")
        if delta.disappeared:
            lines.append(f"- {len(delta.disappeared)} postings no longer listed")
    else:
        counts = []
        if delta.new:
            counts.append(f"{len(delta.new)} new")
        if delta.changed:
            counts.append(f"{len(delta.changed)} changed")
        if delta.returned:
            counts.append(f"{len(delta.returned)} returned")
        lines.append(", ".join(counts) + f". {delta.unchanged} unchanged.")
        lines.append("")

        for change in delta.reportable:
            j = change.job
            lines.append(f"## {j.score} | {j.company} | {j.role}")
            lines.append("")
            lines.append(f"- Status: {change.kind} ({'; '.join(change.details)})")
            lines.append(f"- Decision: {j.decision}")
            lines.append(f"- Location: {j.location or 'not stated'}")
            lines.append(f"- Source: {j.source}")
            lines.append(f"- Apply: {j.job_url}")
            if j.contact_email:
                lines.append(f"- Contact: {j.contact_email}")
            else:
                lines.append("- Contact: none published, apply via the link")
            if j.contact_name:
                lines.append(
                    f"- Named in the posting: {j.contact_name} "
                    f"(search them on LinkedIn, no address was published)"
                )
            if j.notes:
                lines.append(f"- Notes: {j.notes}")
            lines.append(f"- Why: {j.reason}")
            if j.draft_path:
                lines.append(f"- Draft: `{_P(j.draft_path).name}`")
            lines.append("")

    if delta.disappeared and not delta.nothing_to_report:
        lines.append(f"_{len(delta.disappeared)} previously tracked postings are no longer listed._")
        lines.append("")

    jobs_dir.mkdir(parents=True, exist_ok=True)
    path = jobs_dir / f"DIGEST-{stamp}.md"
    path.write_text("\n".join(lines), encoding="utf-8")

    latest = jobs_dir / "DIGEST-latest.md"
    latest.write_text("\n".join(lines), encoding="utf-8")
    return path
