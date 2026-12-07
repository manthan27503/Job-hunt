"""SQLite mirror of the CSV, for when you want to actually ask questions.

    sqlite3 data/jobs.db "select company, role, score from jobs
                          where decision='APPLY' order by score desc"

Rebuilt wholesale on each run. The CSV is the source of truth, this is a
derived view, so a corrupt db is never a data loss event.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from core.models import FIELDNAMES, Job

_INT_COLS = {"score", "rule_score", "llm_score", "salary_min", "salary_max"}

_SCHEMA = """
DROP TABLE IF EXISTS jobs;
CREATE TABLE jobs (
  {cols}
);
CREATE INDEX idx_decision ON jobs(decision);
CREATE INDEX idx_score ON jobs(score);
CREATE INDEX idx_company ON jobs(company);
CREATE INDEX idx_source ON jobs(source);
"""


def _col_defs() -> str:
    parts = []
    for name in FIELDNAMES:
        if name == "job_id":
            parts.append("job_id TEXT PRIMARY KEY")
        elif name in _INT_COLS:
            parts.append(f"{name} INTEGER")
        else:
            parts.append(f"{name} TEXT")
    return ",\n  ".join(parts)


class SqliteStore:
    def __init__(self, path: Path):
        self.path = path

    def rebuild(self, jobs: dict[str, Job]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        try:
            conn.executescript(_SCHEMA.format(cols=_col_defs()))
            placeholders = ", ".join("?" for _ in FIELDNAMES)
            sql = f"INSERT OR REPLACE INTO jobs VALUES ({placeholders})"
            rows = []
            for job in jobs.values():
                row = job.to_row()
                rows.append(
                    [
                        int(row[c] or 0) if c in _INT_COLS else row[c]
                        for c in FIELDNAMES
                    ]
                )
            conn.executemany(sql, rows)
            conn.commit()
        finally:
            conn.close()

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        conn = sqlite3.connect(self.path)
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()
