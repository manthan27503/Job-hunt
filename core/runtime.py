"""Run-time helpers that make a manual daily run hold up on a laptop.

  keep_awake()   asks Windows not to sleep while a run is going (the screen
                 may still turn off). Released when the run ends.
  online()       a quick internet check before a run starts.
  NetGuard       when a request fails because the connection dropped, waits
                 for it to come back (up to NET_WAIT_MINUTES) instead of
                 letting hundreds of companies fail one after another.
  Checkpoint     what each company's board or page returned in this run, saved
                 as it arrives. If the run is cut off (sleep, Wi-Fi, closed
                 window), the next run within CHECKPOINT_HOURS reuses those
                 answers and only fetches what is missing.
  HttpCache      remembers robots.txt files, careers-page fingerprints and job
                 detail pages between runs, so a repeat run skips pages that
                 have not changed.
  TargetHealth   per company board and careers page: when it last worked,
                 when it last had jobs, how many days in a row it failed.
                 Feeds `jobhunt health` and the report's "needs attention" list.

Nothing here changes what counts as a job, a match or a verified opening.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx

CHECKPOINT_HOURS = 12
NET_WAIT_MINUTES = 10
DETAIL_TTL_DAYS = 21
ROBOTS_TTL_DAYS = 7
PAGE_TTL_DAYS = 7

# A board answering one of these for several days in a row has moved or closed.
GONE_CODES = (404, 410, 422)
GONE_SKIP_AFTER_DAYS = 5      # skip it after this many failing days in a row ...
GONE_RETRY_EVERY_DAYS = 7     # ... but still try it once a week
FAILING_FLAG_DAYS = 3         # listed under "needs attention" after this many
EMPTY_FLAG_DAYS = 14          # no jobs at all for this long is listed too


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _atomic_write(path: Path, data: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


# -- keep awake ------------------------------------------------------------------

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


@contextlib.contextmanager
def keep_awake():
    """Stop Windows from sleeping until the block ends. Does nothing elsewhere."""
    ok = False
    if os.name == "nt":
        try:
            import ctypes

            ok = bool(ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
        except Exception:  # noqa: BLE001
            ok = False
    try:
        yield ok
    finally:
        if ok:
            try:
                import ctypes

                ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            except Exception:  # noqa: BLE001
                pass


# -- internet --------------------------------------------------------------------

CHECK_URLS = ("https://www.google.com/generate_204", "https://www.cloudflare.com/cdn-cgi/trace",
              "https://api.github.com/zen")


def online(timeout: float = 6.0) -> bool:
    for url in CHECK_URLS:
        try:
            with httpx.Client(timeout=timeout, follow_redirects=False) as c:
                if c.get(url).status_code < 500:
                    return True
        except Exception:  # noqa: BLE001
            continue
    return False


def is_network_error(exc: BaseException) -> bool:
    return isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout,
                            httpx.RemoteProtocolError, httpx.NetworkError))


class NetGuard:
    """Shared by every collector thread in a run. The first thread that sees
    the connection drop checks the internet; if it is down, every thread waits
    until it is back or the wait runs out. After a wait that ran out, the guard
    stays "offline" so the rest of the run fails fast and the checkpoint keeps
    what was already fetched."""

    def __init__(self, max_wait_minutes: float = NET_WAIT_MINUTES, check=online, on_event=None, poll_seconds: float = 15.0):
        self.max_wait = max_wait_minutes * 60
        self.check = check
        self.on_event = on_event or (lambda *_a: None)
        self.poll = poll_seconds
        self._lock = threading.Lock()
        self.offline = False
        self.waits = 0
        self.waited_seconds = 0.0

    def wait_if_offline(self) -> bool:
        """True when the connection is (back) up and a retry makes sense."""
        if self.offline:
            return False
        with self._lock:
            if self.offline:
                return False
            if self.check():
                return True
            self.waits += 1
            self.on_event("warn", f"internet connection lost; waiting up to {int(self.max_wait // 60)} minutes for it to come back ...")
            start = time.monotonic()
            while time.monotonic() - start < self.max_wait:
                time.sleep(self.poll)
                if self.check():
                    self.waited_seconds += time.monotonic() - start
                    self.on_event("ok", f"connection back after {int(time.monotonic() - start)}s; continuing")
                    return True
            self.waited_seconds += time.monotonic() - start
            self.offline = True
            self.on_event("fail", "connection did not come back; finishing with what was fetched. "
                                  "Run again when online: finished companies are reused, only the rest is fetched.")
            return False


# -- checkpoint ------------------------------------------------------------------


class Checkpoint:
    """Per-target results of the current run, appended line by line.

    A line is {"c": collector, "t": target, "jobs": [job rows]}. The file is
    removed when a run completes, so an existing file always means the last
    run was cut off.
    """

    def __init__(self, path: Path, max_age_hours: float = CHECKPOINT_HOURS, fresh: bool = False):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.done: dict[tuple[str, str], list[dict]] = {}
        self.resumed = 0          # targets reused from an interrupted run
        self.started = ""
        self.reused_from = ""
        if fresh:
            self.clear()
        self._load(max_age_hours)
        if not self.path.exists():
            self.started = _now().isoformat(timespec="seconds")
            _atomic_write(self.path, json.dumps({"started": self.started}) + "\n")

    def _load(self, max_age_hours: float) -> None:
        if not self.path.exists():
            return
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
            head = json.loads(lines[0]) if lines else {}
            started = datetime.fromisoformat(head.get("started", ""))
        except (OSError, ValueError, json.JSONDecodeError):
            self.clear()
            return
        if _now() - started > timedelta(hours=max_age_hours):
            self.clear()
            return
        self.started = head["started"]
        for line in lines[1:]:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue  # a line cut off mid-write; that target is fetched again
            self.done[(d["c"], d["t"])] = d.get("jobs") or []
        if self.done:
            self.reused_from = self.started

    def get(self, collector: str, target: str) -> list[dict] | None:
        hit = self.done.get((collector, target))
        if hit is not None:
            with self._lock:
                self.resumed += 1
        return hit

    def put(self, collector: str, target: str, job_rows: list[dict]) -> None:
        line = json.dumps({"c": collector, "t": target, "jobs": job_rows}, ensure_ascii=False)
        with self._lock:
            self.done[(collector, target)] = job_rows
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()

    def clear(self) -> None:
        self.done = {}
        try:
            self.path.unlink()
        except OSError:
            pass


# -- HTTP cache ------------------------------------------------------------------


class HttpCache:
    """Small JSON cache shared by the careers-page and SmartRecruiters readers.

    robots   host -> {"text", "day"}            kept ROBOTS_TTL_DAYS
    pages    careers url -> {"fp", "etag", "modified", "jobs", "day"}
             fp is a fingerprint of the page's job links; when the page comes
             back the same (or answers 304), last run's job list is reused and
             no job pages are opened.
    details  job url -> {"desc", "loc", "posted", "day"}  kept DETAIL_TTL_DAYS
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.data = {"robots": {}, "pages": {}, "details": {}, "llm_extract": {}}
        self.hits = {"robots": 0, "pages": 0, "details": 0, "llm_extract": 0}
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for k in self.data:
                    self.data[k] = raw.get(k) or {}
            except (OSError, json.JSONDecodeError):
                pass
        self._prune()

    def _prune(self) -> None:
        today = date.today()
        ttl = {"robots": ROBOTS_TTL_DAYS, "pages": PAGE_TTL_DAYS, "details": DETAIL_TTL_DAYS,
               "llm_extract": PAGE_TTL_DAYS}
        for kind, days in ttl.items():
            keep = {}
            for k, v in self.data[kind].items():
                try:
                    if (today - date.fromisoformat(v.get("day", ""))).days <= days:
                        keep[k] = v
                except ValueError:
                    continue
            self.data[kind] = keep

    def get(self, kind: str, key: str) -> dict | None:
        with self._lock:
            v = self.data[kind].get(key)
            if v is not None:
                self.hits[kind] += 1
            return v

    def put(self, kind: str, key: str, value: dict) -> None:
        with self._lock:
            self.data[kind][key] = {**value, "day": date.today().isoformat()}

    def save(self) -> None:
        with self._lock:
            _atomic_write(self.path, json.dumps(self.data, ensure_ascii=False))


