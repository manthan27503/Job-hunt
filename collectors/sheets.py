"""Job sheets published on GitHub (and public Google Sheets).

People publish openings as CSV, Excel, JSON or Markdown tables in GitHub
repositories, often refreshed daily by a script. This collector reads them
and turns each row into a Job.

What it reads (GITHUB_SHEETS in .env, comma separated):

    owner/repo:path/to/file.csv          one file
    Company=owner/repo:path/file.json    one file; Company fills rows with no company column
    owner/repo                           find job files in the repo
    https://docs.google.com/spreadsheets/d/<id>/...   a public Google Sheet (CSV export)
    https://example.org/jobs.csv         any public CSV, XLSX, JSON or Markdown file

With GITHUB_DISCOVER=true it also searches GitHub for recently updated
repositories (GITHUB_SEARCH_QUERIES) and reads job files it finds there.
`jobhunt sheets-check` shows what every file produced, so a good discovered
file can be added to GITHUB_SHEETS.

Rules, so a sheet never adds noise or invented data:

* A row needs a role and an http(s) link. Rows without a company are kept
  only when the source names a default company.
* Rows marked closed, rows past their deadline and rows dated older than
  MAX_POSTING_AGE_DAYS are skipped. A file whose own "updated" stamp is
  older than that is skipped whole. Analysis datasets of old postings fail
  these checks, which is the point.
* Dates come from the sheet and are never treated as verified. A job is
  confirmed open only when its link points at an employer system the
  verifier can query (Workday, Greenhouse, Lever, Ashby).
* File contents are parsed as data only. Nothing in them is executed.
* LinkedIn and Naukri links inside a sheet are kept as links. The agent
  never opens them (see collectors/base.py, NO_FETCH_HOSTS).
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, quote, urlparse

import httpx

from collectors.base import Collector, clip, looks_remote, register_secret, request, strip_html
from collectors.workday import split_named
from core.clock import IST, now_utc, parse_when
from core.models import Job, make_job_id

RAW = "https://raw.githubusercontent.com/{repo}/HEAD/{path}"
API = "https://api.github.com"
DATA_EXT = (".csv", ".tsv", ".xlsx", ".json", ".md")
MAX_BYTES = 8_000_000
MAX_ROWS_PER_FILE = 5000
MAX_FILES_PER_REPO = 4
DISCOVERED_ROW_CAP = 200
SOURCE_NAME = "github_sheets"
GEMINI_SOURCE_NAME = "gemini_sheet"
GEMINI_NOTE_PREFIX = "[gemini-sheet] "

# --- column mapping ----------------------------------------------------------

# Normalised header names (lowercase, letters and digits only), best first.
ALIASES: dict[str, list[str]] = {
    "company": ["company", "companyname", "organization", "organisation", "employer", "org", "firm", "hiringcompany"],
    "role": ["jobtitle", "title", "role", "position", "designation", "profile", "jobrole", "opening", "jobname", "job", "name"],
    "location": ["location", "joblocation", "locations", "place", "city", "worklocation"],
    "country": ["country"],
    "url": ["applyurl", "applylink", "applicationlink", "applicationurl", "apply", "applyhere", "joblink",
            "joburl", "link", "url", "href", "careerslink"],
    "posted": ["postedat", "posted", "postedon", "dateposted", "posteddate", "postingdate", "publishedat",
               "published", "datepublished", "date", "dateadded", "added", "createdat"],
    "seen": ["detectedat", "scrapedat", "updatedat", "updated", "lastseen", "firstseen"],
    "experience": ["experience", "experiencerequired", "exp", "yoe", "yearsofexperience", "eligibility", "batch"],
    "deadline": ["deadline", "lastdate", "closingdate", "applyby", "enddate", "lastdatetoapply"],
    "status": ["status", "active", "isactive", "open", "state"],
    "description": ["description", "jobdescription", "details", "summary"],
    "extra": ["tags", "category", "jobfield", "type", "jobtype", "workmodel", "mode", "flexiblework",
              "employmenttype", "salary", "stipendsalary", "ctc"],
    "via": ["source", "site", "via", "platform"],
}
_MULTI = {"extra"}
_CLOSED = re.compile(r"^(closed|expired|inactive|filled|false|no|0|n)$|🔒|\bclosed\b|\bexpired\b", re.I)
_EMPTY = {"", "-", "—", "–", "n/a", "na", "none", "null", "not specified", "not mentioned", "unknown"}


def norm_header(h) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


def map_columns(headers) -> dict[str, list[str]]:
    """Map canonical field -> original header(s). Each header is used once."""
    by_norm: dict[str, str] = {}
    for h in headers:
        n = norm_header(h)
        if n and n not in by_norm:
            by_norm[n] = h
    used: set[str] = set()
    out: dict[str, list[str]] = {}
    for key, names in ALIASES.items():
        for n in names:
            h = by_norm.get(n)
            if h is None or h in used:
                continue
            out.setdefault(key, []).append(h)
            used.add(h)
            if key not in _MULTI:
                break
    return out


def is_job_table(cols: dict) -> bool:
    return "role" in cols and ("url" in cols or "company" in cols)


# --- cell cleaning -----------------------------------------------------------

_MD_LINK = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_HTML_LINK = re.compile(r"<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>", re.I | re.S)
_BARE_URL = re.compile(r"https?://[^\s<>\"')\]]+")


def cell(value) -> tuple[str, list[str]]:
    """Return (plain text, links) for a table cell of any format."""
    if value is None:
        return "", []
    if isinstance(value, bool):
        return ("true" if value else "false"), []
    if isinstance(value, (int, float)):
        return str(value), []
    if isinstance(value, datetime):
        return value.isoformat(), []
    if isinstance(value, list):
        parts = [cell(v) for v in value]
        return ", ".join(p[0] for p in parts if p[0]), [u for p in parts for u in p[1]]
    if isinstance(value, dict):
        return "", []
    text = str(value)
    urls: list[str] = []
    for m in _HTML_LINK.finditer(text):
        urls.append(m.group(1))
    text = _HTML_LINK.sub(lambda m: m.group(2), text)
    for m in _MD_LINK.finditer(text):
        urls.append(m.group(2))
    text = _MD_LINK.sub(lambda m: m.group(1), text)
    if not urls:
        urls = _BARE_URL.findall(text)
    text = strip_html(text) if "<" in text else text
    text = re.sub(r"[*_`]{1,3}", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text, [u.replace("&amp;", "&") for u in urls if u.startswith(("http://", "https://"))]


def _txt(row: dict, cols: dict, key: str) -> str:
    vals = [cell(row.get(h))[0] for h in cols.get(key, [])]
    vals = [v for v in vals if v and v.lower() not in _EMPTY]
    return ", ".join(vals)


def _links(row: dict, cols: dict, key: str) -> list[str]:
    out: list[str] = []
    for h in cols.get(key, []):
        out += cell(row.get(h))[1]
    return out


# --- dates -------------------------------------------------------------------

_AGO = re.compile(r"(\d+)\s*\+?\s*(minute|min|hour|hr|day|week|month)s?\s+ago", re.I)
_FORMATS_Y = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y",
              "%b %d %Y", "%d-%b-%Y", "%d-%b-%y", "%Y/%m/%d")
_FORMATS_NOY = ("%b %d", "%B %d", "%d %b", "%d %B")


def parse_sheet_date(raw, today: datetime | None = None) -> datetime | None:
    """Dates as people type them in sheets. Returns aware UTC or None.
    A date without a year takes the current year, or last year when that
    would put it in the future."""
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return (raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
    text = cell(raw)[0].strip()
    if not text or text.lower() in _EMPTY:
        return None
    now = today or now_utc()
    low = text.lower()
    if low in ("today", "just now", "just posted"):
        return now
    if low == "yesterday":
        return now - timedelta(days=1)
    m = _AGO.search(low)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        days = {"minute": 0, "min": 0, "hour": 0, "hr": 0, "day": 1, "week": 7, "month": 30}[unit] * n
        return now - timedelta(days=days)
    when = parse_when(text)
    if when:
        return when
    # Date-only values are stored as midnight UTC, like parse_when does for
    # "2026-10-20", so the stored date reads the same as the sheet.
    clean = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text)
    for fmt in _FORMATS_Y:
        try:
            return datetime.strptime(clean, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    for fmt in _FORMATS_NOY:
        try:
            d = datetime.strptime(clean, fmt)
        except ValueError:
            continue
        local = now.astimezone(IST)
        cand = d.replace(year=local.year, tzinfo=timezone.utc)
        if cand.date() > local.date() + timedelta(days=2):
            cand = cand.replace(year=local.year - 1)
        return cand
    return None


# --- table extraction ------------------------------------------------------------


def tables_from_json(data) -> list[list[dict]]:
    out: list[list[dict]] = []

    def visit(node, depth: int) -> None:
        if depth > 2:
            return
        if isinstance(node, list):
            rows = [r for r in node if isinstance(r, dict)]
            if rows:
                out.append(rows)
            return
        if isinstance(node, dict):
            for v in node.values():
                if isinstance(v, (list, dict)):
                    visit(v, depth + 1)

    visit(data, 0)
    return out


def _rows_with_header(grid: list[list]) -> list[list[dict]]:
    for i, row in enumerate(grid[:15]):
        headers = [cell(c)[0] for c in row]
        if is_job_table(map_columns(headers)):
            names = [h or f"col{j}" for j, h in enumerate(headers)]
            body = grid[i + 1: i + 1 + MAX_ROWS_PER_FILE]
            return [[dict(zip(names, r)) for r in body if any(str(c or "").strip() for c in r)]]
    return []


def tables_from_csv(text: str, delimiter: str | None = None) -> list[list[dict]]:
    text = text.lstrip("﻿")
    if delimiter is None:
        try:
            delimiter = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|").delimiter
        except csv.Error:
            delimiter = ","
    grid = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    return _rows_with_header(grid)


def tables_from_xlsx(blob: bytes) -> list[list[dict]]:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(blob), read_only=False, data_only=True)
    out: list[list[dict]] = []
    for ws in wb.worksheets:
        grid: list[list] = []
        for r in ws.iter_rows(max_row=MAX_ROWS_PER_FILE + 15):
            row = []
            for c in r:
                v = c.value
                link = getattr(c.hyperlink, "target", None) if c.hyperlink else None
                if link and str(link).startswith("http"):
                    v = f"[{v if v is not None else link}]({link})"
                row.append(v)
            grid.append(row)
        out += _rows_with_header(grid)
    return out


def _split_md_row(line: str) -> list[str]:
    line = line.strip()
    if line.startswith("|"):
        line = line[1:]
    if line.endswith("|"):
        line = line[:-1]
    return [c.strip() for c in re.split(r"(?<!\\)\|", line)]


REPEAT_MARKS = ("↳", "&#8627;", "&#x21b3;")


def carry_company(rows: list[dict], cols: dict) -> list[dict]:
    """SimplifyJobs / jobright style: "↳" in the company cell means the same
    company as the row above. Fill it in so the job keeps its employer."""
    for key in cols.get("company", [])[:1]:
        last = ""
        for row in rows:
            text = cell(row.get(key))[0].strip()
            if text in REPEAT_MARKS:
                row[key] = last
            elif text:
                last = row.get(key, "")
    return rows


def tables_from_markdown(text: str) -> list[list[dict]]:
    out: list[list[dict]] = []
    lines = text.splitlines()
    i = 0
    while i < len(lines) - 1:
        if lines[i].lstrip().startswith("|") and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            headers = [cell(h)[0] for h in _split_md_row(lines[i])]
            j = i + 2
            rows = []
            while j < len(lines) and lines[j].lstrip().startswith("|"):
                rows.append(dict(zip(headers, _split_md_row(lines[j]))))
                j += 1
            cols = map_columns(headers)
            if is_job_table(cols):
                out.append(carry_company(rows[:MAX_ROWS_PER_FILE], cols))
            i = j
        else:
            i += 1
    if "<table" in text.lower():
        out += _html_tables(text)
    return out


def _html_tables(text: str) -> list[list[dict]]:
    try:
        from bs4 import BeautifulSoup
    except ImportError:  # pragma: no cover
        return []
    out: list[list[dict]] = []
    soup = BeautifulSoup(text, "html.parser")
    for table in soup.find_all("table"):
        trs = table.find_all("tr")
        if not trs:
            continue
        headers = [th.get_text(" ", strip=True) for th in trs[0].find_all(["th", "td"])]
        if not is_job_table(map_columns(headers)):
            continue
        rows = []
        last: dict = {}
        for tr in trs[1: MAX_ROWS_PER_FILE + 1]:
            cells = [td.decode_contents() for td in tr.find_all(["td", "th"])]
            row = dict(zip(headers, cells))
            # SimplifyJobs style: "↳" in the company cell repeats the row above.
            if headers and cell(row.get(headers[0]))[0].strip() in ("↳", ""):
                row[headers[0]] = last.get(headers[0], "")
            last = row
            rows.append(row)
        out.append(rows)
    return out


def file_updated_stamp(data) -> datetime | None:
    """A file-level 'updated' stamp, when the file states one."""
    if isinstance(data, dict):
        for k in ("updated_at", "updated", "last_updated", "lastUpdated", "_generated_at", "generated_at"):
            if k in data:
                return parse_sheet_date(data[k])
        return None
    if isinstance(data, str):
        m = re.search(r"last\s+updated[:*\s]*([0-9]{4}-[0-9]{2}-[0-9]{2}|[A-Z][a-z]{2,8} \d{1,2},? \d{4})", data, re.I)
        if m:
            return parse_sheet_date(m.group(1))
    return None


# --- rows to jobs ---------------------------------------------------------------


@dataclass
class FileStat:
    origin: str
    rows: int = 0
    jobs: int = 0
    skipped: Counter = field(default_factory=Counter)
    note: str = ""
    discovered: bool = False


def row_to_job(row: dict, cols: dict, origin: str, *, default_company: str = "",
               max_age: int = 45, today: datetime | None = None) -> tuple[Job | None, str]:
    """One row to a Job, or (None, reason it was skipped)."""
    today = today or now_utc()
    role_text, role_links = cell(row.get(cols["role"][0])) if "role" in cols else ("", [])
    if not role_text or role_text.lower() in _EMPTY:
        return None, "no role"
    status = _txt(row, cols, "status")
    whole = " ".join(str(v) for v in row.values() if isinstance(v, str))
    if (status and _CLOSED.search(status)) or "🔒" in whole:
        return None, "marked closed in the sheet"
    company = _txt(row, cols, "company") or default_company
    if not company:
        return None, "no company"
    company_links = set(_links(row, cols, "company"))
    url_links = _links(row, cols, "url")
    url = next((u for u in role_links + url_links if u not in company_links), "")
    if not url:
        for h, v in row.items():
            if h in cols.get("company", []):
                continue
            url = next((u for u in cell(v)[1] if u not in company_links), "")
            if url:
                break
    if not url:
        return None, "no application link"
    deadline = parse_sheet_date(_txt(row, cols, "deadline"), today)
    if deadline and deadline.astimezone(IST).date() < today.astimezone(IST).date():
        return None, "deadline passed"
    posted = parse_sheet_date(_txt(row, cols, "posted"), today) or parse_sheet_date(_txt(row, cols, "seen"), today)
    if posted and (today - posted).days > max_age:
        return None, f"older than {max_age} days"
    location = _txt(row, cols, "location")
    country = _txt(row, cols, "country")
    if country and country.lower() not in location.lower() and not country.lower().startswith("unknown"):
        location = f"{location}, {country}" if location and location.lower() != "unknown" else country
    if location.lower() == "unknown":
        location = ""
    experience = _txt(row, cols, "experience")
    extra = _txt(row, cols, "extra")
    desc = _txt(row, cols, "description")
    via = _txt(row, cols, "via")
    body = " ".join(x for x in (desc, f"Experience: {experience}." if experience else "", extra) if x)
    src = origin + (f" (via {via})" if via and not via.startswith("http") else "")
    job = Job(
        company=company,
        role=role_text,
        source=SOURCE_NAME,
        job_url=url,
        description=clip(body),
        location=location,
        remote=looks_remote(location, role_text, extra),
        posted_at=posted.isoformat(timespec="seconds") if posted else "",
        posted_verified=False,
        original_source=src[:200],
    )
    return job, ""


def jobs_from_tables(tables: list[list[dict]], origin: str, stat: FileStat, *, default_company: str = "",
                     max_age: int = 45, today: datetime | None = None) -> list[Job]:
    out: list[Job] = []
    for rows in tables:
        if not rows:
            continue
        cols = map_columns(list(rows[0].keys()))
        if "role" not in cols:
            continue
        for row in rows[:MAX_ROWS_PER_FILE]:
            stat.rows += 1
            job, why = row_to_job(row, cols, origin, default_company=default_company, max_age=max_age, today=today)
            if job is None:
                stat.skipped[why] += 1
            else:
                out.append(job)
    stat.jobs = len(out)
    return out


def parse_file(name: str, blob: bytes) -> tuple[list[list[dict]], datetime | None]:
    """Turn file bytes into tables. Decides the format from the extension,
    falling back to sniffing for extensionless exports."""
    low = name.lower().split("?")[0]
    if low.endswith(".xlsx") or blob[:2] == b"PK":
        return tables_from_xlsx(blob), None
    text = blob.decode("utf-8-sig", errors="replace")
    if low.endswith(".json") or text.lstrip()[:1] in "[{":
        data = json.loads(text)
        return tables_from_json(data), file_updated_stamp(data)
    if low.endswith(".md") or low.endswith(".markdown"):
        return tables_from_markdown(text), file_updated_stamp(text)
    if low.endswith(".tsv"):
        return tables_from_csv(text, "\t"), None
    return tables_from_csv(text), None


# --- sources ---------------------------------------------------------------------


@dataclass
class SheetSource:
    kind: str            # "file", "repo" or "url"
    repo: str = ""
    path: str = ""
    url: str = ""
    company: str = ""

    @property
    def origin(self) -> str:
        if self.kind == "url":
            return _short_url(self.url)
        return f"github.com/{self.repo}" + (f"/{self.path}" if self.path else "")


def _short_url(url: str) -> str:
    p = urlparse(url)
    if "docs.google.com" in p.netloc:
        m = re.search(r"/d/([\w-]+)", p.path)
        return f"Google Sheet {m.group(1)[:10]}" if m else "Google Sheet"
    return f"{p.netloc}{p.path}"[:120]


def parse_source(entry: str) -> SheetSource | None:
    company, rest = split_named(entry)
    rest = rest.strip()
    if not rest:
        return None
    if rest.startswith(("http://", "https://")):
        return SheetSource("url", url=rest, company=company)
    repo, _, path = rest.partition(":")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return None
    return SheetSource("file" if path else "repo", repo=repo, path=path.strip("/"), company=company)


def google_sheet_csv(url: str) -> str | None:
    """Public Google Sheet link -> its CSV export link, keeping the tab (gid)."""
    if "docs.google.com/spreadsheets" in url and "/gviz/tq" in url and "tqx=out:csv" in url:
        return url
    m = re.search(r"docs\.google\.com/spreadsheets/d/([\w-]+)", url)
    if not m:
        return None
    gid = parse_qs(urlparse(url).query).get("gid", [""])[0] or (re.search(r"gid=(\d+)", url) or [None, ""])[1]
    out = f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv"
    return out + (f"&gid={gid}" if gid else "")


def google_sheet_gviz_csv(url: str) -> str | None:
    """Public Google Sheet link -> its gviz CSV endpoint, keeping the tab (gid)."""
    m = re.search(r"docs\.google\.com/spreadsheets/d/([\w-]+)", url)
    if not m:
        return None
    gid = parse_qs(urlparse(url).query).get("gid", [""])[0] or (re.search(r"gid=(\d+)", url) or [None, ""])[1]
    out = f"https://docs.google.com/spreadsheets/d/{m.group(1)}/gviz/tq?tqx=out:csv"
    return out + (f"&gid={gid}" if gid else "")


_JOB_FILE = re.compile(r"(job|opening|hiring|fresher|vacanc|career|position|opportunit|analyst|new.?grad|placement)", re.I)
_SKIP_DIR = re.compile(r"(^|/)(\.github|node_modules|test|tests|docs/assets|src|scripts|\.claude|apps|packages)(/|$)", re.I)


def pick_repo_files(tree: list[dict]) -> list[str]:
    """Job files worth reading in a repository tree, best first."""
    out = []
    for item in tree:
        if item.get("type") != "blob":
            continue
        path = item.get("path") or ""
        if not path.lower().endswith(DATA_EXT) or _SKIP_DIR.search(path):
            continue
        if int(item.get("size") or 0) > MAX_BYTES or int(item.get("size") or 0) < 200:
            continue
        name = path.rsplit("/", 1)[-1].lower()
        if name in ("package.json", "package-lock.json", "tsconfig.json", "manifest.json", "app.json"):
            continue
        if name.endswith(".md") and name != "readme.md" and not _JOB_FILE.search(path):
            continue
        if not name.endswith(".md") and not _JOB_FILE.search(path):
            continue
        depth = path.count("/")
        out.append((0 if name == "readme.md" and depth == 0 else 1, depth, path))
    out.sort()
    return [p for *_x, p in out][:MAX_FILES_PER_REPO]


class GitHubSheetsCollector(Collector):
    name = SOURCE_NAME

    def __init__(self, settings):
        super().__init__(settings)
        self.file_stats: list[FileStat] = []

    @property
    def token(self) -> str:
        t = getattr(self.settings, "github_token", "") or ""
        register_secret(t)
        return t

    def _api_headers(self) -> dict:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            h["Authorization"] = f"Bearer {self.token}"
        return h

    def targets(self) -> list[str]:
        return list(getattr(self.settings, "github_sheets", []) or [])

    def _download(self, client: httpx.Client, url: str) -> bytes:
        resp = request(client, "GET", url, headers={"Accept": "*/*"}, timeout=45.0)
        blob = resp.content
        if len(blob) > MAX_BYTES:
            raise ValueError(f"file is larger than {MAX_BYTES // 1_000_000} MB")
        return blob

    def _last_commit(self, client: httpx.Client, repo: str, path: str) -> datetime | None:
        """When the file last changed, from the GitHub API. None when the
        API is unavailable (rate limit), in which case row dates decide."""
        try:
            resp = client.get(f"{API}/repos/{repo}/commits", params={"path": path, "per_page": 1},
                              headers=self._api_headers(), timeout=20.0)
            if resp.status_code != 200:
                return None
            items = resp.json() or []
            if items:
                return parse_when(((items[0].get("commit") or {}).get("committer") or {}).get("date") or "")
        except Exception:  # noqa: BLE001
            return None
        return None

    def _read(self, client: httpx.Client, src: SheetSource, path: str, stat: FileStat,
              check_commit: bool = True) -> list[Job]:
        max_age = int(getattr(self.settings, "max_posting_age_days", 45) or 45)
        if src.kind == "url":
            url = google_sheet_csv(src.url) or src.url
            name = "sheet.csv" if google_sheet_csv(src.url) else urlparse(src.url).path
            updated = None
        else:
            url = RAW.format(repo=src.repo, path=quote(path))
            name = path
            # One API call per file. Discovered files skip it (their repo was
            # pushed in the last 7 days) to stay inside GitHub's hourly limit.
            updated = self._last_commit(client, src.repo, path) if check_commit else None
        blob = self._download(client, url)
        if blob.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")) and not name.lower().endswith(".md"):
            raise ValueError("got a web page, not a data file (is the sheet public?)")
        tables, stamp = parse_file(name, blob)
        newest = max((d for d in (updated, stamp) if d), default=None)
        if newest and (now_utc() - newest).days > max_age:
            stat.note = f"not updated since {newest.date()}, skipped"
            return []
        if not tables:
            stat.note = "no job table found"
            return []
        jobs = jobs_from_tables(tables, stat.origin, stat, default_company=src.company, max_age=max_age)
        if newest:
            stat.note = f"updated {newest.astimezone(IST).date()}"
        return jobs

    def _repo_files(self, client: httpx.Client, repo: str) -> list[str]:
        resp = request(client, "GET", f"{API}/repos/{repo}/git/trees/HEAD", params={"recursive": "1"},
                       headers=self._api_headers(), retries=1)
        return pick_repo_files((resp.json() or {}).get("tree") or [])

    def _discover(self, client: httpx.Client, known: set[str]) -> list[str]:
        queries = list(getattr(self.settings, "github_search_queries", []) or [])
        limit = int(getattr(self.settings, "github_discover_max", 6) or 6)
        since = (now_utc() - timedelta(days=7)).date().isoformat()
        found: list[str] = []
        for q in queries:
            if len(found) >= limit:
                break
            try:
                resp = request(client, "GET", f"{API}/search/repositories",
                               params={"q": f"{q} pushed:>{since}", "sort": "updated", "order": "desc", "per_page": 10},
                               headers=self._api_headers(), retries=1)
            except Exception as exc:  # noqa: BLE001
                self.last_warnings.append(f"GitHub search '{q}' failed ({type(exc).__name__})")
                break
            for item in (resp.json() or {}).get("items") or []:
                name = item.get("full_name") or ""
                if not name or name.lower() in known or item.get("archived") or item.get("fork"):
                    continue
                known.add(name.lower())
                found.append(name)
                if len(found) >= limit:
                    break
        return found

    def fetch(self, client: httpx.Client) -> list[Job]:
        self.file_stats = []
        sources = [s for s in (parse_source(e) for e in self.targets()) if s]
        bad = [e for e in self.targets() if not parse_source(e)]
        for e in bad:
            self.last_warnings.append(f"GITHUB_SHEETS entry not understood: {e}")
        known = {s.repo.lower() for s in sources if s.repo}
        discovered: list[SheetSource] = []
        if getattr(self.settings, "github_discover", False):
            discovered = [SheetSource("repo", repo=r) for r in self._discover(client, known)]
        if not sources and not discovered:
            raise RuntimeError("not configured: set GITHUB_SHEETS in .env")

        jobs: dict[str, Job] = {}
        failures = 0
        attempts = 0
        for src in sources + discovered:
            is_disc = src in discovered
            try:
                paths = [src.path] if src.kind == "file" else self._repo_files(client, src.repo) if src.kind == "repo" else [""]
            except Exception as exc:  # noqa: BLE001
                if not is_disc:
                    self.last_warnings.append(f"{src.origin}: could not list files ({type(exc).__name__})")
                    failures += 1
                continue
            for path in paths:
                origin = src.origin if src.kind == "url" else f"github.com/{src.repo}/{path}"
                stat = FileStat(origin=origin, discovered=is_disc)
                attempts += 1
                try:
                    got = self._read(client, src, path, stat, check_commit=not is_disc)
                except Exception as exc:  # noqa: BLE001
                    stat.note = f"failed: {type(exc).__name__}: {str(exc)[:80]}"
                    if not is_disc:
                        self.last_warnings.append(f"{origin}: {stat.note}")
                        failures += 1
                    self.file_stats.append(stat)
                    continue
                # A discovered file must look like a real job list, not a
                # dataset or a portfolio README with one stray table.
                if is_disc and len(got) < 3:
                    if stat.rows:
                        stat.note = (stat.note + "; " if stat.note else "") + "too few current job rows, ignored"
                    stat.jobs = 0
                    got = []
                elif is_disc and len(got) > DISCOVERED_ROW_CAP:
                    # A one-off snapshot must not flood the report: newest first.
                    got = sorted(got, key=lambda j: j.posted_at or "", reverse=True)[:DISCOVERED_ROW_CAP]
                    stat.note = (stat.note + "; " if stat.note else "") + f"kept the newest {DISCOVERED_ROW_CAP}"
                    stat.jobs = len(got)
                self.file_stats.append(stat)
                for j in got:
                    jobs.setdefault(j.job_id, j)
        if attempts and failures >= attempts and not jobs:
            raise RuntimeError("every configured sheet failed: " + "; ".join(self.last_warnings[:3]))
        return list(jobs.values())


# --- Gemini Google Sheet ------------------------------------------------------

_GEMINI_DETAIL_KEYS = {
    "score": "score",
    "exp": "exp",
    "experience": "exp",
    "mode": "mode",
    "work mode": "mode",
    "pay": "pay",
    "salary": "pay",
    "ctc": "pay",
    "tools": "tools",
    "skills": "tools",
    "gaps": "gaps",
    "missing": "gaps",
    "cut": "cut",
    "resume": "cut",
    "src": "src",
    "source": "src",
    "flag": "flag",
    "notes": "flag",
}
_GEMINI_EMPTY_VALS = {"", "-", "—", "–", "none", "n/a", "na", "null", "not disclosed", "not stated", "unknown"}


def parse_gemini_details(details: str) -> dict[str, str]:
    """Parse Gemini's pipe-delimited Details schema into structured keys.

    Example:
      Score: 84 (Tier 1) | Exp: 0-1 yrs | Mode: Hybrid | Pay: Not disclosed |
      Tools: SQL, Power BI | Gaps: Snowflake | Cut: v4 | Src: Workday | Flag: Verified open
    """
    raw = (details or "").strip()
    if not raw:
        return {}
    parsed: dict[str, str] = {}
    matched_keys = 0
    for part in raw.split("|"):
        seg = part.strip()
        if ":" not in seg:
            continue
        k, _, v = seg.partition(":")
        canon = _GEMINI_DETAIL_KEYS.get(k.strip().lower())
        if canon:
            matched_keys += 1
            val = re.sub(r"\s+", " ", v).strip()
            if val:
                parsed[canon] = val
    if matched_keys < 2:
        return {"raw": raw}
    return parsed


def format_gemini_note(parsed: dict[str, str]) -> str:
    """Serialize parsed Gemini sheet metadata into Job.notes without clashing
    with '|' note separators."""
    if not parsed:
        return ""
    order = ("score", "exp", "mode", "pay", "tools", "gaps", "cut", "src", "flag", "raw")
    bits = []
    for k in order:
        val = (parsed.get(k) or "").replace(";", ",").strip()
        if val:
            bits.append(f"{k}={val}")
    return (GEMINI_NOTE_PREFIX + "; ".join(bits))[:400] if bits else ""


def parse_gemini_note(notes: str) -> dict[str, str]:
    """Extract structured Gemini sheet metadata from Job.notes."""
    text = notes or ""
    idx = text.find(GEMINI_NOTE_PREFIX)
    if idx < 0:
        return {}
    segment = text[idx + len(GEMINI_NOTE_PREFIX):]
    # Stop if another top-level pipe-delimited note follows.
    if " | " in segment:
        segment = segment.split(" | ", 1)[0]
    out: dict[str, str] = {}
    for item in segment.split(";"):
        if "=" not in item:
            continue
        k, _, v = item.partition("=")
        k = k.strip().lower()
        v = v.strip()
        if k and v:
            out[k] = v
    return out


def _gemini_sheet_status(status_text: str) -> str:
    """Map Google Sheet Status cell to an internal sync action, or '' if active."""
    s = re.sub(r"\s+", " ", (status_text or "").strip().lower())
    if not s or s in ("not checked yet", "unchecked", "open", "active", "new"):
        return ""
    if _CLOSED.search(s) or "🔒" in s:
        return "CLOSED"
    if "interview" in s:
        return "INTERVIEWING"
    if "applied" in s:
        return "APPLIED"
    if "skip" in s or "not relevant" in s or "not interested" in s:
        return "NOT_RELEVANT"
    return ""


def row_to_gemini_job(
    row: dict,
    cols: dict,
    origin: str,
    *,
    max_age: int = 45,
    today: datetime | None = None,
) -> tuple[Job | None, str, str, str]:
    """Convert one Gemini Google Sheet row into (job_or_None, job_id, sheet_action, skip_reason)."""
    today = today or now_utc()
    role_text, role_links = cell(row.get(cols["role"][0])) if "role" in cols else ("", [])
    if not role_text or role_text.lower() in _EMPTY:
        return None, "", "", "no role"
    company = _txt(row, cols, "company")
    if not company:
        return None, "", "", "no company"
    company_links = set(_links(row, cols, "company"))
    url_links = _links(row, cols, "url")
    url = next((u for u in role_links + url_links if u not in company_links), "")
    if not url:
        for h, v in row.items():
            if h in cols.get("company", []):
                continue
            url = next((u for u in cell(v)[1] if u not in company_links), "")
            if url:
                break
    job_id = make_job_id(company, role_text, url)

    status = _txt(row, cols, "status")
    whole = " ".join(str(v) for v in row.values() if isinstance(v, str))
    action = _gemini_sheet_status("🔒" if "🔒" in whole else status)
    if action:
        return None, job_id, action, f"sheet status: {action.lower()}"

    posted = parse_sheet_date(_txt(row, cols, "posted"), today) or parse_sheet_date(_txt(row, cols, "seen"), today)
    if posted and (today - posted).days > max_age:
        return None, job_id, "EXPIRED", f"older than {max_age} days"

    location = _txt(row, cols, "location")
    country = _txt(row, cols, "country")
    if country and country.lower() not in location.lower() and not country.lower().startswith("unknown"):
        location = f"{location}, {country}" if location and location.lower() != "unknown" else country
    if location.lower() == "unknown":
        location = ""

    raw_details = _txt(row, cols, "description")
    extra = _txt(row, cols, "extra")
    combined_details = " | ".join(x for x in (raw_details, extra) if x)
    parsed = parse_gemini_details(combined_details)

    desc_parts = [f"Role: {role_text} at {company}."]
    if parsed.get("mode"):
        desc_parts.append(f"Work mode: {parsed['mode']}.")
    if parsed.get("exp"):
        desc_parts.append(f"Experience: {parsed['exp']}.")
    tools_val = parsed.get("tools", "")
    gaps_val = parsed.get("gaps", "")
    if tools_val and tools_val.lower() not in _GEMINI_EMPTY_VALS:
        desc_parts.append(f"Required tools and skills: {tools_val}.")
    if gaps_val and gaps_val.lower() not in _GEMINI_EMPTY_VALS:
        desc_parts.append(f"Additional tools requested: {gaps_val}.")
    pay_val = parsed.get("pay", "")
    if pay_val and pay_val.lower() not in _GEMINI_EMPTY_VALS:
        desc_parts.append(f"Compensation: {pay_val}.")
    if parsed.get("flag"):
        desc_parts.append(f"Notes: {parsed['flag']}.")
    if parsed.get("raw"):
        desc_parts.append(parsed["raw"])

    src_val = parsed.get("src", "")
    orig_src = f"Google Sheet ({src_val})" if src_val else origin
    job = Job(
        company=company,
        role=role_text,
        source=GEMINI_SOURCE_NAME,
        job_url=url,
        description=clip(" ".join(desc_parts)),
        location=location,
        remote=looks_remote(location, role_text, f"{parsed.get('mode', '')} {combined_details}"),
        posted_at=posted.isoformat(timespec="seconds") if posted else "",
        posted_verified=False,
        experience=parsed.get("exp", ""),
        original_source=orig_src[:200],
        notes=format_gemini_note(parsed),
    )
    return job, job.job_id, "", ""


class GeminiSheetCollector(Collector):
    """Reads the user's personal Gemini Google Sheet without HTML scraping."""

    name = GEMINI_SOURCE_NAME

    def __init__(self, settings):
        super().__init__(settings)
        self.file_stats: list[FileStat] = []
        self.row_states: dict[str, str] = {}

    def not_configured(self) -> str:
        if not (getattr(self.settings, "gemini_sheet_url", "") or "").strip():
            return "set GEMINI_SHEET_URL in .env"
        return ""

    def targets(self) -> list[str]:
        u = (getattr(self.settings, "gemini_sheet_url", "") or "").strip()
        return [u] if u else []

    def _download_csv(self, client: httpx.Client, sheet_url: str) -> bytes:
        candidates = []
        for fn in (google_sheet_gviz_csv, google_sheet_csv):
            c = fn(sheet_url)
            if c and c not in candidates:
                candidates.append(c)
        if not candidates:
            candidates = [sheet_url]
        last_err: Exception | None = None
        for export_url in candidates:
            try:
                resp = request(client, "GET", export_url, headers={"Accept": "text/csv,*/*"}, timeout=45.0)
                blob = resp.content
                if len(blob) > MAX_BYTES:
                    raise ValueError(f"sheet is larger than {MAX_BYTES // 1_000_000} MB")
                if blob.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
                    raise ValueError("got a web page instead of CSV (is the Google Sheet shared publicly?)")
                return blob
            except Exception as exc:  # noqa: BLE001
                last_err = exc
        raise last_err or RuntimeError("could not download Gemini Google Sheet")

    def fetch(self, client: httpx.Client) -> list[Job]:
        self.file_stats = []
        self.row_states = {}
        sheet_url = (getattr(self.settings, "gemini_sheet_url", "") or "").strip()
        if not sheet_url:
            raise RuntimeError("not configured: set GEMINI_SHEET_URL in .env")

        max_age = int(getattr(self.settings, "max_posting_age_days", 45) or 45)
        origin = _short_url(sheet_url)
        stat = FileStat(origin=origin)
        blob = self._download_csv(client, sheet_url)
        text = blob.decode("utf-8-sig", errors="replace")
        tables = tables_from_csv(text)
        if not tables:
            # Header-only sheet (0 job rows yet) is valid, not an error.
            if text.strip():
                stat.note = "header only (0 job rows yet)"
                self.file_stats.append(stat)
                return []
            stat.note = "empty sheet"
            self.file_stats.append(stat)
            return []

        jobs: dict[str, Job] = {}
        for rows in tables:
            if not rows:
                continue
            cols = map_columns(list(rows[0].keys()))
            if "role" not in cols:
                continue
            for row in rows[:MAX_ROWS_PER_FILE]:
                stat.rows += 1
                job, jid, action, why = row_to_gemini_job(row, cols, origin, max_age=max_age)
                if action and jid:
                    self.row_states[jid] = action
                if job is None:
                    stat.skipped[why or "skipped"] += 1
                else:
                    jobs.setdefault(job.job_id, job)
        stat.jobs = len(jobs)
        if stat.rows == 0 and not stat.note:
            stat.note = "header only (0 job rows yet)"
        self.file_stats.append(stat)
        return list(jobs.values())
