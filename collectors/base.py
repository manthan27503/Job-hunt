"""Collector interface.

Every source implements `fetch()` and returns raw Job objects. Scoring is
somebody else's problem. A collector that raises does not kill the run; the
registry catches it, records a failure against the circuit breaker and moves
to the next source.
"""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod

import httpx

from config import Settings
from core.models import Job, SourceResult

USER_AGENT = "jobhunt/0.2 (personal job search agent; low volume)"

_TAG = re.compile(r"<[^>]+>")
_WS = re.compile(r"\s+")
_REMOTE_HINT = re.compile(r"\b(remote|anywhere|work from home|wfh|distributed)\b", re.I)


def strip_html(raw: str) -> str:
    """Cheap HTML to text. BeautifulSoup if present, regex if not, because a
    missing optional dep should not break collection."""
    if not raw:
        return ""
    try:
        from bs4 import BeautifulSoup

        text = BeautifulSoup(raw, "html.parser").get_text(" ")
    except Exception:
        text = _TAG.sub(" ", raw)
    return _WS.sub(" ", text).strip()


_SECRETS: set[str] = set()


def register_secret(value: str) -> None:
    """Remember a key so it is masked in every error message and log line.
    Jooble puts its key in the URL path, and httpx includes the URL in its
    exceptions, so without this the key would land in logs/errors.log."""
    if value and len(value) >= 8:
        _SECRETS.add(value)


def redact(text: str) -> str:
    out = str(text or "")
    for s in _SECRETS:
        out = out.replace(s, "***")
    return out


# Sites this agent never fetches. You check LinkedIn and Naukri yourself;
# their links can still appear inside other listings (GitHub sheets), and are
# kept as plain links. Every HTTP client from make_client() refuses these
# hosts, so no stage (collection, verification, contacts) can open them.
NO_FETCH_HOSTS = ("linkedin.com", "naukri.com")


class BlockedHostError(RuntimeError):
    pass


def is_no_fetch(url: str) -> bool:
    from urllib.parse import urlparse

    host = (urlparse(str(url)).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in NO_FETCH_HOSTS)


def _guard(req: httpx.Request) -> None:
    if is_no_fetch(str(req.url)):
        raise BlockedHostError(f"refusing to fetch {req.url.host}: this agent never opens LinkedIn or Naukri pages")


RETRY_STATUS = {429, 500, 502, 503, 504}


def is_challenge_response(resp: httpx.Response) -> bool:
    """True when the response is a WAF/Cloudflare anti-bot challenge that
    must not be retried or bypassed."""
    if resp.status_code not in (403, 429):
        return False
    if resp.headers.get("cf-mitigated"):
        return True
    ctype = (resp.headers.get("content-type") or "").lower()
    if "html" in ctype:
        low = (resp.text or "")[:2000].lower()
        if "cf-browser-verification" in low or "<title>just a moment" in low:
            return True
    return False


def request(
    client: httpx.Client,
    method: str,
    url: str,
    retries: int = 2,
    backoff: float = 1.5,
    **kwargs,
) -> httpx.Response:
    """HTTP call with a small retry budget for transient failures.

    Retries timeouts, connection resets, 429 and 5xx. Does not retry 4xx,
    which mean a wrong board or a closed posting and will not fix themselves,
    and does not retry anti-bot challenges (cf-mitigated).
    Raises httpx.HTTPStatusError for a final non-2xx so callers can read the
    status code.
    """
    attempt = 0
    while True:
        try:
            resp = client.request(method, url, **kwargs)
            if is_challenge_response(resp):
                resp.raise_for_status()
            if resp.status_code in RETRY_STATUS and attempt < retries:
                wait = backoff * (attempt + 1)
                if resp.status_code == 429:
                    # Rate limited: back off properly rather than hammering.
                    wait = max(wait, 6.0 * (attempt + 1))
                ra = resp.headers.get("retry-after", "")
                if ra.isdigit():
                    wait = min(30.0, float(ra))
                time.sleep(wait)
                attempt += 1
                continue
            resp.raise_for_status()
            return resp
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt >= retries:
                raise
            time.sleep(backoff * (attempt + 1))
            attempt += 1


def looks_remote(*fields: str) -> bool:
    return bool(_REMOTE_HINT.search(" ".join(f or "" for f in fields)))


def clip(text: str, limit: int = 6000) -> str:
    """Descriptions can be enormous. We only need enough for keyword matching
    and a short LLM prompt, and unbounded text makes the CSV unusable."""
    text = text or ""
    return text if len(text) <= limit else text[:limit] + " ..."


_HTTP_CODE = re.compile(r"HTTP (\d{3})")


