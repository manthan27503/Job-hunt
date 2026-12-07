"""Run state. Small JSON file that makes re-runs cheap and idempotent.

The point of this file is that you can run the agent every hour if you want
and it will not re-score jobs it already understands, will not re-draft an
email it already drafted, and will not hammer a source that is currently
broken.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class State:
    path: Path
    seen: dict = field(default_factory=dict)        # job_id -> iso timestamp
    drafted: dict = field(default_factory=dict)     # job_id -> draft path
    source_failures: dict = field(default_factory=dict)  # source -> count
    source_failed_at: dict = field(default_factory=dict)  # source -> iso timestamp
    score_version: str = ""
    last_run: str = ""

    @classmethod
    def load(cls, path: Path) -> "State":
        if not path.exists():
            return cls(path=path)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            # A corrupt state file should never stop a run. Worst case we
            # re-score everything once.
            return cls(path=path)
        return cls(
            path=path,
            seen=raw.get("seen", {}),
            drafted=raw.get("drafted", {}),
            source_failures=raw.get("source_failures", {}),
            source_failed_at=raw.get("source_failed_at", {}),
            score_version=raw.get("score_version", ""),
            last_run=raw.get("last_run", ""),
        )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "seen": self.seen,
            "drafted": self.drafted,
            "source_failures": self.source_failures,
            "source_failed_at": self.source_failed_at,
            "score_version": self.score_version,
            "last_run": self.last_run,
        }
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    # -- seen tracking -----------------------------------------------------

    def is_fresh(self, job_id: str, rescore_after_days: int) -> bool:
        """True if we have scored this recently enough to trust the old score."""
        ts = self.seen.get(job_id)
        if not ts:
            return False
        try:
            when = datetime.fromisoformat(ts)
        except ValueError:
            return False
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return _now() - when < timedelta(days=rescore_after_days)

    def mark_seen(self, job_id: str) -> None:
        self.seen[job_id] = _now().isoformat(timespec="seconds")

    def has_draft(self, job_id: str) -> bool:
        p = self.drafted.get(job_id)
        return bool(p) and Path(p).exists()

    def mark_drafted(self, job_id: str, path: str) -> None:
        self.drafted[job_id] = path

    # -- circuit breaker ---------------------------------------------------

    def record_failure(self, source: str) -> int:
        n = self.source_failures.get(source, 0) + 1
        self.source_failures[source] = n
        self.source_failed_at[source] = _now().isoformat(timespec="seconds")
        return n

    def record_success(self, source: str) -> None:
        self.source_failures.pop(source, None)
        self.source_failed_at.pop(source, None)

    def is_tripped(self, source: str, limit: int = 3, cooldown_hours: int = 12) -> bool:
        """After `limit` consecutive failures a source is skipped, but only for
        `cooldown_hours`. The old breaker stayed open until a manual reset,
        which meant one bad day silently disabled a source for every later
        scheduled run."""
        if self.source_failures.get(source, 0) < limit:
            return False
        ts = self.source_failed_at.get(source)
        if not ts:
            return False  # tripped by an older version with no timestamp: retry
        try:
            when = datetime.fromisoformat(ts)
        except ValueError:
            return False
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return _now() - when < timedelta(hours=cooldown_hours)

    def finish_run(self) -> None:
        self.last_run = _now().isoformat(timespec="seconds")
        self.save()

    def prune(self, keep_days: int = 180) -> int:
        """Drop very old seen entries so the file does not grow forever."""
        cutoff = _now() - timedelta(days=keep_days)
        drop = []
        for jid, ts in self.seen.items():
            try:
                when = datetime.fromisoformat(ts)
            except ValueError:
                drop.append(jid)
                continue
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            if when < cutoff:
                drop.append(jid)
        for jid in drop:
            self.seen.pop(jid, None)
        return len(drop)
