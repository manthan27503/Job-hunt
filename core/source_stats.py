"""Per-source yield, recorded every run.

Answers "which sources actually produce valid, relevant openings for me",
so board lists and queries can be pruned on evidence rather than guesswork.
Kept as a small JSON file in data/.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from core.clock import ist_date


class SourceStats:
    KEEP = 400  # rows; about two months of daily runs across 6 sources

    def __init__(self, path: Path):
        self.path = path
        self.rows: list[dict] = []
        if path.exists():
            try:
                self.rows = json.loads(path.read_text(encoding="utf-8")).get("rows", [])
            except (json.JSONDecodeError, OSError):
                self.rows = []

    def record(self, rows: list[dict]) -> None:
        day = ist_date()
        # One row per source per day; a second run that day replaces the first.
        self.rows = [r for r in self.rows if not (r.get("date") == day and r.get("source") in {x["source"] for x in rows})]
        for r in rows:
            self.rows.append({"date": day, **r})
        self.rows = self.rows[-self.KEEP:]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"rows": self.rows}, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def summary(self, days: int = 30) -> list[dict]:
        recent_days = sorted({r["date"] for r in self.rows})[-days:]
        agg: dict[str, dict] = defaultdict(lambda: {"runs": 0, "failures": 0, "collected": 0, "relevant": 0, "open": 0})
        for r in self.rows:
            if r["date"] not in recent_days:
                continue
            a = agg[r["source"]]
            a["runs"] += 1
            a["failures"] += int(r.get("status", "ok") != "ok")
            for k in ("collected", "relevant", "open"):
                a[k] += int(r.get(k, 0) or 0)
        out = []
        for src, a in agg.items():
            a["source"] = src
            a["relevant_rate"] = round(100 * a["relevant"] / a["collected"], 1) if a["collected"] else 0.0
            out.append(a)
        out.sort(key=lambda a: (-a["open"], -a["relevant"]))
        return out