def _problem_of(exc: BaseException) -> tuple[str, bool]:
    """(short problem text, board looks gone) for a failed target."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        return f"HTTP {code}", code in (404, 410, 422)
    return redact(f"{type(exc).__name__}"), False


class Collector(ABC):
    name: str = "base"
    # Set by the engine for a real run (core.runtime.RunContext): checkpoint,
    # caches, per-target health and the dropped-connection guard. None in tests
    # and `probe`, where every target is simply fetched.
    runtime = None

    def __init__(self, settings: Settings):
        self.settings = settings

    def each_target(self, targets: list[str], fn, workers: int = 4, label=None) -> tuple[list[Job], list[str]]:
        """Fetch every target (one company board or page) with `fn(target)`.

        fn returns a list of jobs, or (jobs, problem) where problem is "" when
        all went well; it may also raise. Per target this:
          * reuses the answer saved by an interrupted run earlier today,
          * skips a board that has answered "not found" for days (weekly retry),
          * waits for the internet to come back when the connection dropped,
            then tries that target once more,
          * records the outcome for `jobhunt health` and saves it to the checkpoint.
        Returns (jobs, warnings). One target failing never stops the others.
        """
        from concurrent.futures import ThreadPoolExecutor

        rt = self.runtime
        label = label or (lambda t: t)

        def one(target: str) -> tuple[list[Job], str]:
            if rt is not None:
                rows = rt.checkpoint.get(self.name, target)
                if rows is not None:
                    return [Job.from_row(r) for r in rows], ""
                why = rt.health.should_skip(self.name, target)
                if why:
                    rt.skipped.append(f"{self.name}: {label(target)} ({why})")
                    return [], ""
            jobs: list[Job] = []
            problem, gone = "", False
            for attempt in (1, 2):
                try:
                    out = fn(target)
                    jobs, problem = out if isinstance(out, tuple) else (out, "")
                    m = _HTTP_CODE.search(problem or "")
                    gone = bool(m and int(m.group(1)) in (404, 410, 422))
                except Exception as exc:  # noqa: BLE001 - one target must not stop the rest
                    from core.runtime import is_network_error

                    if attempt == 1 and rt is not None and is_network_error(exc) and rt.net.wait_if_offline():
                        continue
                    jobs = []
                    problem, gone = _problem_of(exc)
                    if rt is not None and rt.net.offline:
                        # Our connection, not the employer's site: no health penalty, no checkpoint.
                        return [], f"{label(target)} (no internet)"
                break
            if rt is not None:
                rt.health.record(self.name, target, len(jobs), problem, gone)
                if not problem or jobs:
                    rt.checkpoint.put(self.name, target, [j.to_row() for j in jobs])
            return jobs, (f"{label(target)} ({problem})" if problem else "")

        jobs: list[Job] = []
        warnings: list[str] = []
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for found, warn in pool.map(one, targets):
                jobs.extend(found)
                if warn:
                    warnings.append(warn)
        return jobs, warnings

    @abstractmethod
    def fetch(self, client: httpx.Client) -> list[Job]:
        ...

    def not_configured(self) -> str:
        """Why this source cannot run yet (missing key or login), or "".
        Such a source is skipped with a note, not counted as a failure."""
        return ""

    def targets(self) -> list[str]:
        """The individually addressable things this collector hits, usually
        one per configured board. Used by `probe --detail` so a failure points
        at the exact board rather than the whole source."""
        return []

    def probe_one(self, client: httpx.Client, target: str) -> tuple[int, str]:
        """Test a single target. Returns (job_count, note).

        Note carries the HTTP status when there is one, because 404 means a
        wrong slug, 403 means blocked, and 410 means the board closed. Those
        need different fixes and the generic error hides which you have.
        """
        raise NotImplementedError

    def diagnose(self, client: httpx.Client) -> list[tuple[str, int, str]]:
        """Per-target results: (target, count, note)."""
        out = []
        for target in self.targets():
            try:
                count, note = self.probe_one(client, target)
                out.append((target, count, note))
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                out.append((target, 0, f"HTTP {code} {_status_hint(code)}"))
            except Exception as exc:  # noqa: BLE001
                out.append((target, 0, redact(f"{type(exc).__name__}: {exc}")[:60]))
        return out

    # Partial failures from the last fetch, e.g. one bad board out of ten.
    # Reported in the run summary without discarding the boards that worked.
    last_warnings: list[str]
    # True when every board or query answered. Only a complete fetch is
    # allowed to mark missing postings as closed.
    last_complete: bool

    def run(self, client: httpx.Client) -> SourceResult:
        started = time.monotonic()
        self.last_warnings = []
        self.last_complete = True
        try:
            jobs = self.fetch(client)
            if self.runtime is not None and self.runtime.net.offline:
                # Part of this source was never fetched, so absence proves nothing.
                self.last_complete = False
            return SourceResult(
                name=self.name,
                jobs=jobs,
                seconds=time.monotonic() - started,
                warnings=[redact(w) for w in self.last_warnings],
                complete=self.last_complete and not self.last_warnings,
            )
        except Exception as exc:  # noqa: BLE001 - one bad source must not stop the run
            return SourceResult(
                name=self.name,
                error=redact(f"{type(exc).__name__}: {exc}"),
                seconds=time.monotonic() - started,
                complete=False,
            )


def _status_hint(code: int) -> str:
    return {
        400: "bad request",
        401: "needs auth, not a public board",
        403: "blocked",
        404: "no such board, the slug is wrong",
        410: "board closed",
        429: "rate limited, try later",
    }.get(code, "server error" if code >= 500 else "")


def make_client(timeout: float = 25.0) -> httpx.Client:
    # The guard also runs on every redirect hop, so a link that bounces to
    # LinkedIn or Naukri is refused too.
    return httpx.Client(
        timeout=timeout,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        event_hooks={"request": [_guard]},
    )