def fingerprint(items: list[str]) -> str:
    return hashlib.sha1("\n".join(sorted(items)).encode("utf-8")).hexdigest()[:16]


# -- per-target health -------------------------------------------------------------


class TargetHealth:
    """One record per (collector, target), updated once per run.

    Day counters count calendar days, so two runs on the same day do not
    double-count a failure.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self.rows: dict[str, dict] = {}
        if self.path.exists():
            try:
                self.rows = json.loads(self.path.read_text(encoding="utf-8")).get("targets", {})
            except (OSError, json.JSONDecodeError):
                self.rows = {}

    @staticmethod
    def key(collector: str, target: str) -> str:
        return f"{collector}|{target}"

    def should_skip(self, collector: str, target: str, today: date | None = None) -> str:
        """A reason to skip a target that has answered "gone" for days, or ""."""
        today = today or date.today()
        r = self.rows.get(self.key(collector, target))
        if not r or r.get("gone_days", 0) < GONE_SKIP_AFTER_DAYS:
            return ""
        try:
            last_try = date.fromisoformat(r.get("last_try", ""))
        except ValueError:
            return ""
        if (today - last_try).days >= GONE_RETRY_EVERY_DAYS:
            return ""
        return (f"skipped: answered '{r.get('last_problem', 'gone')}' on {r['gone_days']} days in a row; "
                f"tried again weekly (next after {(last_try + timedelta(days=GONE_RETRY_EVERY_DAYS)).isoformat()})")

    def record(self, collector: str, target: str, jobs: int, problem: str = "", gone: bool = False,
               today: date | None = None) -> None:
        day = (today or date.today()).isoformat()
        k = self.key(collector, target)
        with self._lock:
            r = self.rows.setdefault(k, {"collector": collector, "target": target, "first_seen": day,
                                         "fail_days": 0, "gone_days": 0})
            new_day = r.get("last_try") != day
            r["last_try"] = day
            if problem:
                if new_day or not r.get("failed_today"):
                    r["fail_days"] = r.get("fail_days", 0) + 1
                    if gone:
                        r["gone_days"] = r.get("gone_days", 0) + 1
                r["failed_today"] = True
                r["last_problem"] = problem[:160]
            else:
                r["fail_days"] = 0
                r["gone_days"] = 0
                r["failed_today"] = False
                r["last_ok"] = day
                r["last_problem"] = ""
                if jobs:
                    r["last_jobs"] = day
                    r["jobs_last"] = jobs

    def attention(self, today: date | None = None) -> list[dict]:
        """Targets failing for FAILING_FLAG_DAYS+ days, or empty for EMPTY_FLAG_DAYS+ days."""
        today = today or date.today()
        out = []
        for r in self.rows.values():
            why = ""
            if r.get("fail_days", 0) >= FAILING_FLAG_DAYS:
                why = f"failing {r['fail_days']} days in a row ({r.get('last_problem', '')})"
            else:
                since = r.get("last_jobs") or r.get("first_seen", "")
                try:
                    idle = (today - date.fromisoformat(since)).days
                except ValueError:
                    idle = 0
                if idle >= EMPTY_FLAG_DAYS and r.get("last_ok"):
                    why = (f"no jobs at all for {idle} days" if not r.get("last_jobs")
                           else f"no jobs since {r['last_jobs']} ({idle} days)")
            if why:
                out.append({**r, "why": why})
        out.sort(key=lambda r: (-r.get("fail_days", 0), r["collector"], r["target"]))
        return out

    def save(self) -> None:
        with self._lock:
            _atomic_write(self.path, json.dumps({"targets": self.rows}, ensure_ascii=False, indent=0))


class RunContext:
    """Everything above, for one run. Collectors get it as `self.runtime`;
    when it is None (tests, `probe`), they behave exactly as before."""

    def __init__(self, data_dir: Path, fresh: bool = False, on_event=None, net_wait_minutes: float = NET_WAIT_MINUTES):
        data_dir = Path(data_dir)
        self.checkpoint = Checkpoint(data_dir / "run_checkpoint.jsonl", fresh=fresh)
        self.cache = HttpCache(data_dir / "cache" / "http_cache.json")
        self.health = TargetHealth(data_dir / "source_health.json")
        self.net = NetGuard(max_wait_minutes=net_wait_minutes, on_event=on_event)
        self.skipped: list[str] = []

    def save(self) -> None:
        for part in (self.cache, self.health):
            try:
                part.save()
            except OSError:
                pass

    def finish(self) -> None:
        """The run completed: the checkpoint is no longer needed."""
        self.save()
        self.checkpoint.clear()
