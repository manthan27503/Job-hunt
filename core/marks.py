"""Your status for each job, ticked in the HTML report.

Four choices only: Not checked yet (the default), Applied, Referral and
Not interested. A plain HTML file cannot write to jobs.csv, so:

  * the page keeps every tick in the browser straight away, and
  * `jobhunt track` opens the report and runs a small helper on this computer
    only (127.0.0.1), which writes each tick to jobs.csv. Ticks made while the
    helper was not running are sent the next time the page is opened with it.

Every tick is also written to data/report_marks.jsonl. A run that is going
on at the same time saves jobs.csv at its end, so it re-applies the ticks made
after it loaded the record, and none are lost.

Applied and Not interested leave the report from the next run. Referral and
Not checked yet stay, every run, until the employer closes the job.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from core.clock import now_utc
from core.models import Job, JobStatus

PORT = 8731
HOST = "127.0.0.1"

# Order shown in the report.
CHOICES = {
    "unchecked": "Not checked yet",
    "applied": "Applied",
    "referral": "Referral",
    "not_interested": "Not interested",
}
_STATUS = {
    "applied": JobStatus.APPLIED.value,
    "referral": JobStatus.REFERRAL.value,
    "not_interested": JobStatus.NOT_RELEVANT.value,
}


def choice_of(job: Job) -> str:
    for choice, status in _STATUS.items():
        if job.status == status:
            return choice
    return "unchecked"


def status_for(job: Job, choice: str) -> str:
    if choice in _STATUS:
        return _STATUS[choice]
    if choice != "unchecked":
        raise ValueError(f"unknown choice {choice}")
    # Back to what the agent had before you ticked anything.
    return JobStatus.DRAFTED.value if job.draft_path else JobStatus.SCORED.value


def stamp() -> str:
    return now_utc().isoformat(timespec="seconds")


def journal_path(data_dir: Path) -> Path:
    return Path(data_dir) / "report_marks.jsonl"


def record(data_dir: Path, job_id: str, status: str, how: str) -> None:
    p = journal_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": stamp(), "job_id": job_id, "status": status, "how": how}) + "\n")


def replay(jobs: dict[str, Job], data_dir: Path, since: str) -> int:
    """Re-apply statuses recorded at or after `since` (UTC, ISO). Used by a run
    before it saves, so a tick made during the run is not overwritten."""
    p = journal_path(data_dir)
    if not p.exists():
        return 0
    n = 0
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        job = jobs.get(r.get("job_id", ""))
        if job is None or r.get("at", "") < since or r.get("status") not in JobStatus._value2member_map_:
            continue
        if job.status != r["status"]:
            job.status = r["status"]
            job.touch()
            n += 1
    return n


def token(data_dir: Path) -> str:
    """A random key kept in data/, written into the report, so only the report
    page (not some other website) can ask the helper to change a status."""
    p = Path(data_dir) / "report_token.txt"
    if p.exists():
        t = p.read_text(encoding="utf-8").strip()
        if t:
            return t
    p.parent.mkdir(parents=True, exist_ok=True)
    t = secrets.token_hex(16)
    p.write_text(t, encoding="utf-8")
    return t


# --- the helper -------------------------------------------------------------------


def apply_tick(settings, job_id: str, choice: str) -> tuple[int, dict]:
    """Write one tick to jobs.csv. Returns (http status, answer)."""
    from storage.csv_store import CsvStore

    if choice not in CHOICES:
        return 400, {"ok": False, "error": "unknown choice"}
    store = CsvStore(settings.data_dir / "jobs.csv")
    jobs = store.load()
    job = jobs.get(job_id)
    if job is None:
        return 404, {"ok": False, "error": "job not in the record"}
    new = status_for(job, choice)
    if job.status != new:
        job.status = new
        job.touch()
        # Keep cross-source twins in sync (e.g., a Gemini Sheet lead that
        # duplicates an ATS listing in the Jobs tab).
        if choice in ("applied", "not_interested"):
            twins = [jobs[job.dup_of]] if job.dup_of and job.dup_of in jobs else []
            twins += [other for other in jobs.values() if other.dup_of == job.job_id]
            for twin in twins:
                if twin.status != new and twin.status != JobStatus.APPLIED.value:
                    twin.status = new
                    twin.touch()
        store.save(jobs)
        record(settings.data_dir, job_id, new, "ticked in the report")
        try:
            from applying.forms import APPLIED, ApplicationLog, report_data
            from core.report import refresh_applied

            log = ApplicationLog(settings.data_dir / "applications.jsonl")
            if new == JobStatus.APPLIED.value:
                log.add(job, APPLIED, how="ticked in the report")
            refresh_applied(settings.draft_dir, report_data(jobs, log))
        except Exception:  # noqa: BLE001 - the tick itself is saved
            pass
    return 200, {"ok": True, "status": new, "company": job.company, "role": job.role}


def make_server(settings, on_tick=None, port: int = PORT) -> ThreadingHTTPServer:
    key = token(settings.data_dir)
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):  # noqa: N802
            self._send(200, {})

        def do_GET(self):  # noqa: N802
            self._send(200, {"ok": True}) if self.path == "/ping" else self._send(404, {"ok": False})

        def do_POST(self):  # noqa: N802
            if self.path != "/mark":
                return self._send(404, {"ok": False})
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 4096)
                body = json.loads(self.rfile.read(n).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                return self._send(400, {"ok": False, "error": "bad request"})
            if not hmac.compare_digest(str(body.get("token", "")), key):
                return self._send(403, {"ok": False, "error": "wrong key; open the newest report"})
            with lock:
                code, answer = apply_tick(settings, str(body.get("job_id", "")), str(body.get("choice", "")))
            if on_tick and answer.get("ok"):
                on_tick(answer, body.get("choice"))
            self._send(code, answer)

        def log_message(self, *args):
            pass

    return ThreadingHTTPServer((HOST, port), Handler)
